"""Tests for out-of-order delivery, gap timeout, idempotency, and rush hour concurrency."""

import asyncio

import httpx
import pytest

from app.main import app


def _cust() -> dict:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


@pytest.mark.anyio
async def test_ooo_gap_timeout_and_idempotency() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        start = {
            "session_id": "S-OOO",
            "seq": 1,
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "type": "SESSION_START",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        }
        assert (await client.post("/decide", json=start)).status_code == 200

        # Send seq 3 before seq 2; seq 2 arrives 50ms later
        ev3 = {
            "session_id": "S-OOO",
            "seq": 3,
            "ts": "2026-12-10T22:02:00+06:00",
            "received_at": "2026-12-10T22:02:00+06:00",
            "type": "BILL_PAY",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 2000,
            "biller_category": "WATER",
        }
        ev2 = {
            "session_id": "S-OOO",
            "seq": 2,
            "ts": "2026-12-10T22:01:00+06:00",
            "received_at": "2026-12-10T22:01:00+06:00",
            "type": "BILL_PAY",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 1000,
            "biller_category": "GAS",
        }

        async def _send_delayed_2() -> httpx.Response:
            await asyncio.sleep(0.05)
            return await client.post("/decide", json=ev2)

        r3_task = asyncio.create_task(client.post("/decide", json=ev3))
        r2_task = asyncio.create_task(_send_delayed_2())
        r3, r2 = await asyncio.gather(r3_task, r2_task)

        assert r2.status_code == 200 and r2.json()["balance_after"] == 9000
        assert r3.status_code == 200 and r3.json()["balance_after"] == 7000

        # Duplicate of seq 2 returns exact same response
        r2_dup = await client.post("/decide", json=ev2)
        assert r2_dup.status_code == 200 and r2_dup.json() == r2.json()

        # Drop seq 4, send seq 5 -> waits 200ms gap_timeout_ms, then succeeds
        ev5 = dict(ev3, seq=5, ts="2026-12-10T22:04:00+06:00", received_at="2026-12-10T22:04:00+06:00", amount=500)
        r5 = await client.post("/decide", json=ev5)
        assert r5.status_code == 200 and r5.json()["balance_after"] == 6500

        # Late seq 4 -> 409 STALE_SEQ
        ev4 = dict(ev3, seq=4, ts="2026-12-10T22:03:00+06:00", received_at="2026-12-10T22:03:00+06:00", amount=500)
        r4 = await client.post("/decide", json=ev4)
        assert r4.status_code == 409 and r4.json() == {"error": "STALE_SEQ"}


@pytest.mark.anyio
async def test_rush_hour_concurrency() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        start = {
            "session_id": "S-RUSH",
            "seq": 1,
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "type": "SESSION_START",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1000,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        }
        assert (await client.post("/decide", json=start)).status_code == 200

        # 15 concurrent 1000-Taka bill payments -> first 10 APPROVE (balance -> 0), last 5 INSUFFICIENT_FUNDS
        events = [
            {
                "session_id": "S-RUSH",
                "seq": i,
                "ts": f"2026-12-10T22:00:{i:02d}+06:00",
                "received_at": f"2026-12-10T22:00:{i:02d}+06:00",
                "type": "BILL_PAY",
                "customer": _cust(),
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "ELECTRICITY",
            }
            for i in range(2, 17)
        ]

        responses = await asyncio.gather(*(client.post("/decide", json=ev) for ev in reversed(events)))
        # reversed order of responses corresponds to seq 16 down to 2
        by_seq = {ev["seq"]: resp.json() for ev, resp in zip(reversed(events), responses)}

        for s in range(2, 12):
            assert by_seq[s]["decision"] == "APPROVE"
            assert by_seq[s]["balance_after"] == 10000 - (s - 1) * 1000
        for s in range(12, 17):
            assert by_seq[s]["decision"] == "DECLINE"
            assert by_seq[s]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert by_seq[s]["balance_after"] == 0
