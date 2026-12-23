import asyncio
from dataclasses import replace

from app import main
from app.db import Database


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
