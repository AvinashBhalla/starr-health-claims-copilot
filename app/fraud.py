from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from app.db import Database


def _normalize_name(raw: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", raw.lower()).split())


def _names_from_text(text: str) -> list[str]:
    patterns = (
        r"(?:patient\s*name|name\s*of\s*patient|insured\s*name|member\s*name)\s*[:\-]\s*([A-Za-z][A-Za-z .'-]{2,60})",
        r"(?:name)\s*[:\-]\s*([A-Za-z][A-Za-z .'-]{2,60})",
    )
    result = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            value = re.split(r"\s+(?:age|dob|date)\s*[:\-]", match.group(1), maxsplit=1, flags=re.I)[0].strip(" .,:;-|")
            if len(value.split()) >= 2:
                result.append(value)
    return result


def detect_fraud(claim_id: str, extracted: dict[str, Any], document_hashes: list[tuple[str, str]], database: Database) -> list[str]:
    flags: list[str] = []
    fields = extracted.get("fields") or {}
    admission = fields.get("admission_date")
    discharge = fields.get("discharge_date")
    if admission and discharge and admission > discharge:
        flags.append("impossible_dates")
    dates = fields.get("document_dates") or []
    if admission and discharge and len(dates) > 1:
        if min(dates) > max(admission, discharge) or max(dates) < min(admission, discharge):
            flags.append("impossible_dates")

    total = fields.get("printed_bill_total") or fields.get("total_billed")
    line_items = extracted.get("line_items") or []
    line_total = sum(float(item.get("amount") or 0) for item in line_items)
    if total and len(line_items) >= 2 and abs(float(total) - line_total) > max(10, float(total) * 0.03):
        flags.append("total_mismatch")

    names = []
    for page in extracted.get("raw_page_text") or []:
        names.extend(_names_from_text(page.get("text", "")))
    normalized = list(dict.fromkeys(_normalize_name(name) for name in names if _normalize_name(name)))
    if len(normalized) >= 2:
        first = normalized[0]
        if any(SequenceMatcher(None, first, other).ratio() < 0.82 for other in normalized[1:]):
            flags.append("name_age_mismatch")

    ages = []
    for page in extracted.get("raw_page_text") or []:
        ages.extend(int(value) for value in re.findall(r"\bage\s*[:\-]?\s*(\d{1,3})\b", page.get("text", ""), re.I) if int(value) < 125)
    if len(set(ages)) > 1:
        flags.append("name_age_mismatch")

    for digest, filename in document_hashes:
        prior = database.one("SELECT claim_id, filename FROM documents WHERE sha256=? AND claim_id<>? LIMIT 1", (digest, claim_id))
        if prior:
            flags.append("duplicate_bill")
            break
    return list(dict.fromkeys(flags))

