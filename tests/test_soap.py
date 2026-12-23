import asyncio
import time

import httpx

from app.soap import CoreClient, SoapError


def test_soap_response_parser_reads_namespaced_values():
    client = CoreClient(None, None, None)
    result = client._parse_response(b'''<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:c="http://starrhealth.example/core/v1"><soap:Body><c:GetPolicyResponse><c:Plan>SMART</c:Plan><c:Age>52</c:Age></c:GetPolicyResponse></soap:Body></soap:Envelope>''')
    assert result == {"Plan": "SMART", "Age": "52"}


def test_soap_session_refreshes_before_time_or_call_limit():
    client = CoreClient("https://example.test/core", "user", "pass")
    client.session_token = "token"
    client._session_started = time.monotonic()
    assert client._session_valid()
    client._session_started = time.monotonic() - 241
    assert not client._session_valid()
    client._session_started = time.monotonic()
    client._calls = 20
    assert not client._session_valid()


def test_expired_session_logs_in_again_and_retries():
    async def exercise():
        client = CoreClient("https://example.test/core", "user", "pass")
        login_tokens = []
        request_count = 0

        async def fake_login(force=False):
            token = f"token-{len(login_tokens) + 1}"
            login_tokens.append(token)
            client.session_token = token
            client._session_started = time.monotonic()
            client._calls = 0
            return token

        async def fake_request_once(operation, values):
            nonlocal request_count
            request_count += 1
            if request_count == 1:
                raise SoapError("SESSION_EXPIRED")
            return {"Status": "Accepted", "SessionToken": values["SessionToken"]}

        client.login = fake_login
        client._request_once = fake_request_once
        try:
            result = await client.call("GetClaimStatus", {"ClaimId": "CLMTEST1"})
            assert result["Status"] == "Accepted"
            assert request_count == 2
            assert login_tokens == ["token-1", "token-2"]
        finally:
            await client.close()

    asyncio.run(exercise())


def test_http_500_soap_session_fault_triggers_live_style_session_refresh():
    async def exercise():
        client = CoreClient("https://example.test/core", "user", "pass")
        await client._client.aclose()
        login_count = 0
        get_policy_tokens = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal login_count
            body = request.content
            if b"<c:Login>" in body:
                login_count += 1
                return httpx.Response(200, content=b'''<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:c="http://starrhealth.example/core/v1"><soap:Body><c:LoginResponse><c:SessionToken>fresh-token</c:SessionToken></c:LoginResponse></soap:Body></soap:Envelope>''')
            token = "expired" if b"expired-token" in body else "fresh"
            get_policy_tokens.append(token)
            if token == "expired":
                return httpx.Response(500, content=b'''<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:c="http://starrhealth.example/core/v1"><soap:Body><soap:Fault><faultstring>Session expired, log in again</faultstring><detail><c:ErrorCode>SESSION_EXPIRED</c:ErrorCode></detail></soap:Fault></soap:Body></soap:Envelope>''')
            return httpx.Response(200, content=b'''<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:c="http://starrhealth.example/core/v1"><soap:Body><c:GetPolicyResponse><c:PolicyNumber>STH-TEST</c:PolicyNumber><c:Plan>SMART</c:Plan><c:SumInsured>500000</c:SumInsured></c:GetPolicyResponse></soap:Body></soap:Envelope>''')

        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client.session_token = "expired-token"
        client._session_started = time.monotonic()
        client._calls = 0
        try:
            policy = await client.get_policy("STH-TEST")
            assert policy["plan"] == "SMART"
            assert policy["sum_insured"] == 500000
            assert login_count == 1
            assert get_policy_tokens == ["expired", "fresh"]
        finally:
            await client.close()

    asyncio.run(exercise())


def test_submit_request_id_is_stable_for_the_same_officer_action():
    async def exercise():
        client = CoreClient("https://example.test/core", "user", "pass")
        captured = []

        async def fake_call(operation, values):
            captured.append((operation, values))
            return {"Status": "Accepted"}

        client.call = fake_call
        try:
            await client.submit_decision("CLMTEST1", "partial", 1250, "Reviewed bill")
            await client.submit_decision("CLMTEST1", "partial", 1250, "Reviewed bill")
            first = captured[0][1]["RequestId"]
            second = captured[1][1]["RequestId"]
            assert captured[0][0] == "SubmitClaimDecision"
            assert first == second
        finally:
            await client.close()

    asyncio.run(exercise())

