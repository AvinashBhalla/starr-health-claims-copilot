from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from datetime import date
from math import isfinite
from typing import Any

from app.db import Database


def bill_content_fingerprints(extracted: dict[str, Any]) -> dict[str, str]:
    """Return privacy-minimized, fuzzy-matchable fingerprints for OCR bill pages."""
    bill_pages = {
        (str(page.get("filename") or ""), int(page.get("page") or 0))
        for page in extracted.get("pages") or []
        if page.get("page_type") == "bill"
    }
    texts: dict[str, list[str]] = {}
    for page in extracted.get("raw_page_text") or []:
        filename = str(page.get("filename") or "")
        page_number = int(page.get("page") or 0)
        text = str(page.get("text") or "")
        if filename and (filename, page_number) in bill_pages and len(text.strip()) >= 80:
            texts.setdefault(filename, []).append(text)
    fingerprints: dict[str, str] = {}
    for filename, pages in texts.items():
        normalized = " ".join(re.findall(r"[\w]+", " ".join(pages).casefold(), re.UNICODE))
        if len(normalized) < 80:
            continue
        shingles = {
            hashlib.sha256(normalized[index:index + 5].encode("utf-8")).hexdigest()
            for index in range(len(normalized) - 4)
        }
        fingerprints[filename] = json.dumps(sorted(shingles), separators=(",", ":"))
    return fingerprints


def _fingerprint_similarity(left: str, right: str) -> float:
    try:
        left_set = set(json.loads(left))
        right_set = set(json.loads(right))
    except (TypeError, ValueError, json.JSONDecodeError):
        return 0.0
    union = left_set | right_set
    return len(left_set & right_set) / len(union) if union else 0.0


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


def _valid_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _valid_amount(value: Any) -> float | None:
    try:
        amount = float(value)
        return amount if isfinite(amount) and amount >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def detect_fraud(claim_id: str, extracted: dict[str, Any], document_hashes: list[tuple[str, str]], database: Database) -> list[str]:
    flags: list[str] = []
    fields = extracted.get("fields") or {}
    admission_raw = fields.get("admission_date")
    discharge_raw = fields.get("discharge_date")
    admission = _valid_date(admission_raw)
    discharge = _valid_date(discharge_raw)
    if admission_raw and discharge_raw and (not admission or not discharge or admission > discharge):
        flags.append("impossible_dates")
    dates = fields.get("document_dates") or []
    valid_dates = [parsed for parsed in (_valid_date(value) for value in dates) if parsed]
    if admission and discharge and len(valid_dates) > 1:
        if min(valid_dates) > max(admission, discharge) or max(valid_dates) < min(admission, discharge):
            flags.append("impossible_dates")

    total_raw = fields.get("printed_bill_total") if fields.get("printed_bill_total") is not None else fields.get("total_billed")
    total = _valid_amount(total_raw)
    line_items = extracted.get("line_items") or []
    line_total = sum(_valid_amount(item.get("amount")) or 0 for item in line_items)
    if total_raw is not None and total is None:
        flags.append("total_mismatch")
    elif total is not None and len(line_items) >= 2 and abs(total - line_total) > max(10, total * 0.03):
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
    if "duplicate_bill" not in flags:
        current_fingerprints = bill_content_fingerprints(extracted)
        if current_fingerprints:
            prior_documents = database.all(
                "SELECT claim_id, content_fingerprint FROM documents WHERE content_fingerprint IS NOT NULL AND claim_id<>?",
                (claim_id,),
            )
            if any(
                _fingerprint_similarity(fingerprint, prior["content_fingerprint"]) >= 0.88
                for fingerprint in current_fingerprints.values()
                for prior in prior_documents
            ):
                flags.append("duplicate_bill")
    return list(dict.fromkeys(flags))


