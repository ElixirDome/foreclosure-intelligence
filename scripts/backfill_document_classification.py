"""
Database Backfill Script:
1. Classifies all Document records across the database using domain SARFAESI classification.
2. Updates document_type (sale_notice, record_of_rights, photographs, tender_terms, title_deed, etc.)
   replacing obsolete generic 'auction_notice' tags.
3. Cleanses property.extra_data['noticeUrl']: ensures auxiliary documents (site photos, ROR, terms)
   are never falsely tagged as the primary sale notice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
from collections import Counter
from app.database import SessionLocal
from app.models import Property, Document, PropertyDocument
from app.services.document_classification import classify_auction_document, select_primary_sale_notice

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("backfill_docs")


def run_document_classification_backfill():
    db = SessionLocal()
    try:
        # 1. Classify all documents
        docs = db.query(Document).all()
        logger.info(f"Loaded {len(docs)} documents for classification.")

        type_counter = Counter()
        updated_docs = 0

        for doc in docs:
            c = classify_auction_document(doc.title, doc.filename)
            new_type = c["document_type"]
            type_counter[new_type] += 1
            if doc.document_type != new_type:
                doc.document_type = new_type
                updated_docs += 1

        db.flush()
        logger.info(f"Updated {updated_docs} documents. Distribution: {dict(type_counter)}")

        # 2. Audit and cleanse properties
        props = db.query(Property).all()
        logger.info(f"Auditing {len(props)} properties for notice accuracy.")

        cleared_notices = 0
        updated_notices = 0

        for p in props:
            if not p.extra_data:
                continue

            # Fetch linked documents for this property
            prop_docs = (
                db.query(Document)
                .join(PropertyDocument, PropertyDocument.document_id == Document.id)
                .filter(PropertyDocument.property_id == p.id)
                .all()
            )

            if not prop_docs:
                continue

            doc_dicts = [
                {
                    "filepath": d.source_url or "",
                    "description": d.title or "",
                    "filename": d.filename or "",
                }
                for d in prop_docs
            ]

            genuine_url, best_c = select_primary_sale_notice(doc_dicts)
            extra = dict(p.extra_data)
            current_notice = extra.get("noticeUrl")

            if genuine_url:
                if current_notice != genuine_url:
                    extra["noticeUrl"] = genuine_url
                    p.extra_data = extra
                    updated_notices += 1
            else:
                # No genuine sale notice uploaded by bank (auxiliary files only, e.g. Lot 1006)
                if current_notice:
                    logger.info(f"Property {p.id}: clearing misidentified noticeUrl '{current_notice}' (auxiliary documents only)")
                    extra["noticeUrl"] = None
                    p.extra_data = extra
                    cleared_notices += 1

        db.commit()
        logger.info(f"Property Notice Audit Complete:")
        logger.info(f" - Misidentified notices cleared: {cleared_notices}")
        logger.info(f" - Genuine notices refreshed: {updated_notices}")

        # 3. Verification of Lot 1006
        p1006 = db.query(Property).filter(Property.id == 1006).first()
        if p1006:
            p1006_docs = (
                db.query(Document)
                .join(PropertyDocument, PropertyDocument.document_id == Document.id)
                .filter(PropertyDocument.property_id == 1006)
                .all()
            )
            logger.info("Verified Lot 1006:")
            logger.info(f"  ID: {p1006.id}")
            logger.info(f"  extra_data noticeUrl: {p1006.extra_data.get('noticeUrl')}")
            for d in p1006_docs:
                logger.info(f"  Doc {d.id}: {d.title} -> {d.document_type} (filename: {d.filename})")

    finally:
        db.close()


if __name__ == "__main__":
    run_document_classification_backfill()
