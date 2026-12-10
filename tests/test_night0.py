"""End-to-end verification against Night_Watch_Night_0.json."""

import json
from pathlib import Path

import httpx
import pytest

from app.main import app


NIGHT_0_PATH = Path(__file__).parent / "fixtures" / "night_0.json"


@pytest.mark.anyio
async def test_health() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_night_0_exact_deliveries() -> None:
    if not NIGHT_0_PATH.exists():
        pytest.skip("Night_Watch_Night_0.json not found")

    data = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for idx, delivery in enumerate(deliveries):
            resp = await client.post("/decide", json=delivery["event"])
            assert resp.status_code == delivery["status"], f"Delivery {idx} status mismatch"
            actual = resp.json()
            expected = delivery["body"]

            assert actual["decision"] == expected["decision"], f"Delivery {idx} decision"
            assert actual["reason_codes"] == expected["reason_codes"], f"Delivery {idx} reason_codes"
            assert actual["matched_rules"] == expected["matched_rules"], f"Delivery {idx} matched_rules"
            assert actual["actions"] == expected["actions"], f"Delivery {idx} actions"

            if "balance_after" in expected:
                assert actual["balance_after"] == expected["balance_after"], f"Delivery {idx} balance_after"
            if "facts" in expected:
                assert actual["facts"] == expected["facts"], f"Delivery {idx} facts"
            if "explanation" in expected:
                assert isinstance(actual.get("explanation"), str) and len(actual["explanation"]) > 0
