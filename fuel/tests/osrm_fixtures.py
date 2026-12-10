"""Saved real OSRM responses (fetched once on 2026-12-10), so tests never call the live server.

Each file: {"trip": [start, finish], "url": ..., "status": HTTP status, "body": OSRM JSON}.
"""

import gzip
import json
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    """name: "chicago_dallas", "nyc_la", "seattle_miami" or "honolulu_la" (NoRoute)."""
    return json.loads(gzip.decompress((FIXTURES / f"osrm_{name}.json.gz").read_bytes()))


def mock_client(name: str | None = None, *, handler=None) -> httpx.Client:
    """An httpx client that answers every request with a saved fixture (or a custom handler).

    httpx.MockTransport swaps out the network layer: no request leaves the process.
    """
    if handler is None:
        fixture = load(name)
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(fixture["status"], json=fixture["body"])
    return httpx.Client(transport=httpx.MockTransport(handler))
