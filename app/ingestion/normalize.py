"""Normalisation helpers used for duplicate-invoice detection."""

import re
import unicodedata

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)

# Common look-alike characters folded to the Latin/digit character they imitate.
_LOOKALIKES = str.maketrans({
    "О": "O", "о": "O", "Ο": "O", "ο": "O",  # Cyrillic / Greek O
    "А": "A", "а": "A", "Α": "A",
    "В": "B", "Β": "B",
    "Е": "E", "е": "E", "Ε": "E",
    "К": "K", "Κ": "K",
    "М": "M", "Μ": "M",
    "Н": "H", "Η": "H",
    "Р": "P", "р": "P", "Ρ": "P",
    "С": "C", "с": "C",
    "Т": "T", "Τ": "T",
    "Х": "X", "х": "X", "Χ": "X",
    "І": "I", "і": "I", "Ι": "I", "ӏ": "I",
    "Ѕ": "S", "ѕ": "S",
    "Ј": "J", "ј": "J",
})

_SEPARATORS = re.compile(r"[\s\-/.]+")


def normalize_invoice_number(value: str, strip_leading_zeros: bool = True) -> str:
    """INV-00123, inv 123 and ＩＮＶ/0123 all normalise to INV123.

    Steps: NFKC, drop zero-width characters, fold look-alikes, uppercase, trim and
    collapse spaces, optionally strip leading zeros of each digit run, then remove
    separators (- / . and spaces).
    """
    text = unicodedata.normalize("NFKC", value or "")
    text = text.translate(_ZERO_WIDTH).translate(_LOOKALIKES).upper().strip()
    text = re.sub(r"\s+", " ", text)
    if strip_leading_zeros:
        # Per digit run, before separators are removed: 2026/0042 -> 2026/42.
        text = re.sub(r"(?<![0-9])0+(?=[0-9])", "", text)
    return _SEPARATORS.sub("", text)


def email_domain(address: str | None) -> str:
    if not address or "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].strip().lower()
