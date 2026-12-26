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


