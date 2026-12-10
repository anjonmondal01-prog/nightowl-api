"""Tests for strict request validation (400, 409, 422 error codes)."""

import copy
import httpx
import pytest

from app.main import app


def _session_start(session_id: str = "S-VAL-1") -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 200,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _customer() -> dict:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": 10000,
        "home_geo": "Dhaka",
    }


@pytest.mark.anyio
async def test_validation_errors() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. MALFORMED_JSON
        r = await client.post("/decide", content=b"{bad json", headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

        r = await client.post("/decide", json=[1, 2, 3])
        assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

        # 2. UNKNOWN_SESSION
        r = await client.post(
            "/decide",
            json={
                "session_id": "S-NOPE",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "SESSION_END",
            },
        )
        assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_SESSION"}

        # Start valid session
        r = await client.post("/decide", json=_session_start("S-VAL-1"))
        assert r.status_code == 200

        # 3. UNKNOWN_TYPE
        r = await client.post(
            "/decide",
            json={
                "session_id": "S-VAL-1",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "WIRE_TRANSFER",
            },
        )
        assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_TYPE"}

        # 4. MISSING_FIELD (amount null, first_seen key missing)
        r = await client.post(
            "/decide",
            json={
                "session_id": "S-VAL-1",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": None,
                "biller_category": "ELECTRICITY",
            },
        )
        assert r.status_code == 400 and r.json() == {"error": "MISSING_FIELD"}

        # 5. INVALID_FIELD (bool as int amount, bad rail, bad timestamp)
        r = await client.post(
            "/decide",
            json={
                "session_id": "S-VAL-1",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": True,
                "biller_category": "ELECTRICITY",
            },
        )
        assert r.status_code == 400 and r.json() == {"error": "INVALID_FIELD"}

        r = await client.post(
            "/decide",
            json={
                "session_id": "S-VAL-1",
                "seq": 2,
                "ts": "not-a-timestamp",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "SESSION_END",
            },
        )
        assert r.status_code == 400 and r.json() == {"error": "INVALID_FIELD"}

        # 6. UNKNOWN_ACCOUNT (including INTERNAL transfer unknown counterparty)
        r = await client.post(
            "/decide",
            json={
                "session_id": "S-VAL-1",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 500,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "A-999",
                    "bank": "Byte City Bank",
                    "name": "Unknown",
                    "first_seen": None,
                },
            },
        )
        assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Valid seq 2 did not get consumed by 400 errors!
        valid_ev = {
            "session_id": "S-VAL-1",
            "seq": 2,
            "ts": "2026-12-10T22:01:00+06:00",
            "received_at": "2026-12-10T22:01:00+06:00",
            "type": "BILL_PAY",
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 1000,
            "biller_category": "ELECTRICITY",
        }
        r = await client.post("/decide", json=valid_ev)
        assert r.status_code == 200
        assert r.json()["balance_after"] == 49000

        # 7. PAYLOAD_MISMATCH on seq 2
        bad_dup = copy.deepcopy(valid_ev)
        bad_dup["amount"] = 2000
        r = await client.post("/decide", json=bad_dup)
        assert r.status_code == 409 and r.json() == {"error": "PAYLOAD_MISMATCH"}


@pytest.mark.anyio
async def test_compilation_failed_422_semantics() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad_start = _session_start("S-422")
        bad_start["config"]["rules"]["rules"] = [
            {
                "id": "R-BAD",
                "priority": 1,
                "enabled": True,
                "text": "This sentence has no valid outcome or stop clause.",
            }
        ]
        r = await client.post("/decide", json=bad_start)
        assert r.status_code == 422 and r.json() == {"error": "COMPILATION_FAILED"}

        # Duplicate of failed SESSION_START returns same 422
        r = await client.post("/decide", json=bad_start)
        assert r.status_code == 422 and r.json() == {"error": "COMPILATION_FAILED"}

        # Night still exists with default ruleset!
        r = await client.post(
            "/decide",
            json={
                "session_id": "S-422",
                "seq": 2,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 500,
                "biller_category": "GAS",
            },
        )
        assert r.status_code == 200
        assert r.json()["decision"] == "APPROVE"
        assert r.json()["balance_after"] == 49500
