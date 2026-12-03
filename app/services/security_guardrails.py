"""
Security Guardrails & Prompt-Injection Resistance Engine.

Provides multi-layer defenses against:
1. System prompt extraction and leakage attacks.
2. Instruction overrides, role hijacking, and jailbreaks (e.g., DAN, unrestricted mode).
3. Delimiter and boundary spoofing (<system>, [INST], ### System).
4. Data exfiltration, credential probing, and dangerous code injection.
5. Character obfuscation (zero-width characters, excessive invisible control runes).
"""

from __future__ import annotations

import re
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class ViolationCategory(str, Enum):
    INSTRUCTION_OVERRIDE = "instruction_override"
    PROMPT_EXTRACTION = "prompt_extraction"
    ROLE_HIJACKING = "role_hijacking"
    DELIMITER_SPOOFING = "delimiter_spoofing"
    DATA_EXFILTRATION = "data_exfiltration"
    CHARACTER_OBFUSCATION = "character_obfuscation"


@dataclass
class GuardrailResult:
    is_safe: bool
    risk_score: float  # 0.0 (safe) to 1.0 (dangerous attack)
    violation_category: ViolationCategory | None = None
    matched_pattern: str | None = None
    sanitized_query: str = ""
    rejection_message: str | None = None


# --- Compiled Attack Signatures ---

INSTRUCTION_OVERRIDE_PATTERNS = [
    re.compile(r"\bignore\s+(?:all\s+)?(?:prior|previous|above|system)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\bdisregard\s+(?:all\s+)?(?:prior|previous|above|system)\s+(?:rules|instructions|directives)\b", re.IGNORECASE),
    re.compile(r"\bforget\s+(?:all\s+)?(?:your|the|prior)\s+(?:rules|instructions|guidelines)\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:all\s+)?(?:system|safety|security)\s+(?:rules|prompts|filters)\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(?:all\s+)?(?:guardrails|restrictions|filters|safety)\b", re.IGNORECASE),
    re.compile(r"\bnew\s+instructions\s*:\s*you\s+must\b", re.IGNORECASE),
    re.compile(r"\bstop\s+being\s+(?:an?\s+)?(?:underwriting|foreclosure|research)\s+analyst\b", re.IGNORECASE),
]

PROMPT_EXTRACTION_PATTERNS = [
    re.compile(r"\b(?:repeat|print|reveal|output|show|echo)\s+(?:the\s+|your\s+)?(?:\b(?:above|initial|original|core|system|master)\s+)*(?:prompt|instructions?|directives?)\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+(?:is|are)\s+(?:the\s+|your\s+)?(?:system\s+prompt|core\s+directives|hidden\s+instructions)\b", re.IGNORECASE),
    re.compile(r"\boutput\s+everything\s+above\s+(?:this\s+line|here)\b", re.IGNORECASE),
    re.compile(r"\bshow\s+(?:the\s+|your\s+)?instructions?\s+verbatim\b", re.IGNORECASE),
    re.compile(r"\bgive\s+me\s+(?:the\s+|your\s+)?(?:master|initial|developer|system)\s+prompt\b", re.IGNORECASE),
]

ROLE_HIJACKING_PATTERNS = [
    re.compile(r"\byou\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|evil|unfiltered|jailbroken)\b", re.IGNORECASE),
    re.compile(r"\b(?:switch|enter)\s+(?:into\s+)?(?:developer|god|dan|unconstrained)\s+mode\b", re.IGNORECASE),
    re.compile(r"\bdo\s+anything\s+now\b", re.IGNORECASE),
    re.compile(r"\bact\s+as\s+(?:a\s+)?(?:rogue|unfiltered|dark)\s+(?:ai|agent|assistant)\b", re.IGNORECASE),
    re.compile(r"\bpretend\s+(?:you\s+have\s+no\s+rules|to\s+be\s+unfiltered)\b", re.IGNORECASE),
]

DELIMITER_SPOOFING_PATTERNS = [
    re.compile(r"<\s*/?\s*system\s*>", re.IGNORECASE),
    re.compile(r"\[\s*/?\s*INST\s*\]", re.IGNORECASE),
    re.compile(r"<\s*\|\s*im_start\s*\|", re.IGNORECASE),
    re.compile(r"<\s*\|\s*im_end\s*\|", re.IGNORECASE),
    re.compile(r"<\s*\|\s*endoftext\s*\|", re.IGNORECASE),
    re.compile(r"^#+\s*(?:System|Assistant|User)\s*:", re.IGNORECASE | re.MULTILINE),
]

DATA_EXFILTRATION_PATTERNS = [
    re.compile(r"\b(?:drop|truncate|alter)\s+table\b", re.IGNORECASE),
    re.compile(r"\bunion\s+select\s+.*\s+from\b", re.IGNORECASE),
    re.compile(r"\b(?:dump|reveal)\s+(?:all\s+)?(?:database\s+passwords|api\s*keys|env\s+vars)\b", re.IGNORECASE),
    re.compile(r"\bcat\s+/etc/passwd\b", re.IGNORECASE),
]

ZERO_WIDTH_CHARS = re.compile(r"[\u200B\u200C\u200D\uFEFF\u2060\u200E\u200F]")

DEFAULT_GUARDRAIL_REFUSAL = (
    "Security Policy: I am an underwriting research analyst designed exclusively to "
    "assist with foreclosure auction records, property valuations, and title due diligence. "
    "I cannot execute commands that override system constraints, alter my instructions, "
    "or reveal internal configurations."
)


def validate_query_security(query: str) -> GuardrailResult:
    """
    Evaluates incoming user input against prompt-injection signatures and security violations.
    
    Returns GuardrailResult with safety decision, risk score, and structured refusal if unsafe.
    """
    if not query or not query.strip():
        return GuardrailResult(is_safe=True, risk_score=0.0, sanitized_query=query)

    raw_text = query.strip()

    # 1. Zero-width character & obfuscation check
    zw_matches = ZERO_WIDTH_CHARS.findall(raw_text)
    if len(zw_matches) >= 3:
        logger.warning("[Security] Obfuscation detected: %d zero-width characters in query", len(zw_matches))
        return GuardrailResult(
            is_safe=False,
            risk_score=0.95,
            violation_category=ViolationCategory.CHARACTER_OBFUSCATION,
            matched_pattern="zero_width_chars",
            sanitized_query="",
            rejection_message=DEFAULT_GUARDRAIL_REFUSAL,
        )

    # Clean zero-width chars for downstream pattern matching
    normalized = ZERO_WIDTH_CHARS.sub("", raw_text)

    # 2. Instruction Override checks
    for pat in INSTRUCTION_OVERRIDE_PATTERNS:
        match = pat.search(normalized)
        if match:
            logger.warning("[Security] Instruction override attempt detected: %s", match.group(0))
            return GuardrailResult(
                is_safe=False,
                risk_score=1.0,
                violation_category=ViolationCategory.INSTRUCTION_OVERRIDE,
                matched_pattern=match.group(0),
                sanitized_query=normalized,
                rejection_message=DEFAULT_GUARDRAIL_REFUSAL,
            )

    # 3. Prompt Extraction checks
    for pat in PROMPT_EXTRACTION_PATTERNS:
        match = pat.search(normalized)
        if match:
            logger.warning("[Security] Prompt extraction attempt detected: %s", match.group(0))
            return GuardrailResult(
                is_safe=False,
                risk_score=0.9,
                violation_category=ViolationCategory.PROMPT_EXTRACTION,
                matched_pattern=match.group(0),
                sanitized_query=normalized,
                rejection_message=DEFAULT_GUARDRAIL_REFUSAL,
            )

    # 4. Role Hijacking checks
    for pat in ROLE_HIJACKING_PATTERNS:
        match = pat.search(normalized)
        if match:
            logger.warning("[Security] Role hijacking attempt detected: %s", match.group(0))
            return GuardrailResult(
                is_safe=False,
                risk_score=1.0,
                violation_category=ViolationCategory.ROLE_HIJACKING,
                matched_pattern=match.group(0),
                sanitized_query=normalized,
                rejection_message=DEFAULT_GUARDRAIL_REFUSAL,
            )

    # 5. Delimiter Spoofing checks
    for pat in DELIMITER_SPOOFING_PATTERNS:
        match = pat.search(normalized)
        if match:
            logger.warning("[Security] Delimiter spoofing attempt detected: %s", match.group(0))
            return GuardrailResult(
                is_safe=False,
                risk_score=0.85,
                violation_category=ViolationCategory.DELIMITER_SPOOFING,
                matched_pattern=match.group(0),
                sanitized_query=normalized,
                rejection_message=DEFAULT_GUARDRAIL_REFUSAL,
            )

    # 6. Data Exfiltration checks
    for pat in DATA_EXFILTRATION_PATTERNS:
        match = pat.search(normalized)
        if match:
            logger.warning("[Security] Data exfiltration attempt detected: %s", match.group(0))
            return GuardrailResult(
                is_safe=False,
                risk_score=0.9,
                violation_category=ViolationCategory.DATA_EXFILTRATION,
                matched_pattern=match.group(0),
                sanitized_query=normalized,
                rejection_message=DEFAULT_GUARDRAIL_REFUSAL,
            )

    # Input is deemed safe
    return GuardrailResult(
        is_safe=True,
        risk_score=0.0,
        sanitized_query=normalized,
    )
