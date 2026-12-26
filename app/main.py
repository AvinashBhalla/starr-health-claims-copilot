from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import threading
import time
import shutil
import uuid
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.config import load_settings
from app.db import Database, utc_now
from app.processor import ClaimProcessor, _safe_claim_id
from app.reasoner import answer_claim_question, interpret_clause_rationale
from app.soap import CoreClient, SoapError
from app.security import CSRF_COOKIE, SESSION_COOKIE, issue_session, parse_users, password_hash, read_session, verify_password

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
try:
    auth_users = parse_users(settings.auth_users_json)
except ValueError as exc:
    raise RuntimeError(str(exc)) from exc
if settings.auth_enabled and (not settings.session_signing_key or len(settings.session_signing_key) < 64 or not auth_users):
    raise RuntimeError("AUTH_ENABLED requires a 64-character SESSION_SIGNING_KEY and at least one AUTH_USERS_JSON account")
_DUMMY_PASSWORD_HASH = password_hash("unusable-dummy-account-password")
_LOGIN_FAILURES: dict[str, tuple[float, int]] = {}
_LOGIN_FAILURES_LOCK = threading.Lock()


@app.middleware("http")
async def security_and_auth(request: Request, call_next):
    path = request.url.path
    method = request.method.upper()
    response = None
    eval_route = settings.eval_hook_enabled and (path == "/api/eval/claims" or path.startswith("/api/jobs/"))
    public_route = path in {"/health", "/auth/login"} or eval_route
    if settings.auth_enabled and not public_route:
        session = read_session(request.cookies.get(SESSION_COOKIE), settings.session_signing_key)
        if not session:
            if path == "/" and "text/html" in request.headers.get("accept", ""):
                response = RedirectResponse(f"{settings.public_path_prefix}/auth/login", status_code=303)
            else:
                response = JSONResponse({"detail": "Authentication required"}, status_code=401)
        else:
            role = session["role"]
            allowed_roles = {"reviewer", "approver", "auditor", "admin"}
            if method == "POST" and path == "/api/claims":
                allowed_roles = {"reviewer", "admin"}
            elif method == "POST" and path.endswith("/decision"):
                allowed_roles = {"approver", "admin"}
            elif method == "POST" and path.endswith("/reconcile"):
                allowed_roles = {"approver", "admin"}
            elif method == "POST" and path.endswith("/network"):
                allowed_roles = {"reviewer", "approver", "admin"}
            elif method == "POST" and path.endswith("/policy"):
                allowed_roles = {"reviewer", "approver", "admin"}
            if role not in allowed_roles:
                response = JSONResponse({"detail": "Your role cannot perform this action"}, status_code=403)
            elif method in {"POST", "PUT", "PATCH", "DELETE"}:
                supplied = request.headers.get("x-csrf-token", "")
                if not supplied or not hmac.compare_digest(supplied, str(session["csrf"])) or request.cookies.get(CSRF_COOKIE) != supplied:
                    response = JSONResponse({"detail": "CSRF token missing or invalid"}, status_code=403)
            request.state.user = session
    if response is None:
        response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cache-Control"] = "no-store"
    return response


class EvalClaimRequest(BaseModel):
    claim_id: str = Field(min_length=1, max_length=64)
    policy_number: str = Field(min_length=1, max_length=64)
    files: list[str] = Field(min_length=1, max_length=40)
    network: bool = True


class NetworkStatusUpdate(BaseModel):
    network_status: Literal["network", "non-network", "unknown"]


class PolicyVerification(BaseModel):
    policy_number: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=5, max_length=1000)
    confirm_document_mismatch: bool = False


class ClaimChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1200)


class ClaimChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[ClaimChatMessage] = Field(default_factory=list)


class OfficerDecision(BaseModel):
    decision: Literal["approve", "partial", "reject", "query"]
    payable_amount: float = Field(ge=0)
    reason: str = Field(min_length=5, max_length=1000)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024)


@app.get("/auth/login", response_class=HTMLResponse)
async def login_page() -> HTMLResponse:
    prefix = settings.public_path_prefix
    return HTMLResponse(f"""<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Officer sign in</title><style>body{{font:16px system-ui;background:#f3f6f9;color:#17293a;display:grid;place-items:center;min-height:100vh;margin:0}}.card{{width:min(390px,calc(100% - 40px));background:white;padding:28px;border:1px solid #dce4ec;border-radius:16px;box-shadow:0 10px 35px #18304712}}h1{{margin:0 0 8px;font-size:24px}}p{{color:#5e7182}}label{{display:block;margin:14px 0 6px;font-weight:600}}input,button{{width:100%;box-sizing:border-box;padding:12px;border:1px solid #bccbd7;border-radius:8px;font:inherit}}button{{margin-top:18px;background:#126f67;color:white;border:0;font-weight:700;cursor:pointer}}#error{{color:#9d2e2e;min-height:1.2em}}</style><main class='card'><h1>Officer sign in</h1><p>Use your Starr claims workbench account.</p><form id='login'><label for='username'>Username</label><input id='username' autocomplete='username' required><label for='password'>Password</label><input id='password' type='password' autocomplete='current-password' required><button>Sign in</button><p id='error' role='alert'></p></form></main><script>document.querySelector('#login').addEventListener('submit',async e=>{{e.preventDefault();const error=document.querySelector('#error');error.textContent='';try{{const r=await fetch('{prefix}/auth/login',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{username:document.querySelector('#username').value,password:document.querySelector('#password').value}})}});if(!r.ok)throw new Error('Sign in failed. Check your account and try again.');location.assign('{prefix}/')}}catch(x){{error.textContent=x.message}}}})</script></html>""")


@app.post("/auth/login")
async def login(request: Request, payload: LoginRequest) -> JSONResponse:
    client_key = (request.client.host if request.client else "unknown") + ":" + payload.username.strip().casefold()
    now = time.monotonic()
    with _LOGIN_FAILURES_LOCK:
        start, count = _LOGIN_FAILURES.get(client_key, (now, 0))
        if now - start >= 900:
            start, count = now, 0
        if count >= 10:
            response = JSONResponse({"detail": "Too many sign-in attempts. Try again in 15 minutes."}, status_code=429)
            response.headers["Retry-After"] = str(max(1, int(900 - (now - start))))
            return response
    user = auth_users.get(payload.username.strip().casefold())
    valid = await asyncio.to_thread(verify_password, payload.password, user.password_hash if user else _DUMMY_PASSWORD_HASH)
    if not user or not valid:
        with _LOGIN_FAILURES_LOCK:
            _LOGIN_FAILURES[client_key] = (start, count + 1)
        return JSONResponse({"detail": "Invalid username or password"}, status_code=401)
    with _LOGIN_FAILURES_LOCK:
        _LOGIN_FAILURES.pop(client_key, None)
    csrf = secrets.token_urlsafe(32)
    token = issue_session(user.username, user.role, csrf, settings.session_signing_key or "")
    response = JSONResponse({"username": user.username, "role": user.role})
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=settings.secure_cookies, samesite="strict", max_age=8 * 60 * 60, path="/")
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, secure=settings.secure_cookies, samesite="strict", max_age=8 * 60 * 60, path="/")
    return response


@app.post("/auth/logout")
async def logout() -> JSONResponse:
    response = JSONResponse({"status": "signed out"})
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return response


@app.get("/auth/me")
async def auth_me(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        return {"authenticated": not settings.auth_enabled, "role": "admin" if not settings.auth_enabled else None}
    return {"authenticated": True, "username": user["sub"], "role": user["role"]}


def _create_claim_job(claim_id: str, policy_number: str, files: list[dict], source: str, network_status: str = "unknown") -> str:
    try:
        _safe_claim_id(claim_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    policy_number = (policy_number or "").strip()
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
    claim_id: str = Form(""),
    policy_number: str = Form(""),
    files: list[UploadFile] = File(...),
    network_status: Literal["network", "non-network", "unknown"] = Form("unknown"),
) -> dict:
    if not files or len(files) > 40:
        raise HTTPException(422, "Upload between 1 and 40 claim files")
    claim_id = (claim_id or "").strip() or f"STARR-{uuid.uuid4().hex[:10].upper()}"
    policy_number = (policy_number or "").strip()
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


@app.post("/api/claims/{claim_id}/chat")
async def claim_chat(claim_id: str, request: ClaimChatRequest) -> dict:
    claim = database.one("SELECT * FROM claims WHERE claim_id=?", (claim_id,))
    if not claim:
        raise HTTPException(404, "Claim not found")
    if claim["status"] != "ready":
        raise HTTPException(409, "Wait until document processing is complete before asking about this claim")

    fields = json.loads(claim["fields_json"] or "{}")
    lines = json.loads(claim["lines_json"] or "[]")
    policy = json.loads(claim["policy_json"] or "{}")
    references: dict[str, str] = {"C1": "Claim review summary"}
    source_refs: dict[tuple[str, int], str] = {}

    def document_reference(filename: str, page: int | None) -> str:
        key = (filename, int(page or 1))
        if key not in source_refs:
            ref_id = f"D{len(source_refs) + 1}"
            source_refs[key] = ref_id
            references[ref_id] = f"{filename}, page {key[1]}"
        return source_refs[key]

    field_sources = fields.get("field_sources") or {}
    visible_fields = {}
    for name in ("admission_date", "discharge_date", "diagnosis", "total_billed", "printed_bill_total", "policy_number", "claim_reference"):
        value = fields.get(name)
        if value is None or str(value).strip() == "":
            continue
        # Do not send direct identity or policy identifiers to the chat model.
        if name == "policy_number":
            continue
        source = field_sources.get(name) or {}
        visible_fields[name] = {"value": value, "source_ref": document_reference(source.get("filename", "Claim document"), source.get("page", 1)) if source else "C1"}

    visible_lines = []
    for line in lines[:100]:
        source = line.get("source") or {}
        visible_lines.append({
            "description": line.get("description"), "amount": line.get("amount"),
            "payable_amount": line.get("payable_amount"), "reason": line.get("reason"),
            "policy_clauses": line.get("policy_clauses", []),
            "source_ref": document_reference(source.get("filename", "Claim document"), source.get("page", 1)) if source else "C1",
        })

    policy_clauses = []
    for index, clause in enumerate(policy.get("citations", [])[:40], 1):
        ref_id = f"P{index}"
        number = str(clause.get("number", ""))
        title = str(clause.get("title", ""))
        references[ref_id] = f"Policy clause {number}{': ' + title if title else ''}"
        policy_clauses.append({"reference": ref_id, "number": number, "title": title, "text": str(clause.get("text", ""))[:3000]})

    context = {
        "claim_type": json.loads(claim["policy_json"] or "{}").get("claim_type", "inpatient"),
        "network_status": claim["network_status"], "suggested_decision": claim["decision"],
        "payable_amount_inr": claim["payable_amount"], "billed_amount_inr": claim["billed_amount"],
        "fields": visible_fields, "line_items": visible_lines,
        "fraud_flags": json.loads(claim["fraud_json"] or "[]"),
        "policy_clauses": policy_clauses,
    }
    try:
        result = await answer_claim_question(
            provider=settings.clause_llm_provider,
            sarvam_api_key=settings.sarvam_api_key,
            base_url=settings.clause_llm_base_url,
            api_key=settings.clause_llm_api_key,
            model=settings.clause_llm_model,
            question=request.question.strip(),
            history=[item.dict() for item in request.history[-10:]],
            context=context,
            references=references,
        )
    except RuntimeError as exc:
        raise HTTPException(503, "Claim chat is unavailable because its language service is not configured") from exc
    except Exception as exc:
        raise HTTPException(502, "Claim chat could not reach its language service. Review the claim facts and policy citations directly.") from exc
    return result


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
    interpretation = None
    interpretation_error = None
    try:
        interpretation = await interpret_clause_rationale(
            base_url=settings.clause_llm_base_url,
            api_key=settings.clause_llm_api_key,
            model=settings.clause_llm_model,
            decision=result,
            plan=str(policy_state.get("plan") or "UNKNOWN"),
            provider=settings.clause_llm_provider,
            sarvam_api_key=settings.sarvam_api_key,
        )
    except Exception as exc:
        interpretation_error = type(exc).__name__
    policy_state["llm_interpretation"] = interpretation
    now = utc_now()
    database.execute(
        "UPDATE claims SET network_status=?,lines_json=?,decision=?,payable_amount=?,billed_amount=?,reason=?,policy_json=?,updated_at=? WHERE claim_id=?",
        (request.network_status, json.dumps(result["lines"], ensure_ascii=False), result["decision"], result["payable_amount"], result["billed_amount"], result["reason"], json.dumps(policy_state, ensure_ascii=False), now, claim_id),
    )
    database.audit(claim_id, "network_status_updated", "officer", {"previous": previous, "network_status": request.network_status})
    database.audit(claim_id, "automated_decision_recalculated", "claims-copilot", {
        "decision": result["decision"], "payable_amount": result["payable_amount"], "reason": result["reason"],
        "rule_version": result["rule_version"], "claim_type": result["claim_type"], "policy_clauses": result["policy_clauses"],
        "llm_interpretation": interpretation, "llm_error": interpretation_error,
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
    policy_state = json.loads(claim["policy_json"] or "{}")
    metrics = json.loads(claim["metrics_json"] or "{}")
    known_plan = str(policy_state.get("plan") or "UNKNOWN").upper() in {"SMART", "FAMILY", "SENIOR"}
    identity_warnings = tuple(metrics.get("warnings", []))
    policy_identity_blocked = (
        not str(claim["policy_number"] or "").strip()
        or not known_plan
        or any(warning.startswith((
            "The entered policy number does not match",
            "Core policy lookup unavailable",
            "Policy number was not found",
        )) for warning in identity_warnings)
    )
    if policy_identity_blocked and request.decision != "query":
        raise HTTPException(409, "Policy identity or coverage is not verified. Send this claim back for review before making a payment decision.")
    amount = 0.0 if request.decision == "reject" else round(request.payable_amount, 2)
    if claim["billed_amount"] is not None and amount > float(claim["billed_amount"]) + 0.01:
        raise HTTPException(422, "Payable amount cannot exceed total billed")
    old_decision = {"decision": claim["decision"], "payable_amount": claim["payable_amount"]}
    database.execute("UPDATE claims SET decision=?,payable_amount=?,reason=?,updated_at=? WHERE claim_id=?",
                     (request.decision, amount, request.reason, utc_now(), claim_id))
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


@app.post("/api/claims/{claim_id}/policy")
async def verify_policy(claim_id: str, request: PolicyVerification) -> dict:
    claim = database.one("SELECT * FROM claims WHERE claim_id=?", (claim_id,))
    if not claim or claim["status"] != "ready":
        raise HTTPException(409, "Claim must finish document review before policy verification")
    policy_number = request.policy_number.strip()
    if not policy_number:
        raise HTTPException(422, "Enter a policy number to verify")
    if not core.configured():
        raise HTTPException(503, "Policy lookup is unavailable; keep the claim in query")
    fields = json.loads(claim["fields_json"] or "{}")
    extracted_policy_number = str(fields.get("policy_number") or "").strip()
    document_mismatch = bool(
        extracted_policy_number
        and extracted_policy_number.casefold() != policy_number.casefold()
    )
    if document_mismatch and not request.confirm_document_mismatch:
        raise HTTPException(409, "The entered number differs from the document. Check the policy card and confirm the correct number before continuing.")
    try:
        policy = await core.get_policy(policy_number)
    except SoapError as exc:
        raise HTTPException(502, f"Policy lookup failed ({type(exc).__name__}); claim remains in query") from exc
    plan = str(policy.get("plan") or "UNKNOWN").upper()
    if plan not in {"SMART", "FAMILY", "SENIOR"}:
        raise HTTPException(404, "The core did not find a covered policy; claim remains in query")
    lines = json.loads(claim["lines_json"] or "[]")
    fraud_flags = json.loads(claim["fraud_json"] or "[]")
    from app.adjudication import adjudicate
    result = adjudicate(
        fields, lines, policy, fraud_flags,
        network_status=claim["network_status"],
        day_care_indicated=bool(fields.get("day_care_indicated")),
    )
    policy.update({
        "rule_version": result["rule_version"], "claim_type": result["claim_type"],
        "claim_type_reason": result["claim_type_reason"], "network_status": result["network_status"],
        "citations": result["citations"], "policy_clauses": result["policy_clauses"],
    })
    metrics = json.loads(claim["metrics_json"] or "{}")
    metrics["warnings"] = [
        warning for warning in metrics.get("warnings", [])
        if not warning.startswith((
            "The entered policy number does not match",
            "Core policy lookup unavailable",
            "Policy number was not found",
        ))
    ]
    now = utc_now()
    database.execute(
        "UPDATE claims SET policy_number=?,decision=?,payable_amount=?,billed_amount=?,reason=?,policy_json=?,metrics_json=?,updated_at=? WHERE claim_id=?",
        (policy_number, result["decision"], result["payable_amount"], result["billed_amount"], result["reason"], json.dumps(policy, ensure_ascii=False), json.dumps(metrics, ensure_ascii=False), now, claim_id),
    )
    database.audit(claim_id, "policy_identity_verified", "officer", {
        "policy_number": policy_number, "plan": plan, "document_mismatch_confirmed": document_mismatch,
        "reason": request.reason,
    })
    database.audit(claim_id, "automated_decision_recalculated", "claims-copilot", {
        "decision": result["decision"], "payable_amount": result["payable_amount"], "reason": result["reason"],
        "rule_version": result["rule_version"], "claim_type": result["claim_type"], "policy_clauses": result["policy_clauses"],
    })
    return {"claim_id": claim_id, "policy_number": policy_number, "plan": plan, "decision": result["decision"], "payable_amount": result["payable_amount"]}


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

