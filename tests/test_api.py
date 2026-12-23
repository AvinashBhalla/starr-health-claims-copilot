import asyncio
import io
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
