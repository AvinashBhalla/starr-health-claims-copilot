import asyncio
import json
import socket
from pathlib import Path

import httpx
import pytest

from app import processor
from app.config import Settings
from app.db import Database


def _resolved_address(host: str, port: int, type=None, address: str = "93.184.216.34"):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    return [(family, socket.SOCK_STREAM, 6, "", sockaddr)]


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/bill.pdf",
        "http://service.local/bill.pdf",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://user:password@files.example.test/bill.pdf",
    ],
)
def test_download_url_rejects_non_http_local_and_credential_urls(url, monkeypatch):
    monkeypatch.setattr(
        processor.socket,
        "getaddrinfo",
        lambda host, port, type=None: _resolved_address(host, port, type, "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"),
    )

    with pytest.raises(ValueError):
        processor._validate_download_url(url)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.7", "169.254.169.254", "::1"])
def test_download_url_rejects_private_dns_addresses(address, monkeypatch):
    monkeypatch.setattr(processor.socket, "getaddrinfo", lambda host, port, type=None: _resolved_address(host, port, type, address))

    with pytest.raises(ValueError, match="Private or local"):
        processor._validate_download_url("https://files.example.test/bill.pdf")


def test_download_url_accepts_a_public_host(monkeypatch):
    monkeypatch.setattr(processor.socket, "getaddrinfo", _resolved_address)

    processor._validate_download_url("https://files.example.test/bill.pdf")


def test_download_stream_removes_partial_file_when_size_limit_is_exceeded(tmp_path: Path, monkeypatch):
    real_async_client = httpx.AsyncClient

    class OversizedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"1234"
            yield b"5678"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=OversizedStream())

    def client_factory(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), *args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(processor.socket, "getaddrinfo", _resolved_address)
    destination = tmp_path / "download.pdf"

    with pytest.raises(ValueError, match="size limit"):
        asyncio.run(processor._download_file("https://files.example.test/bill.pdf", destination, 5))

    assert not destination.exists()


def test_redirect_to_private_host_is_rejected_and_leaves_no_file(tmp_path: Path, monkeypatch):
    real_async_client = httpx.AsyncClient
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1/private.pdf"})

    def client_factory(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), *args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(
        processor.socket,
        "getaddrinfo",
        lambda host, port, type=None: _resolved_address(host, port, type, "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"),
    )
    destination = tmp_path / "redirect.pdf"

    with pytest.raises(ValueError, match="Private or local"):
        asyncio.run(processor._download_file("https://files.example.test/bill.pdf", destination, 100))

    assert len(requests) == 1
    assert not destination.exists()


def test_worker_applies_network_and_daycare_inputs_to_adjudication(tmp_path, monkeypatch):
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    data_dir = tmp_path / "claim-data"
    source = tmp_path / "bill.pdf"
    source.write_bytes(b"synthetic source")
    database.execute(
        "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at,network_status) VALUES(?,?,?,?,?,?)",
        ("CLMWORKM7", "", "queued", "now", "now", "non-network"),
    )
    database.execute(
        "INSERT INTO jobs(job_id,claim_id,status,files_json,network_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("job-worker-m7", "CLMWORKM7", "queued", json.dumps([{"path": str(source), "filename": "bill.pdf"}]), "non-network", "now", "now"),
    )
    fields = {"policy_number": "STH-EXTRACTED-6", "admission_date": "2027-01-01", "discharge_date": "2027-01-01", "diagnosis": "Pneumonia", "total_billed": 50_000}
    extracted = {
        "fields": fields,
        "field_sources": {},
        "line_items": [
            {"description": "Room rent", "amount": 12_000},
            {"description": "Nursing charges", "amount": 6_000},
            {"description": "Procedure", "amount": 32_000},
        ],
        "day_care_indicated": True,
        "pages": [{"filename": "001-bill.pdf", "page": 1, "page_type": "bill", "text_excerpt": "synthetic"}],
        "ocr_warnings": [],
    }

    class MockCore:
        looked_up = []

        def configured(self):
            return True

        async def get_policy(self, policy_number):
            self.looked_up.append(policy_number)
            return {"policy_number": policy_number, "plan": "SENIOR", "age": 74, "sum_insured": 500_000}

    settings = Settings(
        database_path=tmp_path / "claims.sqlite3", data_dir=data_dir, eval_hook_enabled=True,
        public_path_prefix="", max_upload_mb=20, ocr_engine="tesseract", soap_base_url="mock",
        soap_username="mock", soap_password="mock", clause_llm_base_url=None,
        clause_llm_api_key=None, clause_llm_model=None,
    )
    monkeypatch.setattr(processor, "extract_claim", lambda paths: extracted)
    monkeypatch.setattr(processor, "detect_fraud", lambda *args: [])

    mock_core = MockCore()
    asyncio.run(processor.ClaimProcessor(settings, database, mock_core).process("job-worker-m7"))
    saved = database.one("SELECT status,decision,payable_amount,network_status,policy_json,policy_number FROM claims WHERE claim_id=?", ("CLMWORKM7",))
    policy_state = json.loads(saved["policy_json"])
    job = database.one("SELECT status FROM jobs WHERE job_id=?", ("job-worker-m7",))

    assert saved["status"] == "ready"
    assert saved["decision"] == "partial"
    assert saved["payable_amount"] == 35_000
    assert saved["network_status"] == "non-network"
    assert saved["policy_number"] == "STH-EXTRACTED-6"
    assert mock_core.looked_up == ["STH-EXTRACTED-6"]
    assert policy_state["claim_type"] == "daycare"
    assert policy_state["rule_version"] == "rules-v2"
    assert job["status"] == "ready"

