from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from app import reasoner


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
                "citations": ["5.1", "invented-clause"],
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
    assert request["response_format"] == {"type": "json_object"}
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

