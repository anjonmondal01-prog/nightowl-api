"""Built-in facts and windowed history feature engine (Rule Language §1.5, §1.6, §2)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Optional

from app.models import MONEY_OUT_TYPES, HistoryEntry

_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


def _get_key(event: dict[str, Any], key_type: str) -> Any:
    if key_type == "account_id":
        return event.get("account_id")
    if key_type == "customer_id":
        cust = event.get("customer")
        return cust.get("id") if isinstance(cust, dict) else None
    if key_type == "card_id":
        return event.get("card_id")
    if key_type == "device_id":
        return event.get("device_id")
    if key_type == "cp_account_id":
        cp = event.get("counterparty")
        return cp.get("account_id") if isinstance(cp, dict) else None
    return None


def _in_window(past_ts: datetime, cur_ts: datetime, minutes: int) -> bool:
    return (cur_ts - timedelta(minutes=minutes)) <= past_ts <= cur_ts


def _mins_between(past_ts: datetime, cur_ts: datetime) -> int:
    return int((cur_ts - past_ts).total_seconds()) // 60


def _distinct_count(values: list[Any]) -> int:
    return len({(type(v), v) for v in values if v is not None})


def compute_fact(
    name: str,
    event: dict[str, Any],
    ts: datetime,
    history: list[HistoryEntry],
    available_balance: int,
    confirmed_fraud_payees: set[str],
) -> Any:
    """Compute a single built-in fact or f.* feature for the current event."""
    ev_type = event.get("type")

    # --- Built-in facts ---
    if name == "account.balance":
        return available_balance if ev_type in MONEY_OUT_TYPES else None

    if name == "txn.hour":
        return ts.hour if ev_type in MONEY_OUT_TYPES else None

    if name == "txn.geo_is_home":
        if ev_type not in MONEY_OUT_TYPES or "geo" not in event or event["geo"] is None:
            return None
        return event["geo"] == event["customer"]["home_geo"]

    if name == "txn.amount_pct_of_monthly_avg":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        avg = max(1, int(event["customer"]["avg_monthly_out"]))
        return (int(event["amount"]) * 100) // avg

    if name == "counterparty.is_new":
        if ev_type != "TRANSFER":
            return None
        return event["counterparty"]["first_seen"] is None

    if name == "counterparty.first_seen_days":
        if ev_type != "TRANSFER":
            return None
        fs = event["counterparty"]["first_seen"]
        if fs is None:
            return None
        return (ts.date() - date.fromisoformat(fs)).days

    if name == "counterparty.confirmed_fraud":
        if ev_type != "TRANSFER":
            return None
        return event["counterparty"]["account_id"] in confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if ev_type != "TRANSFER":
            return None
        cust_id = event["customer"]["id"]
        cp_acc = event["counterparty"]["account_id"]
        for entry in reversed(history):
            pe = entry.event
            if (
                pe.get("type") == "BENEFICIARY_ADD"
                and _get_key(pe, "customer_id") == cust_id
                and pe.get("beneficiary", {}).get("account_id") == cp_acc
            ):
                return _mins_between(entry.ts, ts)
        return None

    # --- Features (f.<name>) ---
    if not name.startswith("f."):
        return None

    # 1. Minutes since
    if name == "f.mins_since_sim_swap":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "SIM_SWAP" and _get_key(e.event, "customer_id") == k:
                return _mins_between(e.ts, ts)
        return None

    if name == "f.mins_since_device_change":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "DEVICE_CHANGE" and _get_key(e.event, "customer_id") == k:
                return _mins_between(e.ts, ts)
        return None

    if name == "f.mins_since_reset":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "PASSWORD_RESET" and _get_key(e.event, "customer_id") == k:
                return _mins_between(e.ts, ts)
        return None

    if name == "f.mins_since_fail":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "LOGIN" and e.event.get("success") is False and _get_key(e.event, "customer_id") == k:
                return _mins_between(e.ts, ts)
        return None

    if name == "f.mins_since_login":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "LOGIN" and e.event.get("success") is True and _get_key(e.event, "customer_id") == k:
                return _mins_between(e.ts, ts)
        return None

    if name == "f.mins_since_out":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") in _OUT_TYPES and _get_key(e.event, "account_id") == k:
                return _mins_between(e.ts, ts)
        return None

    # 2. Latest values
    if name == "f.last_memo":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "TRANSFER" and _get_key(e.event, "account_id") == k:
                return e.event.get("memo")
        return None

    if name == "f.last_out_memo":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") in ("TRANSFER", "MFS_CASHOUT") and _get_key(e.event, "account_id") == k:
                return e.event.get("memo")
        return None

    if name == "f.last_reset_method":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "PASSWORD_RESET" and _get_key(e.event, "customer_id") == k:
                return e.event.get("method")
        return None

    if name == "f.new_device":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        for e in reversed(history):
            if e.event.get("type") == "DEVICE_CHANGE" and _get_key(e.event, "customer_id") == k:
                return e.event.get("new_device_id")
        return None

    # 3. Windowed features
    if name == "f.agents_90m":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        vals = [
            e.event.get("agent_id")
            for e in history
            if e.event.get("type") == "MFS_CASHOUT" and _get_key(e.event, "account_id") == k and _in_window(e.ts, ts, 90)
        ]
        if ev_type == "MFS_CASHOUT":
            vals.append(event.get("agent_id"))
        return _distinct_count(vals)

    if name == "f.bills_20m":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "BILL_PAY" and _get_key(e.event, "account_id") == k and _in_window(e.ts, ts, 20)
        )

    if name in ("f.card_cnt_5m", "f.card_count_10m", "f.card_txn_15m", "f.card_30m"):
        win = {"f.card_cnt_5m": 5, "f.card_count_10m": 10, "f.card_txn_15m": 15, "f.card_30m": 30}[name]
        k = _get_key(event, "card_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "CARD_TXN" and _get_key(e.event, "card_id") == k and _in_window(e.ts, ts, win)
        )

    if name == "f.small_card_10m":
        k = _get_key(event, "card_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "CARD_TXN"
            and _get_key(e.event, "card_id") == k
            and isinstance(e.event.get("amount"), int)
            and e.event["amount"] <= 100
            and _in_window(e.ts, ts, 10)
        )

    if name == "f.card_max_30m":
        k = _get_key(event, "card_id")
        if k is None:
            return None
        amts = [
            e.event["amount"] for e in history
            if e.event.get("type") == "CARD_TXN" and _get_key(e.event, "card_id") == k and _in_window(e.ts, ts, 30) and "amount" in e.event
        ]
        return max(amts) if amts else None

    if name == "f.card_max_120m":
        k = _get_key(event, "card_id")
        if k is None:
            return None
        amts = [
            e.event["amount"] for e in history
            if e.event.get("type") == "CARD_TXN" and _get_key(e.event, "card_id") == k and _in_window(e.ts, ts, 120) and "amount" in e.event
        ]
        if ev_type == "CARD_TXN" and "amount" in event:
            amts.append(event["amount"])
        return max(amts) if amts else None

    if name == "f.cash_count_60m":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "MFS_CASHOUT" and _get_key(e.event, "customer_id") == k and _in_window(e.ts, ts, 60)
        )

    if name == "f.cashouts_10m":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "MFS_CASHOUT" and _get_key(e.event, "account_id") == k and _in_window(e.ts, ts, 10)
        )

    if name == "f.cash_max_45m":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        amts = [
            e.event["amount"] for e in history
            if e.event.get("type") == "MFS_CASHOUT" and _get_key(e.event, "account_id") == k and _in_window(e.ts, ts, 45) and "amount" in e.event
        ]
        return max(amts) if amts else None

    if name in ("f.senders_15m", "f.cp_senders_30m", "f.senders_to_cp_60m", "f.payers_60m"):
        win = {"f.senders_15m": 15, "f.cp_senders_30m": 30, "f.senders_to_cp_60m": 60, "f.payers_60m": 60}[name]
        inc = name != "f.payers_60m"
        k = _get_key(event, "cp_account_id")
        if k is None:
            return None
        vals = [
            e.event.get("account_id") for e in history
            if e.event.get("type") == "TRANSFER" and _get_key(e.event, "cp_account_id") == k and _in_window(e.ts, ts, win)
        ]
        if inc and ev_type == "TRANSFER":
            vals.append(event.get("account_id"))
        return _distinct_count(vals)

    if name == "f.cust_amt_60m":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        return sum(
            int(e.event["amount"]) for e in history
            if e.event.get("type") in ("TRANSFER", "LOGIN")
            and _get_key(e.event, "customer_id") == k
            and _in_window(e.ts, ts, 60)
            and isinstance(e.event.get("amount"), int)
        )

    if name == "f.dev_big_60m":
        k = _get_key(event, "device_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") in ("TRANSFER", "MFS_CASHOUT")
            and _get_key(e.event, "device_id") == k
            and isinstance(e.event.get("amount"), int)
            and e.event["amount"] >= 10000
            and _in_window(e.ts, ts, 60)
        )

    if name == "f.dev_fail_30m":
        k = _get_key(event, "device_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "LOGIN"
            and e.event.get("success") is False
            and _get_key(e.event, "device_id") == k
            and _in_window(e.ts, ts, 30)
        )

    if name == "f.dev_people_60m":
        k = _get_key(event, "device_id")
        if k is None:
            return None
        vals = [
            _get_key(e.event, "customer_id") for e in history
            if e.event.get("type") in ("LOGIN", "TRANSFER")
            and _get_key(e.event, "device_id") == k
            and _in_window(e.ts, ts, 60)
        ]
        return _distinct_count(vals)

    if name == "f.devices_60m":
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        vals = [
            _get_key(e.event, "device_id") for e in history
            if e.event.get("type") == "LOGIN"
            and _get_key(e.event, "customer_id") == k
            and _in_window(e.ts, ts, 60)
        ]
        return _distinct_count(vals)

    if name in ("f.failed_25m", "f.failed_logins_20m", "f.failed_logins_30m", "f.failed_logins_45m", "f.failed_logins_60m"):
        win = {
            "f.failed_25m": 25,
            "f.failed_logins_20m": 20,
            "f.failed_logins_30m": 30,
            "f.failed_logins_45m": 45,
            "f.failed_logins_60m": 60,
        }[name]
        k = _get_key(event, "customer_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") == "LOGIN"
            and e.event.get("success") is False
            and _get_key(e.event, "customer_id") == k
            and _in_window(e.ts, ts, win)
        )

    if name in (
        "f.out_cnt_60m",
        "f.out_count_10m",
        "f.out_count_15m",
        "f.out_count_20m",
        "f.out_count_25m",
        "f.out_count_30m",
    ):
        win = {
            "f.out_cnt_60m": 60,
            "f.out_count_10m": 10,
            "f.out_count_15m": 15,
            "f.out_count_20m": 20,
            "f.out_count_25m": 25,
            "f.out_count_30m": 30,
        }[name]
        k = _get_key(event, "account_id")
        if k is None:
            return None
        return sum(
            1 for e in history
            if e.event.get("type") in _OUT_TYPES
            and _get_key(e.event, "account_id") == k
            and _in_window(e.ts, ts, win)
        )

    if name == "f.out_new_sum_90m":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        return sum(
            int(e.event["amount"]) for e in history
            if e.event.get("type") == "TRANSFER"
            and _get_key(e.event, "account_id") == k
            and e.event.get("counterparty", {}).get("first_seen") is None
            and _in_window(e.ts, ts, 90)
            and isinstance(e.event.get("amount"), int)
        )

    if name in ("f.out_sum_30m_inc", "f.out_sum_15m", "f.out_sum_30m", "f.out_sum_60m", "f.out_sum_90m"):
        win = {
            "f.out_sum_30m_inc": 30,
            "f.out_sum_15m": 15,
            "f.out_sum_30m": 30,
            "f.out_sum_60m": 60,
            "f.out_sum_90m": 90,
        }[name]
        inc = name == "f.out_sum_30m_inc"
        k = _get_key(event, "account_id")
        if k is None:
            return None
        total = sum(
            int(e.event["amount"]) for e in history
            if e.event.get("type") in _OUT_TYPES
            and _get_key(e.event, "account_id") == k
            and _in_window(e.ts, ts, win)
            and isinstance(e.event.get("amount"), int)
        )
        if inc and ev_type in _OUT_TYPES and isinstance(event.get("amount"), int):
            total += int(event["amount"])
        return total

    if name == "f.tr_max_60m":
        k = _get_key(event, "account_id")
        if k is None:
            return None
        amts = [
            e.event["amount"] for e in history
            if e.event.get("type") == "TRANSFER" and _get_key(e.event, "account_id") == k and _in_window(e.ts, ts, 60) and "amount" in e.event
        ]
        return max(amts) if amts else None

    return None


def compute_facts(
    fact_names: list[str],
    event: dict[str, Any],
    ts: datetime,
    history: list[HistoryEntry],
    available_balance: int,
    confirmed_fraud_payees: set[str],
) -> dict[str, Any]:
    """Compute all requested built-in facts and features."""
    return {
        name: compute_fact(name, event, ts, history, available_balance, confirmed_fraud_payees)
        for name in fact_names
    }
