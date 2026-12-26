from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

from app import reasoner
from scripts.enable_sarvam_chat import write_private_config


DECISION = {
    "decision": "partial",
    "payable_amount": 8200,
    "citations": [{"number": "5.1", "text": "Non-payable items are excluded."}],
    "lines": [{"description": "private OCR text", "reason": "non-payable item", "amount": 1800, "payable_amount": 0}],
}


def test_clause_reasoner_is_off_by_default():
    result = asyncio.run(reasoner.interpret_clause_rationale(
        base_url=None, api_key=None, model=None, decision=DECISION, plan="SMART", provider="none",
    ))
    assert result is None


def test_sarvam_requires_key_when_enabled():
    with pytest.raises(RuntimeError, match="SARVAM_API_KEY"):
        asyncio.run(reasoner.interpret_clause_rationale(
            base_url=None, api_key=None, model=None, decision=DECISION, plan="SMART", provider="sarvam",
        ))


def test_sarvam_sdk_call_uses_v2_and_returns_only_allowed_citations(monkeypatch):
    calls = {}

    class FakeClient:
        def __init__(self, *, api_subscription_key, timeout):
            calls["key"] = api_subscription_key
            calls["timeout"] = timeout
            self.chat = SimpleNamespace(completions_v2=self.complete)

        def complete(self, **kwargs):
            calls["request"] = kwargs
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                "summary": "Clause 5.1 excludes this line item.",
                "citations": ["Clause 5.1", "invented-clause"],
                "payable_amount": 999999,
            })) )])

    monkeypatch.setitem(sys.modules, "sarvamai", SimpleNamespace(SarvamAI=FakeClient))
    result = asyncio.run(reasoner.interpret_clause_rationale(
        base_url=None, api_key=None, sarvam_api_key="test-only-secret", model=None,
        decision=DECISION, plan="SMART", provider="sarvam",
    ))

    request = calls["request"]
    user_message = json.loads(request["messages"][1]["content"])
    assert request["model"] == "sarvam-105b"
    assert request["response_format"]["type"] == "json_schema"
    assert request["response_format"]["json_schema"]["schema"]["properties"]["citations"]["items"]["enum"] == ["5.1"]
    assert calls["key"] == "test-only-secret"
    assert "private OCR text" not in request["messages"][1]["content"]
    assert "description" not in user_message["line_items"][0]
    assert result == {"summary": "Clause 5.1 excludes this line item.", "citations": ["5.1"]}


def test_invalid_provider_fails_closed():
    with pytest.raises(ValueError, match="CLAUSE_LLM_PROVIDER"):
        asyncio.run(reasoner.interpret_clause_rationale(
            base_url=None, api_key=None, model=None, decision=DECISION, plan="SMART", provider="other",
        ))


def test_uncited_model_summary_is_not_returned():
    assert reasoner._validated_interpretation({"summary": "Unsupported explanation", "citations": ["made-up"]}, {"5.1": "text"}) is None


def test_claim_chat_uses_sarvam_and_filters_unrecognized_references(monkeypatch):
    calls = {}

    class FakeClient:
        def __init__(self, *, api_subscription_key, timeout):
            calls["key"] = api_subscription_key
            self.chat = SimpleNamespace(completions_v2=self.complete)

        def complete(self, **kwargs):
            calls["request"] = kwargs
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                "answer": "The amount is partial because some billed items are excluded by the cited clause.",
                "citations": ["P1", "made-up"],
            })) )])

    monkeypatch.setitem(sys.modules, "sarvamai", SimpleNamespace(SarvamAI=FakeClient))
    result = asyncio.run(reasoner.answer_claim_question(
        provider="sarvam", sarvam_api_key="test-only-secret", base_url=None, api_key=None, model=None,
        question="Why is it partial?", history=[], context={"payable_amount_inr": 8200},
        references={"C1": "Claim review summary", "P1": "Policy clause 5.1"},
    ))

    request = calls["request"]
    payload = json.loads(request["messages"][-1]["content"])
    assert request["model"] == "sarvam-105b"
    assert request["response_format"]["json_schema"]["schema"]["properties"]["citations"]["items"]["enum"] == ["C1", "P1"]
    assert payload["question"] == "Why is it partial?"
    assert calls["key"] == "test-only-secret"
    assert result == {
        "answer": "The amount is partial because some billed items are excluded by the cited clause.",
        "citations": ["Policy clause 5.1"],
    }


def test_claim_chat_requires_configured_provider():
    with pytest.raises(RuntimeError, match="not configured"):
        asyncio.run(reasoner.answer_claim_question(
            provider="none", sarvam_api_key=None, base_url=None, api_key=None, model=None,
            question="Why?", history=[], context={}, references={},
        ))


def test_sarvam_private_config_preserves_other_settings_and_replaces_only_managed_keys(tmp_path: Path):
    env_file = tmp_path / ".env"
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text("data/\n", encoding="utf-8")
    env_file.write_text("SOAP_USERNAME=sandbox\nSARVAM_API_KEY=old-key\n", encoding="utf-8")
    write_private_config(env_file, "new-test-key")
    config = env_file.read_text(encoding="utf-8")
    assert "SOAP_USERNAME=sandbox" in config
    assert "SARVAM_API_KEY=old-key" not in config
    assert "SARVAM_API_KEY=new-test-key" in config
    assert "CLAUSE_LLM_PROVIDER=sarvam" in config
    assert "CLAUSE_LLM_MODEL=sarvam-105b" in config
    assert ".env" in gitignore.read_text(encoding="utf-8").splitlines()
