"""Real OSRM responses saved on 2026-12-10: tests never call the live server."""

import gzip
import json
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads(gzip.decompress((FIXTURES / f"osrm_{name}.json.gz").read_bytes()))


def mock_client(name: str | None = None, *, handler=None) -> httpx.Client:
    if handler is None:
        fixture = load(name)
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(fixture["status"], json=fixture["body"])
    return httpx.Client(transport=httpx.MockTransport(handler))
