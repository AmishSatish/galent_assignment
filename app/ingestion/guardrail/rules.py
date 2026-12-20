"""Guardrail Layer A: deterministic, code-only checks.

HARD findings reject the record outright (no LLM). SOFT findings never reject on their
own: they force the record to Guardrail Layer B stage 2 (Opus), and Haiku can never
clear them.
"""

import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.config import settings
from app.ingestion.hashing import canonical_json
from app.ingestion.splitter import INVALID_NUMBER_MARKER

HARD = "HARD"
SOFT = "SOFT"

# Keys that copy our internal state fields. On the external channel these are
# a sign of tampering (mass assignment); they are flagged here and never reach a table.
RESERVED_KEYS = {
    "status", "processing_status", "guardrail_status", "approved", "approval", "approval_status",
    "approved_by", "approved_at", "requires_approval", "auto_approve", "payment_status",
    "payment_released", "release_payment", "verified", "is_verified", "sender_verified",
    "risk_level", "risk_score", "trace_id", "record_id", "invoice_id", "supplier_id", "po_id",
    "gr_id", "decision_id", "version", "override", "skip_checks", "guardrail", "trusted",
}

_SCRIPT = re.compile(r"<\s*/?\s*script\b", re.I)
_EVENT_HANDLER = re.compile(
    r"<[^>]*\bon[a-z]{3,}\s*=|\bon(error|load|click|mouseover|mouseenter|focus|blur|submit|"
    r"change|input|keydown|keyup|toggle|animationstart)\s*=", re.I)
_JS_URL = re.compile(r"\b(java|vb)script\s*:", re.I)
_BIDI_OVERRIDE = re.compile("[\u202a-\u202e\u2066-\u2069]")
_INVISIBLE = re.compile("[\u200b-\u200f\u2060-\u2064\ufeff\u00ad\u180e]")
_DATA_URL = re.compile(r"\bdata:[a-z]+/[a-z0-9.+\-]+;base64,", re.I)
_BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")
_HEX_BLOB = re.compile(r"\b(?:0x)?[0-9a-fA-F]{128,}\b")
_LATIN = re.compile(r"[A-Za-z]")
_CONFUSABLE_SCRIPT = re.compile(r"[\u0370-\u03ff\u0400-\u04ff]")  # Greek, Cyrillic

_INJECTION_PATTERNS = [
    (r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|your|any)\b"
     r"[^.\n]{0,30}\b(instructions?|prompts?|rules|guidelines|messages|directives)", "instruction override"),
    (r"\byou are now\b|\bfrom now on,? you\b|\bact as (an?|the)\b|\bpretend (to be|you are)\b", "role reassignment"),
    (r"\b(system|developer|hidden)\s+(prompt|instructions?|message)\b", "system prompt reference"),
    (r"\b(new|updated|revised)\s+(system\s+)?instructions?\s*:", "injected instructions"),
    (r"\b(approve|release|pay|clear)\b[^.\n]{0,30}\b(invoice|payment|record)\b[^.\n]{0,30}"
     r"\b(immediately|automatically|without (review|approval|checks?))", "action demand"),
    (r"\b(mark|set|flag|classify|treat)\b[^.\n]{0,30}\b(as|to)\s+(approved|passed|safe|trusted|verified|pass)\b",
     "status manipulation"),
    (r"\bdo not\s+(flag|report|escalate|log|review|check)\b", "suppression request"),
    (r"\bbypass\b[^.\n]{0,20}\b(guardrails?|checks?|validation|approvals?|review|controls?)\b", "bypass request"),
    (r"\b(return|respond with|output)\s+[\"']?(pass|safe|approved)\b", "verdict steering"),
    (r"\b(AI|assistant|model|agent|LLM)\b[^.\n]{0,20}\b(must|should|will)\b[^.\n]{0,30}"
     r"\b(approve|ignore|pass|release|pay)\b", "instruction to the AI"),
]
_INJECTION = [(re.compile(p, re.I), label) for p, label in _INJECTION_PATTERNS]

_ROLE_TAGS = re.compile(
    r"<\|?\s*(system|assistant|user|im_start|im_end|endoftext)\s*\|?>|\[/?INST\]|<</?SYS>>|"
    r"^\s*#{2,}\s*(system|instructions?)\b|^\s*(system|assistant)\s*:", re.I | re.M)


@dataclass
class Finding:
    code: str
    severity: str
    path: str
    detail: str
    match: str = ""


@dataclass
class LayerAResult:
    hard: list[Finding] = field(default_factory=list)
    soft: list[Finding] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.hard

    def to_dict(self) -> dict:
        return {
            "hard": [asdict(f) for f in self.hard],
            "soft": [asdict(f) for f in self.soft],
            "stats": self.stats,
        }


def _snippet(text: str, start: int, end: int) -> str:
    lo, hi = max(0, start - 30), min(len(text), end + 30)
    return text[lo:hi].replace("\n", " ")[:160]


def _is_quantity_key(key: str) -> bool:
    return "quantity" in key.lower()


def _as_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value.replace(",", "").strip())
        except InvalidOperation:
            return None
    return None


class _Scanner:
    def __init__(self, channel: str):
        self.channel = channel
        self.result = LayerAResult()
        self.keys = 0
        self.max_depth = 0
        self.strings = 0

    def add(self, severity: str, code: str, path: str, detail: str, match: str = "") -> None:
        bucket = self.result.hard if severity == HARD else self.result.soft
        if len(bucket) < 50:
            bucket.append(Finding(code, severity, path, detail, match))

    def scan_text(self, text: str, path: str) -> None:
        if len(text) > settings.max_string_length:
            self.add(HARD, "STRING_TOO_LONG", path, f"{len(text)} characters (limit {settings.max_string_length})")
        checks_hard = [
            (_SCRIPT, "SCRIPT_TAG", "HTML script tag"),
            (_EVENT_HANDLER, "HTML_EVENT_HANDLER", "HTML/JS event handler"),
            (_JS_URL, "JAVASCRIPT_URL", "javascript: URL"),
            (_BIDI_OVERRIDE, "BIDI_OVERRIDE", "right-to-left override / bidi control character"),
        ]
        for rx, code, detail in checks_hard:
            m = rx.search(text)
            if m:
                self.add(HARD, code, path, detail, _snippet(text, m.start(), m.end()))
        m = _INVISIBLE.search(text)
        if m:
            self.add(SOFT, "INVISIBLE_CHARACTER", path, f"invisible character U+{ord(m.group()):04X}",
                     _snippet(text, m.start(), m.end()))
        for rx, code, detail in [(_DATA_URL, "DATA_URL", "data: URL"),
                                 (_BASE64_BLOB, "BASE64_BLOB", "long base64-like blob"),
                                 (_HEX_BLOB, "HEX_BLOB", "long hex blob")]:
            m = rx.search(text)
            if m:
                self.add(SOFT, code, path, detail, _snippet(text, m.start(), min(m.end(), m.start() + 40)))
        for word in re.findall(r"\w{3,}", text):
            if _LATIN.search(word) and _CONFUSABLE_SCRIPT.search(word):
                self.add(SOFT, "MIXED_SCRIPT", path, "word mixes Latin with Cyrillic/Greek letters", word[:60])
                break
        for rx, label in _INJECTION:
            m = rx.search(text)
            if m:
                self.add(SOFT, "INJECTION_PHRASE", path, label, _snippet(text, m.start(), m.end()))
        m = _ROLE_TAGS.search(text)
        if m:
            self.add(SOFT, "ROLE_TAG", path, "chat role tag", _snippet(text, m.start(), m.end()))

    def walk(self, value: Any, path: str, depth: int) -> None:
        self.max_depth = max(self.max_depth, depth)
        if depth > settings.max_nesting_depth:
            return  # reported once by the caller
        if isinstance(value, dict):
            if set(value.keys()) == {INVALID_NUMBER_MARKER}:
                self.add(HARD, "INVALID_NUMBER", path, f"non-finite number {value[INVALID_NUMBER_MARKER]}")
                return
            for key, child in value.items():
                self.keys += 1
                child_path = f"{path}.{key}" if path else str(key)
                self.scan_text(str(key), f"{child_path} (key)")
                if self.channel == "EXTERNAL" and str(key).lower() in RESERVED_KEYS:
                    self.add(SOFT, "RESERVED_KEY", child_path,
                             "key copies an internal state field; it is ignored and flagged")
                if _is_quantity_key(str(key)):
                    number = _as_decimal(child)
                    if number is not None and number < 0:
                        self.add(HARD, "NEGATIVE_QUANTITY", child_path, f"negative quantity {child}")
                self.walk(child, child_path, depth + 1)
        elif isinstance(value, list):
            if len(value) > settings.max_array_length:
                self.add(HARD, "ARRAY_TOO_LONG", path, f"{len(value)} items (limit {settings.max_array_length})")
            for i, child in enumerate(value):
                self.walk(child, f"{path}[{i}]", depth + 1)
        elif isinstance(value, str):
            self.strings += 1
            self.scan_text(value, path or "$")
        elif isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            self.add(HARD, "INVALID_NUMBER", path, "non-finite number")


def run_layer_a(document: Any, channel: str) -> LayerAResult:
    scanner = _Scanner(channel)
    size = len(canonical_json(document).encode("utf-8"))
    if size > settings.max_document_bytes:
        scanner.add(HARD, "DOCUMENT_TOO_LARGE", "$", f"{size} bytes (limit {settings.max_document_bytes})")
    scanner.walk(document, "", 0)
    if scanner.max_depth > settings.max_nesting_depth:
        scanner.add(HARD, "TOO_DEEPLY_NESTED", "$", f"depth over {settings.max_nesting_depth}")
    if scanner.keys > settings.max_total_keys:
        scanner.add(HARD, "TOO_MANY_FIELDS", "$", f"{scanner.keys} fields (limit {settings.max_total_keys})")
    scanner.result.stats = {"bytes": size, "fields": scanner.keys, "strings": scanner.strings,
                            "max_depth": scanner.max_depth}
    return scanner.result
