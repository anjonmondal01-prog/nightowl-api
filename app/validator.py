"""Strict request validation producing exact 400 error codes."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.models import (
    AGE_BANDS,
    ENTRY_MODES,
    EVENT_TYPES,
    MONEY_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
    ApiError,
)

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def parse_ts(val: Any) -> datetime:
    if not isinstance(val, str) or not _TS_RE.match(val):
        raise ApiError(400, "INVALID_FIELD")
    try:
        return datetime.fromisoformat(val)
    except ValueError as exc:
        raise ApiError(400, "INVALID_FIELD") from exc


def parse_date(val: Any) -> date:
    if not isinstance(val, str) or not _DATE_RE.match(val):
        raise ApiError(400, "INVALID_FIELD")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise ApiError(400, "INVALID_FIELD") from exc


def _require_key(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ApiError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str, allow_empty: bool = False) -> str:
    val = _require_key(obj, key)
    if not isinstance(val, str):
        raise ApiError(400, "INVALID_FIELD")
    if not allow_empty and len(val) == 0:
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_int(obj: dict[str, Any], key: str, min_val: int = 0) -> int:
    val = _require_key(obj, key)
    if not is_strict_int(val) or val < min_val:
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    val = _require_key(obj, key)
    if not isinstance(val, bool):
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_key(obj, key)
    if not isinstance(val, dict):
        raise ApiError(400, "INVALID_FIELD")
    return val


def _validate_customer(event: dict[str, Any]) -> None:
    cust = _require_dict(event, "customer")
    _require_str(cust, "id")
    seg = _require_str(cust, "segment")
    if seg not in SEGMENTS:
        raise ApiError(400, "INVALID_FIELD")
    age_band = _require_str(cust, "age_band")
    if age_band not in AGE_BANDS:
        raise ApiError(400, "INVALID_FIELD")
    _require_int(cust, "account_age_days", min_val=0)
    _require_int(cust, "last_active_days", min_val=0)
    _require_int(cust, "avg_monthly_out", min_val=0)
    _require_str(cust, "home_geo")


def _validate_counterparty(event: dict[str, Any]) -> None:
    cp = _require_dict(event, "counterparty")
    _require_str(cp, "account_id")
    _require_str(cp, "bank")
    _require_str(cp, "name")
    if "first_seen" not in cp:
        raise ApiError(400, "MISSING_FIELD")
    if cp["first_seen"] is not None:
        parse_date(cp["first_seen"])


def _validate_beneficiary(event: dict[str, Any]) -> None:
    ben = _require_dict(event, "beneficiary")
    _require_str(ben, "account_id")
    _require_str(ben, "bank")
    _require_str(ben, "name")


def _validate_merchant(event: dict[str, Any]) -> None:
    merch = _require_dict(event, "merchant")
    _require_str(merch, "id")
    _require_str(merch, "category")
    _require_str(merch, "country")


def _validate_memo(event: dict[str, Any]) -> None:
    if "memo" in event and event["memo"] is not None:
        if not isinstance(event["memo"], str):
            raise ApiError(400, "INVALID_FIELD")


def _validate_config(event: dict[str, Any]) -> None:
    cfg = _require_dict(event, "config")
    parse_ts(_require_key(cfg, "night_start"))
    parse_ts(_require_key(cfg, "night_end"))
    _require_int(cfg, "hold_capacity_per_hour", min_val=0)
    _require_int(cfg, "gap_timeout_ms", min_val=0)
    accounts = _require_key(cfg, "accounts")
    if not isinstance(accounts, list):
        raise ApiError(400, "INVALID_FIELD")
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ApiError(400, "INVALID_FIELD")
        _require_str(acc, "account_id")
        _require_str(acc, "customer_id")
        _require_int(acc, "balance", min_val=0)
    _require_dict(cfg, "rules")


def validate_event_structure(event: dict[str, Any]) -> datetime:
    """Validate envelope and type-specific fields. Returns parsed `ts`."""
    _require_str(event, "session_id")
    _require_int(event, "seq", min_val=1)
    ev_type = _require_str(event, "type")
    if ev_type not in EVENT_TYPES:
        raise ApiError(400, "UNKNOWN_TYPE")

    ts = parse_ts(_require_key(event, "ts"))
    parse_ts(_require_key(event, "received_at"))

    if ev_type == "SESSION_START":
        _validate_config(event)
    elif ev_type == "SESSION_END":
        pass
    elif ev_type == "RULES_UPDATE":
        _require_dict(event, "rules")
    elif ev_type == "ANALYST_VERDICT":
        _require_int(event, "ref_seq", min_val=1)
        verdict = _require_str(event, "verdict")
        if verdict not in VERDICTS:
            raise ApiError(400, "INVALID_FIELD")
    elif ev_type == "LOGIN":
        _validate_customer(event)
        _require_str(event, "device_id")
        _require_str(event, "geo")
        _require_bool(event, "success")
    elif ev_type == "DEVICE_CHANGE":
        _validate_customer(event)
        _require_str(event, "old_device_id")
        _require_str(event, "new_device_id")
    elif ev_type == "SIM_SWAP":
        _validate_customer(event)
    elif ev_type == "PASSWORD_RESET":
        _validate_customer(event)
        _require_str(event, "device_id")
        _require_str(event, "method")
    elif ev_type == "BENEFICIARY_ADD":
        _validate_customer(event)
        _validate_beneficiary(event)
    elif ev_type == "SALARY_CREDIT":
        _validate_customer(event)
        _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "source")
    elif ev_type == "REMITTANCE_IN":
        _validate_customer(event)
        _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "source_country")
    elif ev_type == "BILL_PAY":
        _validate_customer(event)
        _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "biller_category")
    elif ev_type == "CARD_TXN":
        _validate_customer(event)
        _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "card_id")
        _validate_merchant(event)
        entry_mode = _require_str(event, "entry_mode")
        if entry_mode not in ENTRY_MODES:
            raise ApiError(400, "INVALID_FIELD")
    elif ev_type == "MFS_CASHOUT":
        _validate_customer(event)
        _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "agent_id")
        _require_str(event, "geo")
        _validate_memo(event)
    elif ev_type == "TRANSFER":
        _validate_customer(event)
        _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        rail = _require_str(event, "rail")
        if rail not in RAILS:
            raise ApiError(400, "INVALID_FIELD")
        _require_str(event, "device_id")
        _require_str(event, "geo")
        _validate_counterparty(event)
        _validate_memo(event)

    return ts


def validate_session_accounts(event: dict[str, Any], known_accounts: set[str]) -> None:
    """Verify money event accounts belong to config.accounts."""
    ev_type = event["type"]
    if ev_type not in MONEY_TYPES:
        return
    if event["account_id"] not in known_accounts:
        raise ApiError(400, "UNKNOWN_ACCOUNT")
    if ev_type == "TRANSFER" and event.get("rail") == "INTERNAL":
        cp_acc = event["counterparty"]["account_id"]
        if cp_acc not in known_accounts:
            raise ApiError(400, "UNKNOWN_ACCOUNT")
