"""Tests for feature engine, built-in facts, holds, capacity, freezes, and analyst verdicts."""

import httpx
import pytest

from app.main import app


def _cust(cid: str = "C-1", avg_out: int = 10000) -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 2,
        "avg_monthly_out": avg_out,
        "home_geo": "Dhaka",
    }


@pytest.mark.anyio
async def test_ledger_holds_capacity_freeze_and_verdicts() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Session with hold_capacity_per_hour = 1, two accounts A-1 (10000), A-2 (1000)
        start = {
            "session_id": "S-LEDGER",
            "seq": 1,
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "type": "SESSION_START",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
                ],
                "rules": {
                    "version": "R-L1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-HOLD",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the amount is 3000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.",
                        },
                        {
                            "id": "R-FREEZE",
                            "priority": 5,
                            "enabled": True,
                            "text": "If the payee is confirmed fraud, then decline it as an account takeover, freeze the account, and don't check any further rules.",
                        },
                    ],
                },
            },
        }
        assert (await client.post("/decide", json=start)).status_code == 200

        # seq 2: INTERNAL transfer 3000 from A-1 to A-2 -> HOLD (uses hour 22 capacity 1/1)
        tr1 = {
            "session_id": "S-LEDGER",
            "seq": 2,
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:00+06:00",
            "type": "TRANSFER",
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 3000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "A-2",
                "bank": "Byte City Bank",
                "name": "Receiver",
                "first_seen": None,
            },
        }
        r2 = (await client.post("/decide", json=tr1)).json()
        assert r2["decision"] == "HOLD"
        assert r2["balance_after"] == 7000
        assert r2["facts"]["counterparty.confirmed_fraud"] is False

        # seq 3: Another 3000 transfer in same hour -> HOLD_CAPACITY_EXCEEDED -> APPROVE!
        tr2 = dict(tr1, seq=3, ts="2026-12-10T22:15:00+06:00", received_at="2026-12-10T22:15:00+06:00")
        r3 = (await client.post("/decide", json=tr2)).json()
        assert r3["decision"] == "APPROVE"
        assert r3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r3["matched_rules"] == ["R-HOLD"]
        assert r3["balance_after"] == 4000

        # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> A-2 gets 3000 (now 4000), A-1 stays 4000
        v1 = {
            "session_id": "S-LEDGER",
            "seq": 4,
            "ts": "2026-12-10T22:20:00+06:00",
            "received_at": "2026-12-10T22:20:00+06:00",
            "type": "ANALYST_VERDICT",
            "ref_seq": 2,
            "verdict": "LEGIT",
        }
        assert (await client.post("/decide", json=v1)).status_code == 200

        # seq 5: A-2 checks balance by spending 3500 in hour 23 (fresh hold capacity) -> HOLD
        tr_a2 = {
            "session_id": "S-LEDGER",
            "seq": 5,
            "ts": "2026-12-10T23:05:00+06:00",
            "received_at": "2026-12-10T23:05:00+06:00",
            "type": "TRANSFER",
            "customer": _cust("C-2"),
            "account_id": "A-2",
            "amount": 3500,
            "rail": "NPSB",
            "device_id": "D-2",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "X-BAD",
                "bank": "Other Bank",
                "name": "Bad Guy",
                "first_seen": None,
            },
        }
        r5 = (await client.post("/decide", json=tr_a2)).json()
        assert r5["decision"] == "HOLD"
        assert r5["balance_after"] == 3500  # 1000 + 3000 (seq 3 APPROVE) + 3000 (seq 4 LEGIT) - 3500

        # seq 6: ANALYST_VERDICT FRAUD on seq 5 -> A-2 released back to 7000, X-BAD confirmed_fraud!
        v2 = {
            "session_id": "S-LEDGER",
            "seq": 6,
            "ts": "2026-12-10T23:06:00+06:00",
            "received_at": "2026-12-10T23:06:00+06:00",
            "type": "ANALYST_VERDICT",
            "ref_seq": 5,
            "verdict": "FRAUD",
        }
        assert (await client.post("/decide", json=v2)).status_code == 200

        # seq 7: A-2 transfers 100 to X-BAD -> R-FREEZE triggers -> DECLINE + FREEZE
        tr_a2_bad = dict(
            tr_a2,
            seq=7,
            ts="2026-12-10T23:07:00+06:00",
            received_at="2026-12-10T23:07:00+06:00",
            amount=100,
        )
        r7 = (await client.post("/decide", json=tr_a2_bad)).json()
        assert r7["decision"] == "DECLINE"
        assert r7["actions"] == [{"type": "FREEZE", "account_id": "A-2"}]
        assert r7["balance_after"] == 7000
        assert r7["facts"]["counterparty.confirmed_fraud"] is True

        # seq 8: A-2 tries BILL_PAY -> step 2 ACCOUNT_FROZEN
        bp = {
            "session_id": "S-LEDGER",
            "seq": 8,
            "ts": "2026-12-10T23:08:00+06:00",
            "received_at": "2026-12-10T23:08:00+06:00",
            "type": "BILL_PAY",
            "customer": _cust("C-2"),
            "account_id": "A-2",
            "amount": 50,
            "biller_category": "GAS",
        }
        r8 = (await client.post("/decide", json=bp)).json()
        assert r8["decision"] == "DECLINE"
        assert r8["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert r8["balance_after"] == 7000

        # seq 9: SALARY_CREDIT into frozen account A-2 still credits!
        sal = {
            "session_id": "S-LEDGER",
            "seq": 9,
            "ts": "2026-12-10T23:09:00+06:00",
            "received_at": "2026-12-10T23:09:00+06:00",
            "type": "SALARY_CREDIT",
            "customer": _cust("C-2"),
            "account_id": "A-2",
            "amount": 5000,
            "source": "ACME Corp",
        }
        r9 = (await client.post("/decide", json=sal)).json()
        assert r9["decision"] == "APPROVE"
        assert r9["balance_after"] == 12000
