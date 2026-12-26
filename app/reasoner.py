from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx


def _sarvam_completion(*, api_key: str, model: str, messages: list[dict[str, str]], allowed_citations: list[str]) -> dict[str, Any]:
    """Make one synchronous Sarvam SDK call; the async caller runs it off-loop."""
    from sarvamai import SarvamAI

    client = SarvamAI(api_subscription_key=api_key, timeout=20)
    response = client.chat.completions_v2(
        model=model,
        messages=messages,
        temperature=0,
        max_tokens=512,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "starr_clause_explanation",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string"},
                        "citations": {
                            "type": "array",
                            "items": {"type": "string", "enum": allowed_citations},
                            "minItems": 1,
                        },
                    },
                    "required": ["summary", "citations"],
                    "additionalProperties": False,
                },
            },
        },
    )
    content = response.choices[0].message.content
    if not isinstance(content, str):
        raise ValueError("Sarvam chat returned no text content")
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise ValueError("Sarvam chat returned a non-object response")
    return parsed


def _validated_interpretation(parsed: dict[str, Any], allowed: dict[str, str]) -> dict[str, Any] | None:
    raw_citations = parsed.get("citations", [])
    if not isinstance(raw_citations, list):
        raw_citations = []
    canonical = {re.sub(r"^(?:clause\s*|§\s*)", "", number.strip(), flags=re.IGNORECASE).rstrip("."): number for number in allowed}
    citations = []
    for item in raw_citations:
        normalized = re.sub(r"^(?:clause\s*|§\s*)", "", str(item).strip(), flags=re.IGNORECASE).rstrip(".")
        if normalized in canonical and canonical[normalized] not in citations:
            citations.append(canonical[normalized])
    summary = parsed.get("summary", "")
    if not isinstance(summary, str):
        summary = ""
    if not summary.strip() or not citations:
        return None
    return {"summary": summary[:1200], "citations": citations}


async def interpret_clause_rationale(
    *, base_url: str | None, api_key: str | None, model: str | None,
    decision: dict[str, Any], plan: str, provider: str = "openai-compatible",
    sarvam_api_key: str | None = None,
) -> dict[str, Any] | None:
    """Explain deterministic outcomes using supplied policy clauses only.

    The model can explain a clause match but cannot change the computed payable amount.
    Returned citations are restricted to the retrieved policy clause IDs.
    """
    provider = (provider or "none").strip().lower()
    if provider == "none":
        return None
    if provider not in {"sarvam", "openai-compatible"}:
        raise ValueError("CLAUSE_LLM_PROVIDER must be none, sarvam, or openai-compatible")
    if provider == "sarvam" and not sarvam_api_key:
        raise RuntimeError("CLAUSE_LLM_PROVIDER=sarvam requires SARVAM_API_KEY")
    if provider == "openai-compatible" and not (base_url and model):
        raise RuntimeError("OpenAI-compatible clause reasoning requires CLAUSE_LLM_BASE_URL and CLAUSE_LLM_MODEL")

    allowed = {item["number"]: item["text"] for item in decision.get("citations", [])}
    if not allowed:
        return None
    prompt = {
        "task": "Explain in plain language how the listed policy clauses support the deterministic line calculations. Do not infer facts, recalculate, recommend a decision, or change amounts.",
        "plan": plan,
        "decision": decision["decision"],
        "payable_amount": decision["payable_amount"],
        # Do not send raw OCR descriptions, patient fields, diagnoses, or document text.
        "line_items": [{"line": index, "reason": line["reason"], "amount": line["amount"], "payable_amount": line["payable_amount"]} for index, line in enumerate(decision.get("lines", []), 1)],
        "policy_clauses": allowed,
        "response_schema": {"summary": "string", "citations": ["clause number"]},
    }
    messages = [
        {"role": "system", "content": "You explain policy clauses for a claims officer. The deterministic calculation is authoritative. Use only the supplied clause IDs and do not infer missing facts. Return a JSON object."},
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]
    if provider == "sarvam":
        parsed = await asyncio.to_thread(
            _sarvam_completion,
            api_key=sarvam_api_key or "",
            model=model or "sarvam-105b",
            messages=messages,
            allowed_citations=list(allowed),
        )
    else:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        endpoint = base_url.rstrip("/") + "/chat/completions"
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5)) as client:
            response = await client.post(endpoint, headers=headers, json={
                "model": model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": messages,
            })
            response.raise_for_status()
            parsed = response.json()["choices"][0]["message"]["content"]
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
        if not isinstance(parsed, dict):
            raise ValueError("Clause reasoning returned a non-object response")
    return _validated_interpretation(parsed, allowed)


def _claim_chat_completion(*, api_key: str, model: str, messages: list[dict[str, str]], allowed_references: list[str]) -> dict[str, Any]:
    """Make a constrained Sarvam call for the visible, claim-grounded officer chat."""
    from sarvamai import SarvamAI

    client = SarvamAI(api_subscription_key=api_key, timeout=25)
    response = client.chat.completions_v2(
        model=model,
        messages=messages,
        temperature=0,
        max_tokens=700,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "starr_claim_chat_answer",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "answer": {"type": "string"},
                        "citations": {"type": "array", "items": {"type": "string", "enum": allowed_references}},
                    },
                    "required": ["answer", "citations"],
                    "additionalProperties": False,
                },
            },
        },
    )
    content = response.choices[0].message.content
    if not isinstance(content, str):
        raise ValueError("Sarvam claim chat returned no text content")
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise ValueError("Sarvam claim chat returned a non-object response")
    return parsed


async def answer_claim_question(
    *, provider: str, sarvam_api_key: str | None, base_url: str | None,
    api_key: str | None, model: str | None, question: str,
    history: list[dict[str, str]], context: dict[str, Any], references: dict[str, str],
) -> dict[str, Any]:
    """Answer an officer question from the supplied structured claim context only."""
    provider = (provider or "none").strip().lower()
    if provider == "none":
        raise RuntimeError("Claim chat is not configured")
    if provider not in {"sarvam", "openai-compatible"}:
        raise ValueError("CLAUSE_LLM_PROVIDER must be none, sarvam, or openai-compatible")
    if provider == "sarvam" and not sarvam_api_key:
        raise RuntimeError("CLAUSE_LLM_PROVIDER=sarvam requires SARVAM_API_KEY")
    if provider == "openai-compatible" and not (base_url and model):
        raise RuntimeError("OpenAI-compatible claim chat requires CLAUSE_LLM_BASE_URL and CLAUSE_LLM_MODEL")
    if not references:
        references = {"C1": "Claim record"}

    payload = {"question": question, "claim_context": context, "available_references": references}
    messages = [{
        "role": "system",
        "content": (
            "You are an assistant for an insurance claims officer. Answer only from the supplied structured claim context and policy wording. "
            "If the answer is not in the context, say what is missing and tell the officer to check the source document. "
            "Never invent facts, reinterpret an absent policy clause, calculate or change a payable amount, or make the final claim decision. "
            "The deterministic result is authoritative. Cite only the supplied reference IDs and return a JSON object with answer and citations."
        ),
    }]
    messages.extend(history[-10:])
    messages.append({"role": "user", "content": json.dumps(payload, ensure_ascii=False)})

    if provider == "sarvam":
        parsed = await asyncio.to_thread(
            _claim_chat_completion,
            api_key=sarvam_api_key or "",
            model=model or "sarvam-105b",
            messages=messages,
            allowed_references=list(references),
        )
    else:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=5)) as client:
            response = await client.post(base_url.rstrip("/") + "/chat/completions", headers=headers, json={
                "model": model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": messages,
            })
            response.raise_for_status()
            parsed = response.json()["choices"][0]["message"]["content"]
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
        if not isinstance(parsed, dict):
            raise ValueError("Claim chat returned a non-object response")

    answer = parsed.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Claim chat returned an empty answer")
    citations = []
    for item in parsed.get("citations", []):
        ref_id = str(item)
        if ref_id in references and references[ref_id] not in citations:
            citations.append(references[ref_id])
    return {"answer": answer.strip()[:2400], "citations": citations}

