from __future__ import annotations

import asyncio
import json
import re
import shutil
import uuid
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from app.config import load_settings
from app.db import Database, utc_now
from app.processor import ClaimProcessor, _safe_claim_id
from app.soap import CoreClient, SoapError

settings = load_settings()
database = Database(settings.database_path)
core = CoreClient(settings.soap_base_url, settings.soap_username, settings.soap_password)
processor = ClaimProcessor(settings, database, core)


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.initialize()
    work_queue: asyncio.Queue[str] = asyncio.Queue()
    app.state.work_queue = work_queue
    for job in database.all("SELECT job_id FROM jobs WHERE status IN ('queued','processing') ORDER BY created_at"):
        database.execute("UPDATE jobs SET status='queued',progress=0,stage='queued',updated_at=? WHERE job_id=?", (utc_now(), job["job_id"]))
        database.execute("UPDATE claims SET status='queued',updated_at=? WHERE claim_id=(SELECT claim_id FROM jobs WHERE job_id=?)", (utc_now(), job["job_id"]))
        work_queue.put_nowait(job["job_id"])

    async def worker() -> None:
        while True:
            job_id = await work_queue.get()
            try:
                await processor.process(job_id)
            finally:
                work_queue.task_done()

    worker_task = asyncio.create_task(worker(), name="claim-worker")
    try:
        yield
    finally:
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            pass
        await core.close()


app = FastAPI(title="Starr Health Claims Copilot", version="0.1.0", lifespan=lifespan)
WEB_DIR = Path(__file__).parent / "web"


class EvalClaimRequest(BaseModel):
    claim_id: str = Field(min_length=1, max_length=64)
    policy_number: str = Field(min_length=1, max_length=64)
    files: list[str] = Field(min_length=1, max_length=40)
    network: bool = True


class NetworkStatusUpdate(BaseModel):
    network_status: Literal["network", "non-network", "unknown"]


class OfficerDecision(BaseModel):
    decision: Literal["approve", "partial", "reject", "query"]
    payable_amount: float = Field(ge=0)
    reason: str = Field(min_length=5, max_length=1000)


def _create_claim_job(claim_id: str, policy_number: str, files: list[dict], source: str, network_status: str = "unknown") -> str:
    try:
        _safe_claim_id(claim_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not policy_number.strip():
        raise HTTPException(422, "policy_number is required")
    now = utc_now()
    job_id = str(uuid.uuid4())
    with closing(database.connect()) as connection:
        with connection:
            connection.execute(
                "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,source,network_status) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(claim_id) DO UPDATE SET policy_number=excluded.policy_number,status='queued',updated_at=excluded.updated_at,source=excluded.source,network_status=excluded.network_status",
                (claim_id, policy_number, "queued", now, now, source, network_status),
            )
            connection.execute("INSERT INTO jobs(job_id,claim_id,status,files_json,network_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                               (job_id, claim_id, "queued", json.dumps(files), network_status, now, now))
            connection.execute(
                "INSERT INTO audit_events(claim_id,event_type,actor,details_json,created_at) VALUES(?,?,?,?,?)",
                (claim_id, "claim_queued", source, json.dumps({"job_id": job_id, "file_count": len(files), "network_status": network_status}), now),
            )
    return job_id


@app.get("/", response_class=HTMLResponse)
async def workbench() -> HTMLResponse:
    return HTMLResponse((WEB_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "starr-claims-copilot", "soap_configured": core.configured(), "eval_hook_enabled": settings.eval_hook_enabled}


@app.post("/api/eval/claims", status_code=202)
async def eval_claim(request: EvalClaimRequest) -> dict:
    if not settings.eval_hook_enabled:
        raise HTTPException(404, "Evaluation hook is disabled")
    for file_url in request.files:
        if not re.match(r"^https?://", file_url, re.I):
            raise HTTPException(422, "Evaluation files must be HTTP or HTTPS URLs")
    network_status = "network" if request.network else "non-network"
    job_id = _create_claim_job(request.claim_id, request.policy_number, [{"url": url} for url in request.files], "eval-hook", network_status)
    app.state.work_queue.put_nowait(job_id)
    return {"status_url": f"{settings.public_path_prefix}/api/jobs/{job_id}"}


@app.post("/api/claims", status_code=202)
async def upload_claim(
    claim_id: str = Form(...),
    policy_number: str = Form(...),
    files: list[UploadFile] = File(...),
    network_status: Literal["network", "non-network", "unknown"] = Form("unknown"),
) -> dict:
    if not files or len(files) > 40:
        raise HTTPException(422, "Upload between 1 and 40 claim files")
    try:
        _safe_claim_id(claim_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    upload_dir = settings.data_dir / "incoming" / claim_id / str(uuid.uuid4())
    upload_dir.mkdir(parents=True, exist_ok=True)
    sources = []
    maximum = settings.max_upload_mb * 1024 * 1024
    try:
        for index, upload in enumerate(files, 1):
            filename = (upload.filename or "document").replace("\\", "/").rsplit("/", 1)[-1]
            suffix = Path(filename).suffix.lower()
            if suffix not in {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}:
                raise HTTPException(415, f"Unsupported document type for file {index}")
            destination = upload_dir / f"{index:03d}-{filename}"
            size = 0
            with destination.open("wb") as output:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > maximum:
                        raise HTTPException(413, f"File {index} exceeds {settings.max_upload_mb} MB")
                    output.write(chunk)
            sources.append({"path": str(destination.resolve()), "filename": filename})
        job_id = _create_claim_job(claim_id, policy_number, sources, "officer-upload", network_status)
    except BaseException:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    app.state.work_queue.put_nowait(job_id)
    return {"claim_id": claim_id, "status_url": f"/api/jobs/{job_id}"}


def _job_response(job_id: str) -> dict:
    job = database.one("SELECT * FROM jobs WHERE job_id=?", (job_id,))
    if not job:
        raise HTTPException(404, "Job not found")
    result = None
    if job["status"] == "ready":
        claim = database.one("SELECT * FROM claims WHERE claim_id=?", (job["claim_id"],))
        fields = json.loads(claim["fields_json"] or "{}")
        result = {
            "decision": claim["decision"],
            "payable_amount": claim["payable_amount"],
            "claim_type": json.loads(claim["policy_json"] or "{}").get("claim_type", "inpatient"),
            "fields": {key: fields.get(key) for key in ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")},
            "fraud_flags": json.loads(claim["fraud_json"] or "[]"),
            "reason": claim["reason"],
            "line_items": json.loads(claim["lines_json"] or "[]"),
        }
    return {"status": job["status"], "progress": job["progress"], "stage": job["stage"], "result": result, "error": job["error"]}


@app.get("/api/jobs/{job_id}")
async def job_status(job_id: str) -> dict:
    return _job_response(job_id)


@app.get("/api/claims")
async def list_claims() -> dict:
    rows = database.all("SELECT * FROM claims ORDER BY CASE status WHEN 'queued' THEN 0 WHEN 'processing' THEN 1 WHEN 'ready' THEN 2 ELSE 3 END, updated_at DESC")
    items = []
    for row in rows:
        items.append({
            "claim_id": row["claim_id"], "policy_number": row["policy_number"], "status": row["status"],
            "decision": row["decision"], "payable_amount": row["payable_amount"], "billed_amount": row["billed_amount"],
            "claim_type": json.loads(row["policy_json"] or "{}").get("claim_type", "inpatient"),
            "created_at": row["created_at"], "updated_at": row["updated_at"], "fraud_flags": json.loads(row["fraud_json"] or "[]"),
        })
    return {"items": items}


@app.get("/api/claims/{claim_id}")
async def claim_detail(claim_id: str) -> dict:
    claim = database.one("SELECT * FROM claims WHERE claim_id=?", (claim_id,))
    if not claim:
        raise HTTPException(404, "Claim not found")
    documents = database.all("SELECT id,filename,page_count,sha256,created_at FROM documents WHERE claim_id=? ORDER BY id", (claim_id,))
    events = database.all("SELECT event_type,actor,details_json,created_at FROM audit_events WHERE claim_id=? ORDER BY id", (claim_id,))
    job = database.one("SELECT job_id,status,progress,stage,error FROM jobs WHERE claim_id=? ORDER BY created_at DESC LIMIT 1", (claim_id,))
    return {
        "claim_id": claim["claim_id"], "policy_number": claim["policy_number"], "status": claim["status"],
        "decision": claim["decision"], "payable_amount": claim["payable_amount"], "billed_amount": claim["billed_amount"],
        "claim_type": json.loads(claim["policy_json"] or "{}").get("claim_type", "inpatient"), "network_status": claim["network_status"],
        "reason": claim["reason"], "fields": json.loads(claim["fields_json"] or "{}"),
        "lines": json.loads(claim["lines_json"] or "[]"), "fraud_flags": json.loads(claim["fraud_json"] or "[]"),
        "policy": json.loads(claim["policy_json"] or "{}"), "metrics": json.loads(claim["metrics_json"] or "{}"),
        "soap_status": claim["soap_status"], "documents": [dict(row) for row in documents],
        "job": dict(job) if job else None,
        "audit": [{**dict(row), "details": json.loads(row["details_json"])} for row in events],
    }


@app.post("/api/claims/{claim_id}/network")
async def update_network_status(claim_id: str, request: NetworkStatusUpdate) -> dict:
    claim = database.one("SELECT * FROM claims WHERE claim_id=?", (claim_id,))
    if not claim or claim["status"] != "ready":
        raise HTTPException(409, "Claim must finish processing before hospital network status can be set")
    previous = claim["network_status"]
    fields = json.loads(claim["fields_json"] or "{}")
    lines = json.loads(claim["lines_json"] or "[]")
    fraud_flags = json.loads(claim["fraud_json"] or "[]")
    policy_state = json.loads(claim["policy_json"] or "{}")
    from app.adjudication import adjudicate
    result = adjudicate(
        fields,
        lines,
        policy_state,
        fraud_flags,
        network_status=request.network_status,
        day_care_indicated=bool(fields.get("day_care_indicated")),
        rule_version_override=policy_state.get("rule_version"),
    )
    policy_state.update({
        "rule_version": result["rule_version"], "claim_type": result["claim_type"],
        "claim_type_reason": result["claim_type_reason"], "network_status": result["network_status"],
        "citations": result["citations"], "policy_clauses": result["policy_clauses"],
    })
    now = utc_now()
    database.execute(
        "UPDATE claims SET network_status=?,lines_json=?,decision=?,payable_amount=?,billed_amount=?,reason=?,policy_json=?,updated_at=? WHERE claim_id=?",
        (request.network_status, json.dumps(result["lines"], ensure_ascii=False), result["decision"], result["payable_amount"], result["billed_amount"], result["reason"], json.dumps(policy_state, ensure_ascii=False), now, claim_id),
    )
    database.audit(claim_id, "network_status_updated", "officer", {"previous": previous, "network_status": request.network_status})
    database.audit(claim_id, "automated_decision_recalculated", "claims-copilot", {
        "decision": result["decision"], "payable_amount": result["payable_amount"], "reason": result["reason"],
        "rule_version": result["rule_version"], "claim_type": result["claim_type"], "policy_clauses": result["policy_clauses"],
    })
    return {"claim_id": claim_id, "network_status": request.network_status, "claim_type": result["claim_type"], "decision": result["decision"], "payable_amount": result["payable_amount"], "reason": result["reason"]}


@app.get("/api/documents/{document_id}")
async def document_file(document_id: int) -> FileResponse:
    document = database.one("SELECT filename,path FROM documents WHERE id=?", (document_id,))
    if not document or not Path(document["path"]).is_file():
        raise HTTPException(404, "Document not found")
    return FileResponse(document["path"], filename=document["filename"])


@app.post("/api/claims/{claim_id}/decision")
async def officer_decision(claim_id: str, request: OfficerDecision) -> dict:
    claim = database.one("SELECT * FROM claims WHERE claim_id=?", (claim_id,))
    if not claim or claim["status"] != "ready":
        raise HTTPException(409, "Claim must finish ingestion before an officer can decide")
    amount = 0.0 if request.decision == "reject" else round(request.payable_amount, 2)
    if claim["billed_amount"] is not None and amount > float(claim["billed_amount"]) + 0.01:
        raise HTTPException(422, "Payable amount cannot exceed total billed")
    old_decision = {"decision": claim["decision"], "payable_amount": claim["payable_amount"]}
    database.execute("UPDATE claims SET decision=?,payable_amount=?,reason=?,updated_at=? WHERE claim_id=?",
                     (request.decision, amount, request.reason, utc_now(), claim_id))
    policy_state = json.loads(claim["policy_json"] or "{}")
    database.audit(claim_id, "officer_decision", "officer", {"previous": old_decision, "decision": request.decision, "payable_amount": amount, "reason": request.reason, "rule_version": policy_state.get("rule_version")})
    soap = {"status": "not-configured"}
    if core.configured():
        try:
            submit = await core.submit_decision(claim_id, request.decision, amount, request.reason)
            status = await core.get_claim_status(claim_id)
            soap = {"reference_number": submit.get("ReferenceNumber"), "submit_status": submit.get("Status"), "reconciled_status": status.get("Status"), "reconciled_amount": status.get("PayableAmount")}
            database.execute("UPDATE claims SET soap_status=? WHERE claim_id=?", (status.get("Status", submit.get("Status", "submitted")), claim_id))
            database.audit(claim_id, "core_reconciled", "soap-adapter", soap)
        except SoapError as exc:
            database.execute("UPDATE claims SET soap_status='error' WHERE claim_id=?", (claim_id,))
            database.audit(claim_id, "core_submission_failed", "soap-adapter", {"error": str(exc)[:400]})
            soap = {"status": "error", "message": str(exc)}
    return {"claim_id": claim_id, "decision": request.decision, "payable_amount": amount, "soap": soap}


@app.post("/api/claims/{claim_id}/reconcile")
async def reconcile_claim(claim_id: str) -> dict:
    if not core.configured():
        raise HTTPException(503, "SOAP core adapter is not configured")
    try:
        status = await core.get_claim_status(claim_id)
    except SoapError as exc:
        raise HTTPException(502, str(exc)) from exc
    database.execute("UPDATE claims SET soap_status=?,updated_at=? WHERE claim_id=?", (status.get("Status"), utc_now(), claim_id))
    database.audit(claim_id, "core_reconciled", "soap-adapter", status)
    return {"claim_id": claim_id, "core": status}


@app.get("/api/metrics")
async def metrics() -> dict:
    rows = database.all("SELECT status,created_at,updated_at,metrics_json FROM claims")
    ready = [row for row in rows if row["status"] == "ready"]
    durations = []
    for row in ready:
        try:
            start = datetime.fromisoformat(row["created_at"])
            end = datetime.fromisoformat(row["updated_at"])
            durations.append(max(0, (end - start).total_seconds()))
        except (TypeError, ValueError):
            continue
    return {
        "total": len(rows), "queued": sum(row["status"] == "queued" for row in rows),
        "processing": sum(row["status"] == "processing" for row in rows), "ready": len(ready),
        "failed": sum(row["status"] == "failed" for row in rows),
        "average_turnaround_seconds": round(sum(durations) / len(durations), 1) if durations else None,
    }

