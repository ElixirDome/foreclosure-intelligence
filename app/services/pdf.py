"""
PDF Text Extraction Service.

Provides robust, fault-tolerant PDF page extraction combining pypdf native parsing
with automatic OCR fallback (pdf2image + pytesseract) when native streams fail,
exceed recursion limits (LimitReachedError), or contain unmapped/broken fonts.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import CancelledError
from io import BytesIO
from pathlib import Path

from app.ingestion.cancellation import check_ingestion_cancelled
from pypdf import PdfReader

logger = logging.getLogger(__name__)


def get_poppler_path() -> str | None:
    """Resolve poppler binary directory from environment or standard locations."""
    configured = (os.getenv("POPPLER_PATH") or "").strip()
    if configured and os.path.isdir(configured):
        return configured

    # If pdftoppm is already on system PATH (standard on Ubuntu via poppler-utils)
    if shutil.which("pdftoppm"):
        return None

    # Windows local-dev fallback only
    if os.name == "nt":
        default_poppler = Path(r"C:\Dev\poppler-26.09.0\Library\bin")
        if default_poppler.is_dir():
            return str(default_poppler)




    return None


def is_text_usable(text: str) -> bool:
    """
    Validate that extracted text represents readable domain content rather than
    empty scans, raw binary noise, or unmapped CID font replacement artifacts.
    """
    if not text or not text.strip():
        return False

    stripped = text.strip()
    if len(stripped) < 100:
        return False

    visible = [char for char in stripped if not char.isspace()]
    if not visible:
        return False

    # Check alphanumeric ratio
    alnum_count = sum(char.isalnum() for char in visible)
    if alnum_count / len(visible) < 0.35:
        return False

    # Check Unicode replacement character count
    if text.count("\ufffd") >= 5:
        return False

    # Check unmapped CID font artifacts like (cid:135)
    cid_count = len(re.findall(r"\(cid:\d+\)", text, re.IGNORECASE))
    if cid_count >= 8:
        return False

    return True


def normalize_ocr_artifacts(text: str) -> str:
    """
    Repair systematic Indian bank-notice OCR defects before downstream parsing:
    - Split currency decimals across line breaks (e.g. '39,11,24\\n4.19' -> '39,11,244.19')
    - Zero/O confusion in currency amounts ('Rs O/-' -> 'Rs 0/-', '5O0/-' -> '50/-')
    - Mid-word breaks caused by narrow table columns ('Develop ers', 'Maintena nce')
    """
    if not text:
        return ""

    # Rejoin Indian formatted numbers split across newlines (e.g. 39,11,24\n4.19/-)
    cleaned = re.sub(r"(\d[\d,]*)\s*\n\s*(\d+\.\d+)", r"\1\2", text)
    # Fix Rs. O/- or Rs O/-
    cleaned = re.sub(r"\b(Rs\.?|₹)\s*O\s*/-", r"\1 0/-", cleaned)
    # Fix .5O0/- -> .50/-
    cleaned = re.sub(r"\.5[oO]0/-", ".50/-", cleaned)
    # Common narrow-column word splits
    word_fixes = [
        (r"Develop\s+ers", "Developers"),
        (r"Maintena\s+nce", "Maintenance"),
        (r"Associati\s+on", "Association"),
        (r"Condomi\s+nium", "Condominium"),
        (r"Compan\s+y", "Company"),
        (r"Possessio\s+n", "Possession"),
        (r"Outstandi\s+ng", "Outstanding"),
        (r"Guarant\s+ors?", "Guarantors"),
    ]
    for pat, repl in word_fixes:
        cleaned = re.sub(pat, repl, cleaned, flags=re.IGNORECASE)
    return cleaned


def preprocess_ocr_image(img):
    """
    Preprocess a scanned bank notice page image using Pillow:
    1. Suppress blue/purple/red bank rubber stamps by lightening high-chroma pixels.
    2. Convert to clean high-contrast grayscale so Tesseract reads black text cleanly.
    """
    try:
        from PIL import ImageChops, ImageOps

        rgb = img.convert("RGB")
        red, green, blue = rgb.split()
        lightest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
        chroma = ImageChops.subtract(lightest, darkest)
        color_mask = chroma.point(lambda value: 255 if value > 40 else 0)
        brightness_mask = darkest.point(lambda value: 255 if value > 55 else 0)
        stamp_mask = ImageChops.multiply(color_mask, brightness_mask)

        gray = ImageOps.grayscale(rgb)
        gray.paste(255, mask=stamp_mask)
        return ImageOps.autocontrast(gray, cutoff=1)
    except Exception:
        return img


def ocr_image_layout_aware(img, *, timeout: float = 25) -> str:
    """
    Coordinate-based layout & table-aware OCR using pytesseract TSV bounding boxes.
    Groups words into visual horizontal lines and inserts column separators (' | ')
    when wide horizontal gaps separate multi-column schedule cells.
    """
    import pytesseract
    from pytesseract import Output

    deadline = time.monotonic() + timeout

    def plain_text() -> str:
        check_ingestion_cancelled()
        remaining = deadline - time.monotonic()
        return (pytesseract.image_to_string(img, timeout=remaining) or "") if remaining > 0 else ""

    try:
        data = pytesseract.image_to_data(
            img,
            config="--oem 3 --psm 6",
            output_type=Output.DICT,
            timeout=timeout,
        )
    except Exception:
        return plain_text()

    words: list[tuple[int, int, int, int, str]] = []
    n = len(data.get("text", []))
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        try:
            conf = float(data["conf"][i])
        except (ValueError, TypeError):
            conf = -1
        if conf < 20 and len(txt) == 1 and not txt.isalnum():
            continue
        left = int(data["left"][i])
        top = int(data["top"][i])
        width = int(data["width"][i])
        height = int(data["height"][i])
        words.append((top, left, width, height, txt))

    if not words:
        return plain_text()

    # Estimate median line height to cluster words into visual rows
    heights = sorted(w[3] for w in words if w[3] > 4)
    med_h = heights[len(heights) // 2] if heights else 18
    row_tol = max(8, int(med_h * 0.6))
    col_gap_threshold = max(45, int(med_h * 3.0))

    # Sort by top, then cluster into rows
    words.sort(key=lambda w: (w[0], w[1]))
    rows: list[list[tuple[int, int, int, int, str]]] = []
    for w in words:
        if not rows or abs(w[0] - rows[-1][0][0]) > row_tol:
            rows.append([w])
        else:
            rows[-1].append(w)

    out_lines: list[str] = []
    for row in rows:
        row.sort(key=lambda w: w[1])
        line_parts: list[str] = []
        prev_right: int | None = None
        for top, left, width, height, txt in row:
            if prev_right is not None:
                gap = left - prev_right
                if gap >= col_gap_threshold:
                    line_parts.append(" | ")
                else:
                    line_parts.append(" ")
            line_parts.append(txt)
            prev_right = left + width
        out_lines.append("".join(line_parts))

    return normalize_ocr_artifacts("\n".join(out_lines))


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


OCR_MAX_PAGES = _int_env("OCR_MAX_PAGES", 50)
OCR_DOCUMENT_TIMEOUT = _int_env("OCR_DOCUMENT_TIMEOUT", 180)
PDF_PAGE_TIMEOUT = _int_env("PDF_PAGE_TIMEOUT", 20)
OCR_PAGE_TIMEOUT = _int_env("OCR_PAGE_TIMEOUT", 25)
OCR_MAX_PDF_BYTES = _int_env("OCR_MAX_PDF_BYTES", 50 * 1024 * 1024)





def _render_page(pdf_path: Path, page_number: int, dpi: int, poppler_dir: str | None, timeout: float) -> bytes:
    executable = shutil.which("pdftoppm", path=poppler_dir)
    if executable is None:
        raise FileNotFoundError("pdftoppm is unavailable")
    check_ingestion_cancelled()
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="notice-page-") as directory:
        output_base = Path(directory) / "page"
        args = [
            executable, "-f", str(page_number), "-l", str(page_number),
            "-r", str(dpi), "-scale-to", "3200", "-singlefile",
            str(pdf_path.resolve()), str(output_base),
        ]
        with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
            try:
                while True:
                    check_ingestion_cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(args, timeout)
                    try:
                        _, error = process.communicate(timeout=min(remaining, 0.25))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                output = output_base.with_suffix(".ppm")
                if process.returncode or not output.is_file():
                    raise RuntimeError(error.decode(errors="replace").strip() or "Poppler returned no image")
                return output.read_bytes()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()


def extract_pages_with_ocr(
    pdf_path: str | Path,
    first_page: int | None = None,
    last_page: int | None = None,
    layout_aware: bool = True,
    *,
    selected_pages: set[int] | None = None,
) -> list[str]:
    """OCR a bounded page range, leaving empty entries for unprocessed pages."""
    check_ingestion_cancelled()
    try:
        from pdf2image import pdfinfo_from_path
        from PIL import Image
        import pytesseract
    except ImportError as exc:
        logger.warning("OCR dependencies unavailable: %s", exc)
        return []

    pdf_path = Path(pdf_path)
    try:
        if pdf_path.is_file() and pdf_path.stat().st_size > OCR_MAX_PDF_BYTES:
            logger.warning("Skipping OCR for %s: file size exceeds OCR_MAX_PDF_BYTES (%s bytes)", pdf_path, OCR_MAX_PDF_BYTES)
            return []
    except OSError:
        pass

    os.environ.setdefault("OMP_THREAD_LIMIT", os.getenv("OCR_TESSERACT_THREADS", "1"))
    poppler_dir = get_poppler_path()
    try:
        page_count = pdfinfo_from_path(str(pdf_path), poppler_path=poppler_dir, timeout=10)["Pages"]
    except CancelledError:
        raise
    except Exception as exc:
        logger.warning("Cannot read page count for %s: %s", pdf_path, exc)
        return []

    start = max(first_page or 1, 1)
    end = min(last_page or page_count, page_count)
    if end < start:
        return []
    pages = [""] * (end - start + 1)
    targets = sorted(page for page in selected_pages if start <= page <= end) if selected_pages is not None else range(start, end + 1)
    if len(targets) > OCR_MAX_PAGES:
        logger.warning("OCR limited to %d of %d requested pages for %s", OCR_MAX_PAGES, len(targets), pdf_path)
    deadline = time.monotonic() + OCR_DOCUMENT_TIMEOUT
    dpi = min(400, max(72, int(os.getenv("OCR_DPI", "250"))))

    for page_number in targets[:OCR_MAX_PAGES]:
        check_ingestion_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning("OCR budget exhausted for %s before page %s", pdf_path, page_number)
            break
        try:
            rendered = _render_page(pdf_path, page_number, dpi, poppler_dir, min(remaining, PDF_PAGE_TIMEOUT))
            check_ingestion_cancelled()
            with Image.open(BytesIO(rendered)) as image:
                processed = preprocess_ocr_image(image)
                check_ingestion_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                timeout = min(remaining, OCR_PAGE_TIMEOUT)
                text = (
                    ocr_image_layout_aware(processed, timeout=timeout)
                    if layout_aware
                    else normalize_ocr_artifacts(pytesseract.image_to_string(processed, timeout=timeout) or "")
                )
            check_ingestion_cancelled()
            pages[page_number - start] = text
        except CancelledError:
            raise
        except Exception as exc:
            logger.warning("OCR failed for %s page %s: %s", pdf_path, page_number, exc)
    return pages


def ocr_single_page(pdf_path: str | Path, page_number: int) -> str:
    """Run OCR on a single 1-based page number."""
    pages = extract_pages_with_ocr(
        pdf_path,
        first_page=page_number,
        last_page=page_number,
    )
    return pages[0] if pages else ""


def extract_pages_from_pdf(
    pdf_path: str | Path,
    enable_ocr_fallback: bool = True,
) -> list[str]:
    """
    Extract PDF text while preserving page boundaries.
    Page numbers are represented by list index: index 0 = page 1, index 1 = page 2, etc.

    Fault-tolerant features:
    - Handles pypdf LimitReachedError on oversized or cyclic content streams.
    - Isolates page-level failures so one broken page does not fail the document.
    - Automatically falls back to OCR if native text is absent, unmapped, or corrupted.
    """
    check_ingestion_cancelled()
    try:
        reader = PdfReader(str(pdf_path))
        page_count = len(reader.pages)
    except CancelledError:
        raise
    except Exception as exc:
        logger.warning("Cannot read PDF %s with pypdf: %s", pdf_path, exc)
        if enable_ocr_fallback:
            ocr_pages = extract_pages_with_ocr(pdf_path)
            if any(ocr_pages):
                return ocr_pages
        raise

    pages = [""] * page_count
    unreadable_pages = set()
    for index in range(page_count):
        check_ingestion_cancelled()
        try:
            pages[index] = reader.pages[index].extract_text() or ""
        except CancelledError:
            raise
        except Exception as exc:
            logger.warning("Native extraction failed for %s page %s: %s", pdf_path, index + 1, exc)
        if enable_ocr_fallback and not is_text_usable(pages[index]):
            unreadable_pages.add(index + 1)

    if unreadable_pages:
        ocr_pages = extract_pages_with_ocr(pdf_path, selected_pages=unreadable_pages)
        for page_number in unreadable_pages:
            index = page_number - 1
            if index < len(ocr_pages):
                ocr_text = ocr_pages[index]
                if is_text_usable(ocr_text) or (not pages[index].strip() and ocr_text.strip()):
                    pages[index] = ocr_text

    return pages


def extract_text_from_pdf(
    pdf_path: str | Path,
    enable_ocr_fallback: bool = True,
) -> str:
    """
    Backwards-compatible full-document text extraction.
    """
    pages = extract_pages_from_pdf(pdf_path, enable_ocr_fallback=enable_ocr_fallback)

    return "\n".join(
        page
        for page in pages
        if page
    )
