import asyncio
import io
import json
import sqlite3
from dataclasses import replace

from app import main
from app.db import Database
from fastapi import HTTPException
from starlette.datastructures import UploadFile


def test_eval_hook_queues_a_job_and_returns_a_status_url(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    work_queue = asyncio.Queue()
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, eval_hook_enabled=True))
    main.app.state.work_queue = work_queue

    response = asyncio.run(main.eval_claim(main.EvalClaimRequest(
        claim_id="CLMTEST1",
        policy_number="STH-TEST-1",
        files=["https://files.example.test/bill.pdf"],
        network=True,
    )))
    status = asyncio.run(main.job_status(response["status_url"].rsplit("/", 1)[-1]))

    assert response["status_url"].startswith("/api/jobs/")
    assert status["status"] == "queued"
    assert status["result"] is None
    assert not work_queue.empty()


def test_eval_hook_status_url_honors_public_path_prefix(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    work_queue = asyncio.Queue()
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, eval_hook_enabled=True, public_path_prefix="/starr"))
    main.app.state.work_queue = work_queue

    response = asyncio.run(main.eval_claim(main.EvalClaimRequest(
        claim_id="CLMTEST2",
        policy_number="STH-TEST-2",
        files=["https://files.example.test/bill.pdf"],
        network=True,
    )))

    assert response["status_url"].startswith("/starr/api/jobs/")
    assert work_queue.qsize() == 1


def test_eval_hook_network_false_is_a_valid_non_network_claim(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    work_queue = asyncio.Queue()
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, eval_hook_enabled=True))
    main.app.state.work_queue = work_queue

    response = asyncio.run(main.eval_claim(main.EvalClaimRequest(
        claim_id="CLMNONNET", policy_number="STH-TEST-3", files=["https://files.example.test/bill.pdf"], network=False,
    )))
    job_id = response["status_url"].rsplit("/", 1)[-1]
    job = database.one("SELECT network_status FROM jobs WHERE job_id=?", (job_id,))
    claim = database.one("SELECT network_status FROM claims WHERE claim_id=?", ("CLMNONNET",))

    assert job["network_status"] == "non-network"
    assert claim["network_status"] == "non-network"
    assert work_queue.qsize() == 1


def test_officer_network_update_recalculates_and_audits(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)
    fields = {"admission_date": "2027-01-01", "discharge_date": "2027-01-02", "diagnosis": "Pneumonia", "total_billed": 50_000, "day_care_indicated": False}
    policy = {"plan": "SENIOR", "age": 74, "sum_insured": 500_000, "rule_version": "rules-v2", "claim_type": "inpatient"}
    lines = [{"description": "Medicine", "amount": 50_000, "payable_amount": 40_000, "reason": "Prior estimate", "policy_clauses": []}]
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,fields_json,lines_json,policy_json,network_status) VALUES(?,?,?,?,?,?,?,?,?)",
        ("CLMNETUPDATE", "STH-TEST-4", "ready", "now", "now", json.dumps(fields), json.dumps(lines), json.dumps(policy), "unknown"),
    )

    result = asyncio.run(main.update_network_status("CLMNETUPDATE", main.NetworkStatusUpdate(network_status="non-network")))
    saved = database.one("SELECT payable_amount,decision,network_status FROM claims WHERE claim_id=?", ("CLMNETUPDATE",))
    events = database.all("SELECT event_type FROM audit_events WHERE claim_id=? ORDER BY id", ("CLMNETUPDATE",))

    assert result["payable_amount"] == 35_000
    assert saved["payable_amount"] == 35_000
    assert saved["network_status"] == "non-network"
    assert saved["decision"] == "partial"
    assert [event["event_type"] for event in events] == ["network_status_updated", "automated_decision_recalculated"]


def test_unverified_policy_cannot_be_approved(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,policy_json,metrics_json,billed_amount) VALUES(?,?,?,?,?,?,?,?)",
        ("CLMUNVERIFIED", "", "ready", "now", "now", json.dumps({"plan": "UNKNOWN"}), json.dumps({"warnings": ["Policy number was not found in the uploaded documents. Officer verification is required."]}), 1000),
    )

    try:
        asyncio.run(main.officer_decision("CLMUNVERIFIED", main.OfficerDecision(decision="approve", payable_amount=1000, reason="Approve claim")))
    except HTTPException as exc:
        assert exc.status_code == 409
        assert "Policy identity or coverage is not verified" in exc.detail
    else:
        raise AssertionError("unverified policy must not reach a payment decision")


def test_officer_can_verify_missing_policy_and_recalculate(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)

    class Core:
        def configured(self):
            return True

        async def get_policy(self, policy_number):
            return {"policy_number": policy_number, "plan": "FAMILY", "sum_insured": 500_000, "age": 45}

    monkeypatch.setattr(main, "core", Core())
    fields = {"patient_name": "Synthetic Member", "admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 1000}
    lines = [{"description": "Medicine", "amount": 1000, "payable_amount": 0, "reason": "Policy details could not be verified", "policy_clauses": []}]
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,fields_json,lines_json,fraud_json,policy_json,metrics_json,network_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("CLMVERIFY", "", "ready", "now", "now", json.dumps(fields), json.dumps(lines), "[]", json.dumps({"plan": "UNKNOWN"}), json.dumps({"warnings": ["Policy number was not found in the uploaded documents. Officer verification is required."]}), "network"),
    )

    result = asyncio.run(main.verify_policy("CLMVERIFY", main.PolicyVerification(policy_number="STH-VERIFIED-1", reason="Checked health card")))
    saved = database.one("SELECT policy_number,decision,payable_amount FROM claims WHERE claim_id=?", ("CLMVERIFY",))
    events = database.all("SELECT event_type FROM audit_events WHERE claim_id=? ORDER BY id", ("CLMVERIFY",))

    assert result["plan"] == "FAMILY"
    assert saved["policy_number"] == "STH-VERIFIED-1"
    assert saved["decision"] == "approve"
    assert saved["payable_amount"] == 1000
    assert [event["event_type"] for event in events] == ["policy_identity_verified", "automated_decision_recalculated"]


def test_document_policy_mismatch_requires_explicit_confirmation(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)

    class Core:
        def configured(self):
            return True

        async def get_policy(self, policy_number):
            return {"policy_number": policy_number, "plan": "FAMILY", "sum_insured": 500_000, "age": 45}

    monkeypatch.setattr(main, "core", Core())
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,fields_json,lines_json,fraud_json,policy_json,metrics_json,network_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("CLMMISMATCH", "", "ready", "now", "now", json.dumps({"policy_number": "DOCUMENT-1"}), "[]", "[]", json.dumps({"plan": "UNKNOWN"}), json.dumps({}), "network"),
    )

    try:
        asyncio.run(main.verify_policy("CLMMISMATCH", main.PolicyVerification(policy_number="STH-VERIFIED-1", reason="Checked health card")))
    except HTTPException as exc:
        assert exc.status_code == 409
        assert "differs from the document" in exc.detail
    else:
        raise AssertionError("document conflict must require explicit officer confirmation")


def test_ready_job_result_includes_claim_type_and_required_fields(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)
    fields = {"patient_name": "Synthetic Member", "admission_date": "2027-01-01", "discharge_date": "2027-01-01", "diagnosis": "Endoscopy", "total_billed": 10_000}
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,fields_json,policy_json,fraud_json,decision,payable_amount) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("CLMDAYCARE", "STH-TEST-5", "ready", "now", "now", json.dumps(fields), json.dumps({"claim_type": "daycare"}), "[]", "approve", 10_000),
    )
    database.execute(
        "INSERT INTO jobs(job_id,claim_id,status,progress,stage,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("job-daycare", "CLMDAYCARE", "ready", 100, "ready for officer review", "now", "now"),
    )

    result = asyncio.run(main.job_status("job-daycare"))["result"]

    assert result["claim_type"] == "daycare"
    assert result["decision"] == "approve"
    assert result["payable_amount"] == 10_000
    assert result["fields"] == {key: fields[key] for key in ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")}


def test_failed_multi_file_upload_cleans_partial_files(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path / "files", max_upload_mb=1))
    files = [
        UploadFile(filename="bill.pdf", file=io.BytesIO(b"synthetic pdf")),
        UploadFile(filename="unexpected.exe", file=io.BytesIO(b"blocked")),
    ]

    try:
        asyncio.run(main.upload_claim("CLMUPLOAD", "POLICY-1", files))
    except HTTPException as exc:
        assert exc.status_code == 415
    else:
        raise AssertionError("unsupported document should be rejected")

    claim_upload_root = tmp_path / "files" / "incoming" / "CLMUPLOAD"
    assert list(claim_upload_root.iterdir()) == []
    assert database.one("SELECT claim_id FROM claims WHERE claim_id=?", ("CLMUPLOAD",)) is None


def test_officer_can_upload_files_without_entering_claim_or_policy_number(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    work_queue = asyncio.Queue()
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path / "files", max_upload_mb=1))
    main.app.state.work_queue = work_queue
    files = [UploadFile(filename="member-card.pdf", file=io.BytesIO(b"synthetic pdf"))]

    response = asyncio.run(main.upload_claim(claim_id="", policy_number="", files=files, network_status="unknown"))

    assert response["claim_id"].startswith("STARR-")
    saved = database.one("SELECT policy_number,status FROM claims WHERE claim_id=?", (response["claim_id"],))
    assert saved["policy_number"] == ""
    assert saved["status"] == "queued"
    assert not work_queue.empty()


def test_claim_and_job_creation_roll_back_together_when_audit_write_fails(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    database.execute(
        "CREATE TRIGGER fail_claim_queue_audit BEFORE INSERT ON audit_events "
        "BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END"
    )
    monkeypatch.setattr(main, "database", database)

    try:
        main._create_claim_job("CLMROLLBACK", "POLICY-1", [{"url": "https://files.example.test/bill.pdf"}], "test")
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("synthetic audit error should fail job creation")

    assert database.one("SELECT claim_id FROM claims WHERE claim_id=?", ("CLMROLLBACK",)) is None
    assert database.one("SELECT job_id FROM jobs WHERE claim_id=?", ("CLMROLLBACK",)) is None

