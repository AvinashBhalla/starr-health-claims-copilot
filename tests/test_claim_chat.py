from __future__ import annotations

import asyncio
import json
from dataclasses import replace

from app import main
from app.db import Database


def test_claim_chat_sends_only_structured_review_context(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    fields = {
        "patient_name": "Synthetic Patient",
        "policy_number": "STH-PRIVATE-123",
        "admission_date": "2027-01-10",
        "diagnosis": "Pneumonia",
        "total_billed": 12000,
        "field_sources": {"admission_date": {"filename": "discharge.pdf", "page": 2}},
    }
    policy = {"claim_type": "daycare", "citations": [{"number": "4.2", "title": "Co-pay", "text": "Twenty percent co-pay applies."}]}
    lines = [{"description": "Procedure charge", "amount": 12000, "payable_amount": 9600, "reason": "Twenty percent co-pay", "policy_clauses": ["4.2"], "source": {"filename": "bill.pdf", "page": 1}}]
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,fields_json,lines_json,fraud_json,policy_json,network_status,decision,payable_amount,billed_amount) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("CLMCHAT1", "STH-PRIVATE-123", "ready", "now", "now", json.dumps(fields), json.dumps(lines), "[]", json.dumps(policy), "non-network", "partial", 9600, 12000),
    )
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, clause_llm_provider="sarvam", sarvam_api_key="test-only-key"))
    calls = {}

    async def fake_answer(**kwargs):
        calls.update(kwargs)
        return {"answer": "The non-network co-pay reduced the amount.", "citations": ["Policy clause 4.2: Co-pay", "bill.pdf, page 1"]}

    monkeypatch.setattr(main, "answer_claim_question", fake_answer)
    result = asyncio.run(main.claim_chat("CLMCHAT1", main.ClaimChatRequest(question="Why is the payable lower?")))

    context = calls["context"]
    assert result["answer"].startswith("The non-network co-pay")
    assert context["fields"]["admission_date"]["value"] == "2027-01-10"
    assert "patient_name" not in context["fields"]
    assert "policy_number" not in context["fields"]
    assert "STH-PRIVATE-123" not in json.dumps(context)
    assert context["policy_clauses"][0]["text"] == "Twenty percent co-pay applies."
    assert "P1" in calls["references"]


def test_claim_chat_rejects_unready_claim(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)",
        ("CLMCHATQ", "STH-1", "processing", "now", "now"),
    )
    monkeypatch.setattr(main, "database", database)
    try:
        asyncio.run(main.claim_chat("CLMCHATQ", main.ClaimChatRequest(question="What is happening?")))
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 409
        assert "processing is complete" in exc.detail
    else:
        raise AssertionError("chat must wait until claim processing is ready")
