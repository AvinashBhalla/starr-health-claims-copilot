from dataclasses import replace

from fastapi.testclient import TestClient

from app import main
from app.db import Database
from app.security import User, issue_session, password_hash, read_session, verify_password


def test_password_hash_and_signed_session_reject_tampering_and_expiry():
    encoded = password_hash("not-a-real-password", salt=b"0123456789abcdef")
    assert verify_password("not-a-real-password", encoded)
    assert not verify_password("wrong", encoded)
    token = issue_session("reviewer1", "reviewer", "csrf-value", "unit-test-signing-key", now=100)
    assert read_session(token, "unit-test-signing-key", now=101)["sub"] == "reviewer1"
    assert read_session(token, "different-key", now=101) is None
    assert read_session(token, "unit-test-signing-key", now=100 + 8 * 60 * 60) is None


def _configure_auth(monkeypatch, tmp_path, role, secure):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    monkeypatch.setattr(main, "database", database)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=database.path, auth_enabled=True, session_signing_key="unit-test-key", secure_cookies=secure))
    monkeypatch.setattr(main, "auth_users", {"reviewer1": User("reviewer1", role, password_hash("reviewer-pass"))})


def test_auth_requires_login_and_login_cookies_are_secure_when_enabled(monkeypatch, tmp_path):
    encoded = password_hash("reviewer-pass")
    _configure_auth(monkeypatch, tmp_path, "reviewer", True)
    monkeypatch.setattr(main, "auth_users", {"reviewer1": User("reviewer1", "reviewer", encoded)})

    with TestClient(main.app, base_url="https://testserver") as client:
        response = client.get("/api/claims")
        assert response.status_code == 401
        login = client.post("/auth/login", json={"username": "reviewer1", "password": "reviewer-pass"})
        assert login.status_code == 200
        assert "HttpOnly" in login.headers["set-cookie"]
        assert "Secure" in login.headers["set-cookie"]
        assert client.get("/auth/me").json() == {"authenticated": True, "username": "reviewer1", "role": "reviewer"}


def test_roles_and_csrf_protect_decision_submission(monkeypatch, tmp_path):
    _configure_auth(monkeypatch, tmp_path, "reviewer", False)

    with TestClient(main.app, base_url="https://testserver") as client:
        client.post("/auth/login", json={"username": "reviewer1", "password": "reviewer-pass"})
        denied_role = client.post("/api/claims/CLMTEST/decision", json={"decision": "approve", "payable_amount": 1, "reason": "Reviewed source"})
        assert denied_role.status_code == 403
        denied_csrf = client.post("/api/claims/CLMTEST/network", json={"network_status": "network"})
        assert denied_csrf.status_code == 403
        csrf = client.cookies.get("starr_csrf")
        allowed_role = client.post("/api/claims/CLMTEST/network", json={"network_status": "network"}, headers={"X-CSRF-Token": csrf})
        assert allowed_role.status_code == 409


def test_eval_hook_bypasses_auth_only_when_explicitly_enabled(monkeypatch, tmp_path):
    _configure_auth(monkeypatch, tmp_path, "reviewer", False)
    monkeypatch.setattr(main, "settings", replace(main.settings, eval_hook_enabled=False))
    with TestClient(main.app, base_url="https://testserver") as client:
        assert client.post("/api/eval/claims", json={"claim_id": "CLM1", "policy_number": "P1", "files": ["https://example.test/a.pdf"], "network": True}).status_code == 401
    monkeypatch.setattr(main, "settings", replace(main.settings, eval_hook_enabled=True))
    with TestClient(main.app, base_url="https://testserver") as client:
        assert client.post("/api/eval/claims", json={"claim_id": "CLM1", "policy_number": "P1", "files": ["ftp://example.test/a.pdf"], "network": True}).status_code == 422

