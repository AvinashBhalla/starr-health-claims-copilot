from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import httpx

from app.adjudication import adjudicate
from app.config import Settings
from app.db import Database, utc_now
from app.fraud import bill_content_fingerprints, detect_fraud
from app.ingestion import extract_claim, sha256_file
from app.reasoner import interpret_clause_rationale
from app.soap import CoreClient


def _safe_claim_id(claim_id: str) -> str:
    if not claim_id or len(claim_id) > 64 or not all(c.isalnum() or c in "_-" for c in claim_id):
        raise ValueError("claim_id may contain only letters, digits, underscores and hyphens")
    return claim_id


def _validate_download_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only HTTP and HTTPS file URLs are accepted")
    if parsed.username or parsed.password:
        raise ValueError("Credentials embedded in file URLs are not accepted")
    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in {"localhost", "metadata.google.internal"} or hostname.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Private or local file hosts are not accepted")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValueError("File host could not be resolved") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("Private or local file hosts are not accepted")


async def _download_file(url: str, destination: Path, max_bytes: int) -> Path:
    current = url
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=10), follow_redirects=False) as client:
            for hop in range(4):
                _validate_download_url(current)
                async with client.stream("GET", current) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        if hop == 3:
                            raise ValueError("File URL redirected too many times")
                        location = response.headers.get("location")
                        if not location:
                            raise ValueError("File redirect did not include a location")
                        current = urljoin(current, location)
                        continue
                    response.raise_for_status()
                    size_header = response.headers.get("content-length")
                    if size_header:
                        try:
                            announced_size = int(size_header)
                        except ValueError as exc:
                            raise ValueError("File response contained an invalid content length") from exc
                        if announced_size > max_bytes:
                            raise ValueError("Downloaded file exceeds the configured size limit")
                    byte_count = 0
                    with destination.open("wb") as output:
                        async for chunk in response.aiter_bytes():
                            byte_count += len(chunk)
                            if byte_count > max_bytes:
                                raise ValueError("Downloaded file exceeds the configured size limit")
                            output.write(chunk)
                    if byte_count == 0:
                        raise ValueError("Downloaded file was empty")
                    return destination
        raise ValueError("File download failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


class ClaimProcessor:
    def __init__(self, settings: Settings, database: Database, core: CoreClient):
        self.settings = settings
        self.database = database
        self.core = core

    async def process(self, job_id: str) -> None:
        job = self.database.one("SELECT jobs.*, claims.policy_number FROM jobs JOIN claims USING(claim_id) WHERE jobs.job_id=?", (job_id,))
        if not job:
            return
        claim_id = job["claim_id"]
        self.database.execute("UPDATE jobs SET status='processing',progress=5,stage='downloading documents',updated_at=? WHERE job_id=?", (utc_now(), job_id))
        self.database.execute("UPDATE claims SET status='processing', updated_at=? WHERE claim_id=?", (utc_now(), claim_id))
        started = time.perf_counter()
        metrics: dict[str, float] = {}
        try:
            raw_files = json.loads(job["files_json"])
            claim_dir = self.settings.data_dir / _safe_claim_id(claim_id)
            claim_dir.mkdir(parents=True, exist_ok=True)
            paths: list[Path] = []
            for index, source in enumerate(raw_files, 1):
                if "path" in source:
                    path = Path(source["path"])
                    if not path.is_file():
                        raise FileNotFoundError("Uploaded claim file is missing")
                    safe_name = Path(source.get("filename") or path.name).name[:120]
                    destination = claim_dir / f"{index:03d}-{safe_name}"
                    if path.resolve() != destination.resolve():
                        destination.write_bytes(path.read_bytes())
                        if path.resolve().is_relative_to((self.settings.data_dir / "incoming").resolve()):
                            path.unlink(missing_ok=True)
                    paths.append(destination)
                elif source.get("url"):
                    name = Path(unquote(urlparse(source["url"]).path)).name or f"document-{index:03d}"
                    suffix = Path(name).suffix.lower()
                    if suffix not in {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}:
                        suffix = ".bin"
                    destination = claim_dir / f"{index:03d}-{uuid.uuid4().hex[:8]}{suffix}"
                    last_error: Exception | None = None
                    for attempt in range(3):
                        try:
                            await _download_file(source["url"], destination, self.settings.max_upload_mb * 1024 * 1024)
                            last_error = None
                            break
                        except (httpx.HTTPError, ValueError, OSError) as exc:
                            last_error = exc
                            if attempt < 2:
                                await asyncio.sleep(0.5 * (attempt + 1))
                    if last_error:
                        raise RuntimeError(f"Could not download one claim file: {type(last_error).__name__}") from last_error
                    paths.append(destination)
                else:
                    raise ValueError("Each file must include a URL or uploaded path")

            self.database.execute("UPDATE jobs SET progress=25,stage='OCR and page classification',updated_at=? WHERE job_id=?", (utc_now(), job_id))
            step_start = time.perf_counter()
            extracted = await asyncio.to_thread(extract_claim, paths)
            content_fingerprints = bill_content_fingerprints(extracted)
            metrics["ingestion_seconds"] = round(time.perf_counter() - step_start, 3)
            file_hashes = [(sha256_file(path), path.name) for path in paths]

            self.database.execute("UPDATE jobs SET progress=65,stage='policy lookup and quality checks',updated_at=? WHERE job_id=?", (utc_now(), job_id))
            step_start = time.perf_counter()
            policy_number = (job["policy_number"] or extracted.get("fields", {}).get("policy_number") or "").strip()
            extracted_policy_number = (extracted.get("fields", {}).get("policy_number") or "").strip()
            if policy_number and not job["policy_number"]:
                self.database.execute(
                    "UPDATE claims SET policy_number=?,updated_at=? WHERE claim_id=?",
                    (policy_number, utc_now(), claim_id),
                )
            policy: dict = {"policy_number": policy_number or None, "plan": "UNKNOWN"}
            warnings = list(extracted.get("ocr_warnings", []))
            policy_number_mismatch = bool(
                job["policy_number"] and extracted_policy_number
                and job["policy_number"].casefold() != extracted_policy_number.casefold()
            )
            if policy_number_mismatch:
                warnings.append("The entered policy number does not match the number read from the documents. Officer verification is required.")
                policy = {"policy_number": None, "plan": "UNKNOWN"}
            if not policy_number:
                warnings.append("Policy number was not found in the uploaded documents. Officer verification is required.")
            elif self.core.configured():
                try:
                    policy = await self.core.get_policy(policy_number)
                except Exception as exc:
                    warnings.append(f"Core policy lookup unavailable ({type(exc).__name__}). Officer verification is required.")
            extracted["fields"].setdefault("patient_name", None)
            if policy.get("member_name") and extracted["fields"].get("patient_name"):
                import difflib
                similarity = difflib.SequenceMatcher(None, policy["member_name"].lower(), extracted["fields"]["patient_name"].lower()).ratio()
                if similarity < 0.78:
                    extracted["external_mismatch"] = True
                else:
                    extracted["fields"]["patient_name"] = policy["member_name"]
            if policy.get("date_of_birth") and extracted["fields"].get("patient_age") and extracted["fields"].get("admission_date"):
                try:
                    from datetime import date
                    dob = date.fromisoformat(policy["date_of_birth"])
                    admission = date.fromisoformat(extracted["fields"]["admission_date"])
                    age_at_admission = admission.year - dob.year - ((admission.month, admission.day) < (dob.month, dob.day))
                except (TypeError, ValueError):
                    age_at_admission = int(policy.get("age") or 0)
                if age_at_admission and abs(age_at_admission - int(extracted["fields"]["patient_age"])) > 1:
                    extracted["external_mismatch"] = True
            fraud_flags = detect_fraud(claim_id, extracted, file_hashes, self.database)
            if extracted.get("external_mismatch"):
                fraud_flags.append("name_age_mismatch")
            metrics["policy_and_fraud_seconds"] = round(time.perf_counter() - step_start, 3)

            self.database.execute("UPDATE jobs SET progress=85,stage='policy calculation and clause citations',updated_at=? WHERE job_id=?", (utc_now(), job_id))
            step_start = time.perf_counter()
            result = adjudicate(
                extracted["fields"], extracted["line_items"], policy, fraud_flags,
                network_status=job["network_status"],
                day_care_indicated=bool(extracted.get("day_care_indicated")),
            )
            metrics["rules_seconds"] = round(time.perf_counter() - step_start, 3)
            interpretation = None
            reasoning_started = time.perf_counter()
            try:
                interpretation = await interpret_clause_rationale(
                    base_url=self.settings.clause_llm_base_url,
                    api_key=self.settings.clause_llm_api_key,
                    model=self.settings.clause_llm_model,
                    decision=result,
                    plan=str(policy.get("plan") or "UNKNOWN"),
                    provider=self.settings.clause_llm_provider,
                    sarvam_api_key=self.settings.sarvam_api_key,
                )
            except Exception as exc:
                warnings.append(f"Optional clause reasoning unavailable ({type(exc).__name__}); deterministic policy citations are retained.")
            metrics["clause_reasoning_seconds"] = round(time.perf_counter() - reasoning_started, 3)
            if interpretation:
                result["llm_interpretation"] = interpretation
            metrics["total_seconds"] = round(time.perf_counter() - started, 3)
            metrics["warnings"] = warnings

            now = utc_now()
            self.database.execute(
                "UPDATE claims SET status='ready', updated_at=?, fields_json=?, lines_json=?, fraud_json=?, decision=?, payable_amount=?, billed_amount=?, reason=?, policy_json=?, metrics_json=? WHERE claim_id=?",
                (now, json.dumps({**extracted["fields"], "day_care_indicated": bool(extracted.get("day_care_indicated")), "field_sources": extracted["field_sources"], "pages": extracted["pages"]}, ensure_ascii=False),
                 json.dumps(result["lines"], ensure_ascii=False), json.dumps(fraud_flags), result["decision"], result["payable_amount"],
                 result["billed_amount"], result["reason"], json.dumps({**policy, "rule_version": result["rule_version"], "claim_type": result["claim_type"], "claim_type_reason": result["claim_type_reason"], "network_status": result["network_status"], "citations": result["citations"], "policy_clauses": result["policy_clauses"], "llm_interpretation": result.get("llm_interpretation")}, ensure_ascii=False),
                 json.dumps(metrics, ensure_ascii=False), claim_id),
            )
            self.database.execute("DELETE FROM documents WHERE claim_id=?", (claim_id,))
            for path, (digest, _) in zip(paths, file_hashes):
                page_count = sum(1 for page in extracted["pages"] if page["filename"] == path.name)
                self.database.execute(
                    "INSERT INTO documents(claim_id,filename,path,sha256,page_count,content_fingerprint,created_at) VALUES(?,?,?,?,?,?,?)",
                    (claim_id, path.name, str(path.resolve()), digest, page_count, content_fingerprints.get(path.name), now),
                )
            self.database.audit(claim_id, "automated_decision", "claims-copilot", {
                "decision": result["decision"], "payable_amount": result["payable_amount"], "reason": result["reason"],
                "fraud_flags": fraud_flags, "policy_clauses": result["policy_clauses"], "rule_version": result["rule_version"], "claim_type": result["claim_type"], "network_status": result["network_status"], "llm_interpretation": result.get("llm_interpretation"), "metrics": metrics,
            })
            self.database.execute("UPDATE jobs SET status='ready',progress=100,stage='ready for officer review',updated_at=? WHERE job_id=?", (utc_now(), job_id))
        except Exception as exc:
            message = f"{type(exc).__name__}: {str(exc)[:400]}"
            self.database.execute("UPDATE jobs SET status='failed',stage='processing failed',error=?,updated_at=? WHERE job_id=?", (message, utc_now(), job_id))
            self.database.execute("UPDATE claims SET status='failed', updated_at=? WHERE claim_id=?", (utc_now(), claim_id))
            self.database.audit(claim_id, "processing_failed", "claims-copilot", {"error": message})


