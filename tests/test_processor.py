import asyncio
import socket
from pathlib import Path

import httpx
import pytest

from app import processor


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
