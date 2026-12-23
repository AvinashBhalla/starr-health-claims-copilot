import asyncio
import time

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

