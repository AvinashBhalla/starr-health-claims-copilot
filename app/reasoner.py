from __future__ import annotations

import json
from typing import Any

import httpx


async def interpret_clause_rationale(
    *, base_url: str | None, api_key: str | None, model: str | None,
    decision: dict[str, Any], plan: str,
) -> dict[str, Any] | None:
    """Optional clause interpretation. It receives only policy text and rule results.

    The model can explain a clause match but cannot change the computed payable amount.
    Returned citations are restricted to the retrieved policy clause IDs.
    """
    if not (base_url and model):
        return None
    allowed = {item["number"]: item["text"] for item in decision.get("citations", [])}
    prompt = {
        "task": "Explain how the listed policy clauses support the deterministic claim calculation. Do not recalculate or change amounts.",
        "plan": plan,
        "decision": decision["decision"],
        "payable_amount": decision["payable_amount"],
        "line_items": [{"description": line["description"], "reason": line["reason"], "amount": line["amount"], "payable_amount": line["payable_amount"]} for line in decision.get("lines", [])],
        "policy_clauses": allowed,
        "response_schema": {"summary": "string", "citations": ["clause number"]},
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    endpoint = base_url.rstrip("/") + "/chat/completions"
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5)) as client:
        response = await client.post(endpoint, headers=headers, json={
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "You are a policy clause explainer. The deterministic calculation is authoritative. Use only supplied clause IDs. Output a JSON object."},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
            ],
        })
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        parsed = json.loads(content)
    citations = [str(item) for item in parsed.get("citations", []) if str(item) in allowed]
    return {"summary": str(parsed.get("summary", ""))[:1200], "citations": citations}

