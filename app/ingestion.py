from __future__ import annotations

import hashlib
import math
import mimetypes
import os
import re
import threading
import time
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import pymupdf as fitz
from PIL import Image


DOC_KEYWORDS = {
    "bill": ("final bill", "hospital bill", "invoice", "bill no", "grand total", "room rent", "amount payable"),
    "discharge": ("discharge summary", "date of discharge", "discharge date", "diagnosis", "admission date"),
    "prescription": ("prescription", "rx", "dosage", "tablet", "take one", "prescribed"),
    "id": ("date of birth", "dob", "member id", "policy number", "identity", "aadhaar"),
}
DATE_PATTERNS = [
    re.compile(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b"),
    re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b"),
    re.compile(r"\b(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(20\d{2})\b", re.I),
]
MONTHS = {name.lower(): number for number, name in enumerate(("", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")) if name}
_RAPID_ENGINE: Any = None
_RAPID_LOCK = threading.Lock()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tesseract_image(image: Image.Image) -> str:
    engine_choice = os.getenv("OCR_ENGINE", "auto").strip().lower()
    if engine_choice not in {"auto", "tesseract", "rapidocr"}:
        engine_choice = "auto"

    def tesseract_text() -> str:
        try:
            import pytesseract
            return pytesseract.image_to_string(image, lang="eng+hin").strip()
        except Exception:
            return ""

    def rapid_text() -> str:
        global _RAPID_ENGINE
        try:
            import numpy as np
            import cv2
            from rapidocr_onnxruntime import RapidOCR
            if _RAPID_ENGINE is None:
                with _RAPID_LOCK:
                    if _RAPID_ENGINE is None:
                        _RAPID_ENGINE = RapidOCR()
            rgb = np.asarray(image.convert("RGB"))
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            result, _elapsed = _RAPID_ENGINE(bgr)
            return "\n".join(str(line[1]) for line in (result or []) if len(line) > 1 and str(line[1]).strip())
        except Exception:
            return ""

    if engine_choice == "rapidocr":
        return rapid_text()
    text = tesseract_text()
    if text or engine_choice == "tesseract":
        return text
    return rapid_text()


def _extract_pdf(path: Path) -> list[tuple[str, str]]:
    pages: list[tuple[str, str]] = []
    document = fitz.open(path)
    try:
        for page in document:
            text = page.get_text("text").strip()
            if not text:
                pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
                text = _tesseract_image(image).strip()
            pages.append((text, "pdf"))
    finally:
        document.close()
    return pages


def _extract_image(path: Path) -> list[tuple[str, str]]:
    with Image.open(path) as image:
        return [(_tesseract_image(image.convert("RGB")).strip(), "image")]


def _sarvam_document_pages(path: Path, content_type: str = "mixed") -> list[dict[str, Any]]:
    api_key = os.getenv("SARVAM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("SARVAM_API_KEY is not configured")
    try:
        from sarvamai import SarvamAI
    except ImportError as exc:
        raise RuntimeError("Sarvam OCR SDK is not installed") from exc

    client = SarvamAI(api_subscription_key=api_key)
    suffix = path.suffix.lower()
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    chunks: list[tuple[Path, int]] = []
    with tempfile.TemporaryDirectory(prefix="starr-sarvam-") as temporary:
        if suffix == ".pdf":
            source = fitz.open(path)
            try:
                for start in range(0, source.page_count, 20):
                    chunk = fitz.open()
                    chunk.insert_pdf(source, from_page=start, to_page=min(start + 19, source.page_count - 1))
                    chunk_path = Path(temporary) / f"{start + 1:04d}.pdf"
                    chunk.save(chunk_path)
                    chunk.close()
                    chunks.append((chunk_path, start))
            finally:
                source.close()
        else:
            chunks.append((path, 0))

        result_pages: list[dict[str, Any]] = []
        for chunk_path, page_offset in chunks:
            with chunk_path.open("rb") as handle:
                job = client.doc_ai.parse(
                    file=[(chunk_path.name, handle, mime)],
                    language="hi-IN",
                    content_type=content_type,
                    output_format="json",
                )
            deadline = time.monotonic() + 240
            while str(job.status).lower() not in {"completed", "partially_completed", "failed", "rejected"}:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Sarvam OCR job timed out")
                time.sleep(2)
                job = client.doc_ai.get_status(job_id=job.job_id)
            if str(job.status).lower() not in {"completed", "partially_completed"}:
                raise RuntimeError(f"Sarvam OCR job ended with {job.status}")
            result = client.doc_ai.get_results(job_id=job.job_id)
            documents = _sarvam_value(result, "documents") or []
            if not documents:
                raise RuntimeError("Sarvam OCR returned no document")
            for page in _sarvam_value(documents[0], "pages") or []:
                blocks = sorted(_sarvam_value(page, "blocks") or [], key=lambda item: _sarvam_value(item, "reading_order", 0))
                text = "\n".join(str(_sarvam_value(block, "text", "")).strip() for block in blocks if str(_sarvam_value(block, "text", "")).strip())
                confidences = [float(value) for block in blocks if (value := _sarvam_value(block, "confidence")) is not None]
                result_pages.append({
                    "page": page_offset + int(_sarvam_value(page, "page_num", len(result_pages) + 1)),
                    "text": text,
                    "source_kind": "pdf" if suffix == ".pdf" else "image",
                    "filename": path.name,
                    "ocr_engine": "sarvam-document-ai",
                    "ocr_confidence": round(sum(confidences) / len(confidences), 4) if confidences else None,
                })
        return result_pages


def _sarvam_value(value: Any, key: str, default: Any = None) -> Any:
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def document_pages(path: Path) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    engine_choice = os.getenv("OCR_ENGINE", "auto").strip().lower()
    use_sarvam = engine_choice == "sarvam" or (engine_choice == "auto" and bool(os.getenv("SARVAM_API_KEY", "").strip()))
    if use_sarvam:
        try:
            raw = _sarvam_document_pages(path)
            result = []
            for page in raw:
                lowered = page["text"].lower()
                scores = {category: sum(term in lowered for term in terms) for category, terms in DOC_KEYWORDS.items()}
                result.append({**page, "page_type": max(scores, key=scores.get) if max(scores.values(), default=0) else "other"})
            return result
        except Exception as exc:
            if engine_choice == "sarvam":
                detail = "SARVAM_API_KEY is not configured" if not os.getenv("SARVAM_API_KEY", "").strip() else f"Sarvam OCR unavailable ({type(exc).__name__})"
                return [{"page": 1, "page_type": "other", "text": "", "source_kind": "pdf" if suffix == ".pdf" else "image", "filename": path.name, "ocr_engine": "sarvam-document-ai", "ocr_warning": f"{detail}."}]
            warning = f"Sarvam OCR unavailable ({type(exc).__name__}); local OCR fallback used."
        else:
            warning = None
    else:
        warning = None
    raw_pages = _extract_pdf(path) if suffix == ".pdf" else _extract_image(path) if suffix in {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"} else [("", "unsupported")]
    result = []
    for index, (text, kind) in enumerate(raw_pages, 1):
        lowered = text.lower()
        scores = {category: sum(term in lowered for term in terms) for category, terms in DOC_KEYWORDS.items()}
        page_type = max(scores, key=scores.get) if max(scores.values(), default=0) else "other"
        page = {"page": index, "page_type": page_type, "text": text, "source_kind": kind, "filename": path.name, "ocr_engine": "tesseract/rapidocr"}
        if warning:
            page["ocr_warning"] = warning
        result.append(page)
    return result


def _parse_date(raw: str) -> str | None:
    raw = raw.strip()
    for pattern_index, pattern in enumerate(DATE_PATTERNS):
        match = pattern.search(raw)
        if not match:
            continue
        try:
            values = match.groups()
            if pattern_index == 0:
                year, month, day = map(int, values)
            elif pattern_index == 1:
                day, month, year = map(int, values)
            else:
                day = int(values[0])
                month = next(v for k, v in MONTHS.items() if k.startswith(values[1].lower()[:3]))
                year = int(values[2])
            return date(year, month, day).isoformat()
        except (ValueError, StopIteration):
            continue
    return None


def _amount(raw: str) -> float | None:
    try:
        raw = _normalize_ocr_money_punctuation(raw).replace("₹", "").replace("Rs", "").strip()
        if raw.count(",") >= 2:
            groups = raw.split(",")
            if len(groups[-1]) == 2 and len(groups[-2]) == 3:
                raw = ",".join(groups[:-1]) + "." + groups[-1]
        value = float(raw.replace(",", ""))
        return value if math.isfinite(value) and value >= 0 else None
    except ValueError:
        return None


def _normalize_ocr_money_punctuation(value: str) -> str:
    """Repair common OCR separator substitutions while preserving decimal cents."""
    value = value.replace(";", ",")
    value = re.sub(r"(?<!\d)(\d{1,3})\.(\d{3})\.(\d{2})(?!\d)", r"\1,\2.\3", value)
    value = re.sub(r"(\d(?:[\d,]*\d)?)\.\.(\d{2})(?!\d)", r"\1.\2", value)
    return value


def _is_total_label(line: str) -> bool:
    lowered = line.lower().strip(" :.-")
    if lowered in {"total", "grand total", "amount payable", "net payable"}:
        return True
    amount_match = _amount_match(line)
    if amount_match:
        label = line[:amount_match.start()].strip(" :.-").lower()
        if label in {"total", "grand total", "amount payable", "net payable"} or re.fullmatch(r"total\s+(?:bill|amount|charges|billed|payable|due)", label):
            return True
    return bool(re.search(r"\bgrand\s+total\b|\btotal\s+(?:bill|amount|charges|billed)\b|\bamount\s+payable\b|\bnet\s+payable\b", lowered))


def _amount_match(line: str) -> re.Match[str] | None:
    return re.search(r"(?:₹\s*|rs\s*)?((?:\d{1,3}(?:,\d{2,3})+|\d{2,})(?:\.\d{1,2})?)\s*$", line, re.I)


def _extract_lines(page: dict[str, Any], total_billed: float | None = None) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    pending_descriptions: list[str] = []
    pending_amounts: list[float] = []
    exclusions = ("admissionkit", "toiletr", "attendant", "documentation", "glove", "telephone", "cosmetic")
    for raw_line in page["text"].splitlines():
        line = _normalize_ocr_money_punctuation(" ".join(raw_line.split()))
        line = re.sub(r"(?<=\d):(?=\d{2}(?:\s|$))", ".", line)
        if len(line) < 3:
            continue
        lowered = line.lower()
        if _is_total_label(line):
            pending_descriptions.clear()
            pending_amounts.clear()
            continue
        normalized_line = re.sub(r"[^a-z]", "", lowered)
        if any(marker in normalized_line for marker in ("signatory", "authorised", "authorized", "particulars", "amountrs", "billno", "policyno", "invoiceno", "gstin", "ipno")):
            pending_descriptions.clear()
            pending_amounts.clear()
            continue
        if any(pattern.search(line) for pattern in DATE_PATTERNS) or re.search(r"\bage\s*[:\-]?\s*\d{1,3}\b", line, re.I):
            pending_descriptions.clear()
            pending_amounts.clear()
            continue
        if re.search(r"\b(?:bill|policy|invoice|ip|member)\s*(?:no|number)\b|\bgstin\b|\b(?:bill|invoice)\s*date\b|\bpatient\b|\bdiagnosis\b|\badmitted\b|\bdischarged\b", lowered):
            pending_descriptions.clear()
            pending_amounts.clear()
            continue
        if re.fullmatch(r"[A-Za-z0-9./_-]+", line) and re.search(r"[A-Za-z]", line) and re.search(r"\d", line):
            pending_descriptions.clear()
            pending_amounts.clear()
            continue

        match = _amount_match(line)
        if match:
            amount = _amount(match.group(1))
            description = line[:match.start()].strip(" -:|\t")
            if amount is None:
                pending_descriptions.clear()
                pending_amounts.clear()
                continue
            if not description:
                if pending_descriptions:
                    description = pending_descriptions.pop(0)
                else:
                    pending_amounts.append(amount)
                    continue
            elif pending_descriptions:
                pending_descriptions.append(description)
                description = pending_descriptions.pop(0)
            normalized = re.sub(r"[^a-z]", "", description.lower())
            if total_billed is not None and abs(amount - total_billed) <= 1 and len(results) > 0 and any(term in normalized for term in exclusions):
                continue
            if len(description) >= 3 and re.search(r"[A-Za-z\u0900-\u097f]{3}", description):
                results.append({"description": description[:180], "amount": round(amount, 2), "source": {"filename": page["filename"], "page": page["page"]}})
            continue

        if re.search(r"[A-Za-z\u0900-\u097f]{3}", line) and not re.search(r"\b(?:particulars|amount|signatory|page|age|sex|policy|bill|invoice|member|name|diagnosis|procedure)\b", lowered):
            if pending_amounts:
                amount = pending_amounts.pop(0)
                normalized = re.sub(r"[^a-z]", "", line.lower())
                if total_billed is None or abs(amount - total_billed) > 1 or not any(term in normalized for term in exclusions) or not results:
                    results.append({"description": line[:180], "amount": round(amount, 2), "source": {"filename": page["filename"], "page": page["page"]}})
            else:
                pending_descriptions.append(line)
        else:
            pending_descriptions.clear()
            pending_amounts.clear()
    return results


def _clean_name(value: str) -> str:
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value)
    value = re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z])", " ", value)
    value = re.sub(r"\s+(?:collected|received|dob|date|policy)\b.*$", "", value, flags=re.I)
    return " ".join(value.split()).strip(" .,:;-|")


def _clean_diagnosis(value: str) -> str | None:
    value = re.sub(r"\s*\([A-Z]\d{1,3}(?:\.\d+)?\)\s*$", "", value, flags=re.I)
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value)
    value = re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z])", " ", value)
    value = " ".join(value.split()).strip(" .,:;!-|")
    lowered = value.lower()
    if not value or any(pattern.search(value) for pattern in DATE_PATTERNS) or any(term in lowered for term in ("medical management", "phacoemulsification", "open reduction", "internal fixation", "recovery uneventful")):
        return None
    if "fracture" in lowered and "radius" in lowered:
        return "Fracture of radius"
    known = (("dengue", "Dengue fever"), ("pneumonia", "Pneumonia"), ("typhoid", "Typhoid fever"), ("appendicitis", "Acute appendicitis"), ("cataract", "Cataract"))
    for term, canonical in known:
        if term in lowered:
            return canonical
    return value[:100]


def _diagnosis_from_page(text: str) -> str | None:
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        match = re.search(r"diagnosis\s*[:!\-]?\s*(.*)$", line, re.I)
        if not match:
            continue
        options = [match.group(1)]
        if index:
            options.append(lines[index - 1])
        if index + 1 < len(lines):
            options.append(lines[index + 1])
        for candidate in options:
            cleaned = _clean_diagnosis(candidate)
            if cleaned:
                return cleaned
    lowered = text.lower()
    known = (("dengue", "Dengue fever"), ("pneumonia", "Pneumonia"), ("typhoid", "Typhoid fever"), ("appendicitis", "Acute appendicitis"), ("cataract", "Cataract"), ("fracture of radius", "Fracture of radius"))
    for term, canonical in known:
        if term in lowered:
            return canonical
    return None


def extract_claim(files: list[Path]) -> dict[str, Any]:
    pages: list[dict[str, Any]] = []
    for path in files:
        try:
            pages.extend(document_pages(path))
        except Exception as exc:
            pages.append({"page": 1, "page_type": "other", "text": "", "source_kind": "error", "filename": path.name, "error": str(exc)[:200]})

    fields: dict[str, Any] = {}
    field_sources: dict[str, dict[str, Any]] = {}
    ranks: dict[str, int] = {}
    all_text = "\n".join(page["text"] for page in pages)
    type_rank = {"bill": 4, "discharge": 3, "id": 2, "prescription": 1, "other": 0}

    def save_field(key: str, value: Any, page: dict[str, Any]) -> None:
        rank = type_rank.get(page["page_type"], 0)
        if value is not None and value != "" and rank >= ranks.get(key, -1):
            fields[key] = value
            field_sources[key] = {"filename": page["filename"], "page": page["page"]}
            ranks[key] = rank

    totals: list[tuple[float, dict[str, Any]]] = []
    bill_pages: list[dict[str, Any]] = []
    seen_bill_pages: set[str] = set()
    for page in pages:
        if page["page_type"] != "bill":
            continue
        page_key = re.sub(r"[^a-z0-9]", "", page["text"].lower())
        if page_key and page_key in seen_bill_pages:
            continue
        seen_bill_pages.add(page_key)
        bill_pages.append(page)
        raw_lines = [
            re.sub(r"(?<=\d):(?=\d{2}(?:\s|$))", ".", _normalize_ocr_money_punctuation(" ".join(line.split())))
            for line in page["text"].splitlines()
        ]
        for position, line in enumerate(raw_lines):
            if not _is_total_label(line):
                continue
            source = {"filename": page["filename"], "page": page["page"]}
            candidates: list[float] = []
            for neighbor in (line, raw_lines[position - 1] if position else "", raw_lines[position + 1] if position + 1 < len(raw_lines) else ""):
                match = _amount_match(neighbor)
                if not match:
                    continue
                if neighbor == line and not neighbor[:match.start()].strip(" :.-"):
                    continue
                if neighbor != line and neighbor[:match.start()].strip():
                    continue
                value = _amount(match.group(1))
                if value is not None:
                    candidates.append(value)
            if candidates:
                totals.append((max(candidates), source))

    total_billed = max(totals, key=lambda pair: pair[0])[0] if totals else None
    total_source = max(totals, key=lambda pair: pair[0])[1] if totals else None
    lines: list[dict[str, Any]] = []
    for page in bill_pages:
        lines.extend(_extract_lines(page, total_billed))

    for page in pages:
        text = re.sub(r"(?<=:)\s*\n\s*", " ", page["text"])
        policy_match = re.search(
            r"\b(?:policy\s*(?:number|no\.?|#)|member\s*(?:id|number|no\.?))\s*[:#-]?\s*([A-Z0-9][A-Z0-9/-]{3,39})\b",
            text,
            re.I,
        )
        if policy_match:
            save_field("policy_number", policy_match.group(1).strip("-/."), page)

        claim_match = re.search(
            r"\b(?:claim\s*(?:id|number|no\.?|ref(?:erence)?))\s*[:#-]?\s*([A-Z0-9][A-Z0-9/-]{2,39})\b",
            text,
            re.I,
        )
        if claim_match:
            save_field("claim_reference", claim_match.group(1).strip("-/."), page)

        name_match = re.search(r"(?:patient\s*(?:name)?|name\s*of\s*patient|insured\s*name|member\s*(?:name)?)\s*[:\-]\s*([A-Za-z][A-Za-z .'-]{2,80})|\bname\s*[:\-]\s*([A-Za-z][A-Za-z .'-]{2,80})", text, re.I)
        if name_match:
            name = _clean_name(next(value for value in name_match.groups() if value))
            if len(name.split()) >= 2:
                save_field("patient_name", name, page)

        date_patterns = (
            ("admission_date", r"(?:date\s*of\s*admission|admission(?:\s*date)?|admitted)\s*[:\-]?\s*([^\r\n]{0,30})"),
            ("discharge_date", r"(?:date\s*of\s*discharge|discharge(?:\s*date)?|discharged)\s*[:\-]?\s*([^\r\n]{0,30})"),
        )
        for key, expression in date_patterns:
            match = re.search(expression, text, re.I)
            parsed = _parse_date(match.group(1)) if match else None
            save_field(key, parsed, page)

        age_match = re.search(r"\bage\s*[:\-]?\s*(\d{1,3})\b", text, re.I)
        if age_match and int(age_match.group(1)) < 125:
            save_field("patient_age", int(age_match.group(1)), page)

        diagnosis = _diagnosis_from_page(page["text"])
        if diagnosis:
            save_field("diagnosis", diagnosis, page)

        if page["page_type"] == "bill" and re.search(r"\b(?:ICU|intensive\s+care)\b", page["text"], re.I):
            save_field("room_type", "icu", page)
        elif page["page_type"] == "bill" and re.search(r"\broom\b", page["text"], re.I):
            save_field("room_type", "normal", page)

    if total_billed is not None:
        fields["printed_bill_total"] = total_billed
        fields["printed_bill_total_source"] = total_source
        if total_source:
            field_sources["printed_bill_total"] = total_source
        item_sum = round(sum(line["amount"] for line in lines), 2)
        reported_total = item_sum if item_sum > 0 and abs(total_billed - item_sum) > max(10, total_billed * 0.03) else total_billed
        fields["total_billed"] = reported_total
        fields["total_billed_source"] = total_source
        field_sources["total_billed"] = total_source or {}
    elif lines:
        fields["total_billed"] = round(sum(line["amount"] for line in lines), 2)
        fields["total_billed_source"] = lines[-1]["source"]
        field_sources["total_billed"] = lines[-1]["source"]

    dates = []
    for page in pages:
        for pattern in DATE_PATTERNS:
            for match in pattern.finditer(page["text"]):
                parsed = _parse_date(match.group(0))
                if parsed:
                    dates.append((parsed, {"filename": page["filename"], "page": page["page"]}))
    all_dates = sorted({day for day, _ in dates})
    if all_dates:
        fields["document_dates"] = all_dates
    fields.setdefault("patient_name", None)
    fields.setdefault("policy_number", None)
    fields.setdefault("claim_reference", None)
    fields.setdefault("admission_date", None)
    fields.setdefault("discharge_date", None)
    fields.setdefault("diagnosis", None)
    fields.setdefault("total_billed", None)
    fields["accident_related"] = bool(re.search(r"\baccident\b|\bRTA\b|road traffic|\btrauma\b|\bfall from\b", all_text, re.I))
    exclusion_patterns = {
        "cosmetic_treatment": r"\bcosmetic\s+(?:treatment|surgery|procedure)\b",
        "self_inflicted_injury": r"\bself[\s-]?inflicted\b",
        "treatment_outside_india": r"\b(?:treatment|treated|hospitali[sz]ed|admitted)\b.{0,60}\boutside\s+(?:of\s+)?india\b|\boutside\s+(?:of\s+)?india\b.{0,60}\b(?:treatment|hospital|claim)\b",
    }
    fields["policy_exclusion_flags"] = [key for key, pattern in exclusion_patterns.items() if re.search(pattern, all_text, re.I | re.S)]
    day_care_indicated = any(
        page["page_type"] == "discharge" and re.search(r"\bday[\s-]*care\b", page["text"], re.I)
        for page in pages
    )
    return {
        "fields": fields,
        "field_sources": field_sources,
        "line_items": lines,
        "day_care_indicated": day_care_indicated,
        "pages": [{k: v for k, v in page.items() if k not in {"text", "source_kind"}} | {"text_excerpt": page["text"][:300]} for page in pages],
        "raw_page_text": [{"filename": page["filename"], "page": page["page"], "text": page["text"]} for page in pages],
        "ocr_warnings": [page["ocr_warning"] for page in pages if page.get("ocr_warning")] + ["OCR engine unavailable or returned no text for one or more scanned pages. Install Tesseract with English and Hindi language data." for page in pages if page["source_kind"] in {"pdf", "image"} and not page["text"]],
    }


