from __future__ import annotations

import asyncio
import hashlib
import math
import time
import xml.etree.ElementTree as ET
from typing import Any

import httpx

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
CORE_NS = "http://starrhealth.example/core/v1"
ET.register_namespace("soap", SOAP_NS)
ET.register_namespace("c", CORE_NS)


class SoapError(RuntimeError):
    pass


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _nonnegative_number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


class CoreClient:
    def __init__(self, base_url: str | None, username: str | None, password: str | None):
        self.base_url = base_url
        self.username = username
        self.password = password
        self.session_token: str | None = None
        self._calls = 0
        self._session_started = 0.0
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(35, connect=10), follow_redirects=False)

    def _session_valid(self) -> bool:
        return bool(self.session_token and self._calls < 20 and time.monotonic() - self._session_started < 240)

    async def close(self) -> None:
        await self._client.aclose()

    def configured(self) -> bool:
        return bool(self.base_url and self.username is not None and self.password is not None)

    def _envelope(self, operation: str, values: dict[str, Any]) -> bytes:
        envelope = ET.Element(f"{{{SOAP_NS}}}Envelope")
        ET.SubElement(envelope, f"{{{SOAP_NS}}}Header")
        body = ET.SubElement(envelope, f"{{{SOAP_NS}}}Body")
        method = ET.SubElement(body, f"{{{CORE_NS}}}{operation}")
        for key, value in values.items():
            child = ET.SubElement(method, f"{{{CORE_NS}}}{key}")
            child.text = str(value)
        return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)

    def _parse_response(self, content: bytes) -> dict[str, str]:
        try:
            root = ET.fromstring(content)
        except ET.ParseError as exc:
            raise SoapError("SOAP response was not valid XML") from exc
        fault = next((node for node in root.iter() if _local_name(node.tag) == "Fault"), None)
        if fault is not None:
            detail = " ".join((node.text or "").strip() for node in fault.iter() if node.text and node.text.strip())
            raise SoapError(detail or "SOAP fault")
        result: dict[str, str] = {}
        for node in root.iter():
            name = _local_name(node.tag)
            if name not in {"Envelope", "Header", "Body"} and node.text is not None:
                result[name] = node.text.strip()
        return result

    async def _request_once(self, operation: str, values: dict[str, Any]) -> dict[str, str]:
        if not self.configured():
            raise SoapError("SOAP core adapter is not configured")
        response = await self._client.post(
            self.base_url,
            content=self._envelope(operation, values),
            headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": operation},
        )
        if response.is_error:
            try:
                self._parse_response(response.content)
            except SoapError as exc:
                if "SOAP response was not valid XML" not in str(exc):
                    raise
            response.raise_for_status()
        return self._parse_response(response.content)

    async def login(self, force: bool = False) -> str:
        if not force and self._session_valid():
            return self.session_token
        result = await self._request_once("Login", {"Username": self.username, "Password": self.password})
        token = result.get("SessionToken")
        if not token:
            raise SoapError("SOAP Login response did not contain SessionToken")
        self.session_token = token
        self._calls = 0
        self._session_started = time.monotonic()
        return token

    async def call(self, operation: str, values: dict[str, Any]) -> dict[str, str]:
        if not self.configured():
            raise SoapError("SOAP core adapter is not configured")
        for attempt in range(4):
            try:
                token = await self.login()
                result = await self._request_once(operation, {"SessionToken": token, **values})
                self._calls += 1
                return result
            except SoapError as exc:
                message = str(exc).upper()
                if "SESSION_EXPIRED" in message and attempt < 3:
                    self.session_token = None
                    self._calls = 25
                    continue
                if "SYSTEM_BUSY" in message and attempt < 3:
                    await asyncio.sleep(min(0.4 * (2 ** attempt), 2.0))
                    continue
                raise
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                if attempt == 3:
                    raise SoapError(f"SOAP {operation} failed after retries: {type(exc).__name__}") from exc
                await asyncio.sleep(min(0.4 * (2 ** attempt), 2.0))
        raise SoapError(f"SOAP {operation} failed")

    async def get_policy(self, policy_number: str) -> dict[str, Any]:
        result = await self.call("GetPolicy", {"PolicyNumber": policy_number})
        policy = {key: result.get(key) for key in ("PolicyNumber", "Plan", "MemberName", "Age", "Gender", "DateOfBirth", "SumInsured", "FirstPolicyStartDate")}
        if not policy.get("PolicyNumber"):
            raise SoapError("GetPolicy returned no policy")
        age_text = str(policy.get("Age") or "")
        return {
            "policy_number": policy["PolicyNumber"],
            "plan": policy.get("Plan") or "UNKNOWN",
            "member_name": policy.get("MemberName"),
            "age": int(age_text) if age_text.isdigit() else None,
            "gender": policy.get("Gender"),
            "date_of_birth": policy.get("DateOfBirth"),
            "sum_insured": _nonnegative_number(policy.get("SumInsured")),
            "first_policy_start_date": policy.get("FirstPolicyStartDate"),
        }

    async def submit_decision(self, claim_id: str, decision: str, payable_amount: float, remarks: str) -> dict[str, str]:
        request_id = hashlib.sha256(f"starr:{claim_id}:{decision}:{round(payable_amount, 2)}:{remarks}".encode()).hexdigest()[:40]
        return await self.call("SubmitClaimDecision", {
            "ClaimId": claim_id,
            "Decision": decision.upper(),
            "PayableAmount": round(payable_amount, 2),
            "Remarks": remarks,
            "RequestId": request_id,
        })

    async def get_claim_status(self, claim_id: str) -> dict[str, str]:
        return await self.call("GetClaimStatus", {"ClaimId": claim_id})

