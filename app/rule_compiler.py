"""Deterministic natural-language rule compiler following Rule Language §1.7 & §2."""

from __future__ import annotations

import re
from typing import Any, Optional

from app.models import ApiError, CompiledRule, CompiledRuleset

_REASON_MAP = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

_ENUM_ALIASES: dict[str, tuple[str, str]] = {
    # rails
    "npsb": ("event.rail", "NPSB"),
    "beftn": ("event.rail", "BEFTN"),
    "rtgs": ("event.rail", "RTGS"),
    "internal": ("event.rail", "INTERNAL"),
    # entry_mode
    "online": ("event.entry_mode", "ONLINE"),
    "pos": ("event.entry_mode", "POS"),
    "point of sale": ("event.entry_mode", "POS"),
    # segments
    "student": ("event.customer.segment", "STUDENT"),
    "salaried": ("event.customer.segment", "SALARIED"),
    "business": ("event.customer.segment", "BUSINESS"),
    "elderly": ("event.customer.segment", "ELDERLY"),
    "expat_family": ("event.customer.segment", "EXPAT_FAMILY"),
    "expat family": ("event.customer.segment", "EXPAT_FAMILY"),
    "general": ("event.customer.segment", "GENERAL"),
    # age_band
    "18-25": ("event.customer.age_band", "18-25"),
    "26-35": ("event.customer.age_band", "26-35"),
    "36-45": ("event.customer.age_band", "36-45"),
    "46-59": ("event.customer.age_band", "46-59"),
    "60+": ("event.customer.age_band", "60+"),
    "aged 60 or more": ("event.customer.age_band", "60+"),
    # event types
    "transfer": ("event.type", "TRANSFER"),
    "mfs cash-out": ("event.type", "MFS_CASHOUT"),
    "mfs cashout": ("event.type", "MFS_CASHOUT"),
    "card payment": ("event.type", "CARD_TXN"),
    "bill payment": ("event.type", "BILL_PAY"),
    "salary credit": ("event.type", "SALARY_CREDIT"),
    "incoming remittance": ("event.type", "REMITTANCE_IN"),
    "login": ("event.type", "LOGIN"),
    "device change": ("event.type", "DEVICE_CHANGE"),
    "sim swap": ("event.type", "SIM_SWAP"),
    "password reset": ("event.type", "PASSWORD_RESET"),
    "beneficiary add": ("event.type", "BENEFICIARY_ADD"),
    "analyst verdict": ("event.type", "ANALYST_VERDICT"),
}


def _extract_outcome_and_condition(text: str) -> tuple[str, str, str, bool, bool]:
    """Extract (condition_text, decision, reason, freeze, stop) from rule text."""
    lower = text.lower()

    # 1. Stop flag
    if re.search(r"don['’]t check any further rules|do not check any further rules", lower):
        stop = True
    elif re.search(r"keep checking the rest", lower):
        stop = False
    else:
        raise ValueError("Missing stop flag in rule text")

    # 2. Freeze flag
    freeze = "freeze the account" in lower

    # 3. Reason
    reason: Optional[str] = None
    for phrase, code in _REASON_MAP:
        if phrase in lower:
            reason = code
            break
    if reason is None:
        raise ValueError("Missing reason in rule text")

    # 4. Decision
    dec_match = re.search(r"\b(approve|hold|decline)\b", lower)
    if not dec_match:
        raise ValueError("Missing decision in rule text")
    decision = dec_match.group(1).upper()
    if decision != "DECLINE":
        freeze = False

    # 5. Isolate condition text
    # Remove stop sentence if separate ("Once that matches, don't check any further rules.")
    cond = text.strip()
    cond = re.sub(
        r"\s*(?:once that matches|after that|if so)?,?\s*(?:and\s+)?(?:don['’]t check any further rules|do not check any further rules|keep checking the rest)\.?\s*$",
        "",
        cond,
        flags=re.IGNORECASE,
    ).strip()

    # Check if outcome is at the beginning: "<Decision> it ... when <cond>"
    when_match = re.match(
        r"^(?:approve|hold|decline)\s+it\b.*?\b(?:when|if)\b\s*(.+)$",
        cond,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if when_match:
        cond = when_match.group(1).strip()
    else:
        # Outcome is at the end: "If <cond>, then <decision> it ..."
        cond = re.sub(r"^if\s+", "", cond, flags=re.IGNORECASE).strip()
        cond = re.sub(
            r",?\s*(?:then\s+)?(?:approve|hold|decline)\s+it\b.*$",
            "",
            cond,
            flags=re.IGNORECASE | re.DOTALL,
        ).strip()

    cond = cond.rstrip(". ").strip()
    return cond, decision, reason, freeze, stop


def _mask_protected(text: str) -> tuple[str, list[str]]:
    """Replace double-quoted strings and parenthesized notes with placeholders."""
    placeholders: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        idx = len(placeholders)
        placeholders.append(match.group(0))
        return f"__PH_{idx}__"

    # Mask quoted strings first, then parenthesized expressions
    masked = re.sub(r'"[^"]*"', _repl, text)
    masked = re.sub(r"\([^)]*\)", _repl, masked)
    return masked, placeholders


def _unmask(text: str, placeholders: list[str]) -> str:
    def _repl(match: re.Match[str]) -> str:
        return placeholders[int(match.group(1))]

    prev = None
    cur = text
    while prev != cur:
        prev = cur
        cur = re.sub(r"__PH_(\d+)__", _repl, cur)
    return cur


def _split_top_level_and_or(masked: str, kw: str) -> list[str]:
    """Split masked text by top-level `and` / `or` without breaking `X or more`, `missing or null`, etc."""
    if kw == "or":
        # Protect "or more", "or less", "missing or null"
        protected = re.sub(r"\bor\s+(more|less|null)\b", lambda m: f"__OR_{m.group(1).upper()}__", masked, flags=re.IGNORECASE)
        parts = re.split(r"(?:,\s*|\s+)or\s+", protected, flags=re.IGNORECASE)
        return [
            re.sub(r"__OR_(MORE|LESS|NULL)__", lambda m: f"or {m.group(1).lower()}", p).strip(" ,")
            for p in parts
            if p.strip(" ,")
        ]
    else:
        # Protect "on top of both of those"
        parts = re.split(r"(?:,\s*|\s+)and\s+", masked, flags=re.IGNORECASE)
        return [p.strip(" ,") for p in parts if p.strip(" ,")]


def _split_list_items(masked: str) -> list[str]:
    """Split items in a spoken list like 'A, B, and C' or 'A, B, and either C or D'."""
    masked = re.sub(r"^[:\s]+", "", masked).strip()
    items = re.split(r",\s*(?:and|or)\s+|,\s+", masked, flags=re.IGNORECASE)
    return [it.strip(" ,.") for it in items if it.strip(" ,.")]


def _parse_value_token(raw: str) -> Any:
    raw = raw.strip().rstrip(".,;")
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    m_num = re.match(r"^(?:the\s+)?number\s+(-?\d+)$", low)
    if m_num:
        return int(m_num.group(1))
    m_str = re.match(r'^(?:the\s+)?string\s+"([^"]*)"$', raw, flags=re.IGNORECASE)
    if m_str:
        return m_str.group(1)
    m_q = re.match(r'^"([^"]*)"$', raw)
    if m_q:
        return m_q.group(1)
    m_int = re.match(r"^(-?\d+)(?:\s*(?:taka|minutes?|mins?|days?|times?))?$", low)
    if m_int:
        return int(m_int.group(1))
    # Enum plain words
    if low in _ENUM_ALIASES:
        return _ENUM_ALIASES[low][1]
    return raw


def _parse_list_values(raw: str) -> list[Any]:
    raw = raw.strip().rstrip(".")
    if "empty list of values" in raw.lower():
        return []
    # Extract quoted items or comma/and/or separated items
    items: list[Any] = []
    # Split by comma, preserving quoted strings
    masked, ph = _mask_protected(raw)
    parts = re.split(r",\s*(?:and|or)?\s*|\s+(?:and|or)\s+", masked)
    for p in parts:
        p_un = _unmask(p, ph).strip()
        if p_un:
            items.append(_parse_value_token(p_un))
    return items


def _identify_fact(phrase: str) -> str:
    """Map an English fact phrase to its exact Keyword Table keyword (or '__unknown__')."""
    p = re.sub(r"\([^)]*\)", "", phrase).lower().strip()
    p = re.sub(r"\s+", " ", p)

    # Check specific window / feature patterns first!
    win_match = re.search(r"\b(\d+)\s+minutes?\b", p)
    win = int(win_match.group(1)) if win_match else None
    inclusive = any(w in p for w in ("including this", "also counts", "current event counts", "with this one"))

    # --- Built-in facts ---
    if "available balance" in p or ("balance" in p and "account" in p and "opening" not in p):
        return "account.balance"
    if "hour" in p and ("dhaka" in p or "clock" in p or "happened" in p or "event" in p):
        return "txn.hour"
    if "usual city" in p or "home_geo" in p or ("home" in p and ("city" in p or "district" in p or "place" in p or "location" in p)):
        if "same as" in p or "is in" in p or "matches" in p or "whether" in p:
            return "txn.geo_is_home"
    if "percent" in p or "percentage" in p or "monthly outgoing" in p:
        if "average monthly outgoing" in p and ("percent" in p or "%" in p or "of" in p and "amount" in p):
            return "txn.amount_pct_of_monthly_avg"
        if "average monthly outgoing" in p:
            return "event.customer.avg_monthly_out"
    if ("never paid before" in p or "payee is new" in p or "first time" in p and "payee" in p) and "days" not in p:
        return "counterparty.is_new"
    if "days ago" in p and "first paid" in p:
        return "counterparty.first_seen_days"
    if "confirmed" in p and ("fraud" in p or "fraudster" in p):
        return "counterparty.confirmed_fraud"
    if ("minutes" in p or "mins" in p) and "beneficiary" in p:
        return "counterparty.mins_since_beneficiary_add"

    # --- Features: minutes since ---
    if (("minutes" in p or "mins" in p) and ("since" in p or "ago" in p)) or (
        "sim" in p and ("swap" in p or "swapped" in p)
    ):
        if "sim" in p and ("swap" in p or "swapped" in p):
            return "f.mins_since_sim_swap"
        if "device change" in p or ("moved" in p and "device" in p):
            return "f.mins_since_device_change"
        if "password reset" in p or "reset" in p:
            return "f.mins_since_reset"
        if "failed" in p and ("log in" in p or "login" in p):
            return "f.mins_since_fail"
        if ("successful" in p or "succeeded" in p) and ("log in" in p or "login" in p):
            return "f.mins_since_login"
        if "outgoing payment" in p:
            return "f.mins_since_out"

    # --- Features: latest values ---
    if "latest" in p or "last" in p:
        if "memo" in p:
            if "cash-out" in p or "cashout" in p or "outgoing" in p:
                return "f.last_out_memo"
            if "transfer" in p:
                return "f.last_memo"
        if "reset" in p and "method" in p:
            return "f.last_reset_method"
        if "new device" in p or ("device" in p and "change" in p):
            return "f.new_device"

    # --- Features: windowed aggregations ---
    if win is not None:
        # Outgoing payments
        if "outgoing payment" in p or ("transfer" in p and "mfs cash-out" in p and "card payment" in p and "bill payment" in p):
            if "sum" in p or "total" in p:
                if inclusive and win == 30:
                    return "f.out_sum_30m_inc"
                if not inclusive and win in (15, 30, 60, 90):
                    return f"f.out_sum_{win}m"
                return "__unknown__"
            if "number of" in p or "count" in p or "made" in p or "sent" in p:
                if win == 60:
                    return "f.out_cnt_60m"
                if win in (10, 15, 20, 25, 30):
                    return f"f.out_count_{win}m"
                return "__unknown__"

        # New-payee transfer sum
        if ("sum" in p or "total" in p) and "transfer" in p and ("never paid" in p or "new payee" in p or "first_seen" in p):
            if win == 90:
                return "f.out_new_sum_90m"
            return "__unknown__"

        # Failed logins
        if ("failed" in p or "unsuccessful" in p) and ("log in" in p or "login" in p):
            if "same device" in p and win == 30:
                return "f.dev_fail_30m"
            if win == 25:
                return "f.failed_25m"
            if win in (20, 30, 45, 60):
                return f"f.failed_logins_{win}m"
            return "__unknown__"

        # Card payments
        if "card payment" in p or "card_txn" in p:
            if "largest" in p or "max" in p:
                if inclusive and win == 120:
                    return "f.card_max_120m"
                if not inclusive and win == 30:
                    return "f.card_max_30m"
                return "__unknown__"
            if ("100" in p or "small" in p) and win == 10:
                return "f.small_card_10m"
            if win == 5:
                return "f.card_cnt_5m"
            if win == 10:
                return "f.card_count_10m"
            if win == 15:
                return "f.card_txn_15m"
            if win == 30:
                return "f.card_30m"
            return "__unknown__"

        # MFS cash-outs
        if "mfs cash-out" in p or "cash-out" in p or "cashout" in p:
            if ("different" in p or "distinct" in p) and "agent" in p and win == 90:
                return "f.agents_90m"
            if ("largest" in p or "max" in p) and win == 45:
                return "f.cash_max_45m"
            if "same customer" in p and win == 60:
                return "f.cash_count_60m"
            if "same account" in p and win == 10:
                return "f.cashouts_10m"

        # Bill payments
        if "bill payment" in p and win == 20:
            return "f.bills_20m"

        # Payee distinct senders
        if ("different" in p or "distinct" in p) and ("account" in p or "sender" in p or "payer" in p) and ("payee" in p or "counterparty" in p):
            if win == 15:
                return "f.senders_15m"
            if win == 30:
                return "f.cp_senders_30m"
            if win == 60:
                return "f.senders_to_cp_60m" if inclusive else "f.payers_60m"
            return "__unknown__"

        # Device features
        if "same device" in p and win == 60:
            if "10000" in p:
                return "f.dev_big_60m"
            if "different" in p and "customer" in p:
                return "f.dev_people_60m"
        if "different" in p and "device" in p and "same customer" in p and win == 60:
            return "f.devices_60m"

        # Customer amount 60m
        if ("sum" in p or "total" in p) and "same customer" in p and win == 60:
            return "f.cust_amt_60m"

        # Largest transfer
        if ("largest" in p or "max" in p) and "transfer" in p and win == 60:
            return "f.tr_max_60m"

        return "__unknown__"

    # --- Event fields ---
    if "event type" in p or "type of event" in p:
        return "event.type"
    if "amount" in p:
        return "event.amount"
    if "account age" in p or "days since the account was opened" in p:
        return "event.customer.account_age_days"
    if "last active" in p or "days since" in p and "active" in p:
        return "event.customer.last_active_days"
    if "segment" in p:
        return "event.customer.segment"
    if "age band" in p:
        return "event.customer.age_band"
    if "home" in p and ("city" in p or "district" in p or "geo" in p):
        return "event.customer.home_geo"
    if "customer" in p and "id" in p:
        return "event.customer.id"
    if "rail" in p:
        return "event.rail"
    if "memo" in p:
        return "event.memo"
    if "payee" in p and "bank" in p:
        return "event.counterparty.bank"
    if "payee" in p and "name" in p:
        return "event.counterparty.name"
    if "payee" in p and "account" in p:
        return "event.counterparty.account_id"
    if "beneficiary" in p and "bank" in p:
        return "event.beneficiary.bank"
    if "beneficiary" in p and "name" in p:
        return "event.beneficiary.name"
    if "beneficiary" in p and "account" in p:
        return "event.beneficiary.account_id"
    if "merchant" in p and "category" in p:
        return "event.merchant.category"
    if "merchant" in p and "country" in p:
        return "event.merchant.country"
    if "merchant" in p:
        return "event.merchant.id"
    if "entry mode" in p or "card was used" in p:
        return "event.entry_mode"
    if "card" in p:
        return "event.card_id"
    if "biller" in p:
        return "event.biller_category"
    if "agent" in p:
        return "event.agent_id"
    if "source country" in p or "remittance came from" in p:
        return "event.source_country"
    if "salary" in p and "source" in p or "who paid the salary" in p:
        return "event.source"
    if "old device" in p:
        return "event.old_device_id"
    if "new device" in p:
        return "event.new_device_id"
    if "device" in p:
        return "event.device_id"
    if "reset" in p and "method" in p:
        return "event.method"
    if "city" in p or "district" in p or "where this event was made" in p:
        return "event.geo"
    if "login" in p and ("worked" in p or "succeeded" in p or "success" in p):
        return "event.success"
    if "account" in p:
        return "event.account_id"

    return "__unknown__"


def _parse_leaf(clause: str) -> dict[str, Any]:
    """Parse a single atomic comparison clause into {'fact', 'op', 'value'}."""
    c = clause.strip().rstrip(".")
    low = c.lower()

    # Special shorthand patterns from §1.7 & Night 0
    if re.match(r"^(?:it(?:'s| is)\s+a\s+transfer|this\s+(?:event\s+)?is\s+a\s+transfer)\b", low):
        if "never paid before" in low or "new payee" in low:
            return {
                "all": [
                    {"fact": "event.type", "op": "eq", "value": "TRANSFER"},
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                ]
            }
        return {"fact": "event.type", "op": "eq", "value": "TRANSFER"}

    if "to a payee" in low and "never paid before" in low:
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    if "confirmed" in low and ("fraud" in low or "fraudster" in low) and "not" not in low:
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}

    if re.search(r"\b(?:sent|made)\s+(?:by|via|over)\s+(npsb|beftn|rtgs|internal)\b", low):
        m = re.search(r"\b(?:sent|made)\s+(?:by|via|over)\s+(npsb|beftn|rtgs|internal)\b", low)
        return {"fact": "event.rail", "op": "eq", "value": m.group(1).upper()}  # type: ignore[union-attr]

    if re.search(r"\b(?:used|made)\s+(online|pos)\b", low):
        m = re.search(r"\b(?:used|made)\s+(online|pos)\b", low)
        return {"fact": "event.entry_mode", "op": "eq", "value": m.group(1).upper()}  # type: ignore[union-attr]

    if re.search(r"\b(elderly|student|salaried|business|expat_family|general)\s+customer", low):
        m = re.search(r"\b(elderly|student|salaried|business|expat_family|general)\s+customer", low)
        return {"fact": "event.customer.segment", "op": "eq", "value": m.group(1).upper()}  # type: ignore[union-attr]

    if "aged 60 or more" in low:
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}

    # 1. is_missing
    if re.search(r"\bis\s+missing\s+or\s+null\b", low):
        fact_part = re.split(r"\bis\s+missing\s+or\s+null\b", c, maxsplit=1, flags=re.IGNORECASE)[0]
        return {"fact": _identify_fact(fact_part), "op": "is_missing", "value": None}

    # 2. contains_any
    m_ca = re.search(r"\bcontains\s+any\s+of\s+these,\s*ignoring\s+case:\s*(.+)$", c, flags=re.IGNORECASE)
    if m_ca:
        fact_part = c[: m_ca.start()]
        vals = _parse_list_values(m_ca.group(1))
        return {"fact": _identify_fact(fact_part), "op": "contains_any", "value": [str(v) for v in vals]}

    # 3. in / not_in
    m_in = re.search(r"\bis\s+(one|none)\s+of(?:\s+these)?:\s*(.+)$", c, flags=re.IGNORECASE)
    if not m_in:
        m_in = re.search(r"\bis\s+(one|none)\s+of\s+(.+)$", c, flags=re.IGNORECASE)
    if m_in:
        op = "in" if m_in.group(1).lower() == "one" else "not_in"
        fact_part = c[: m_in.start()]
        vals = _parse_list_values(m_in.group(2))
        return {"fact": _identify_fact(fact_part), "op": op, "value": vals}

    # 4. neq
    m_neq = re.search(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal)\s+(.+)$", c, flags=re.IGNORECASE)
    if m_neq:
        fact_part = c[: m_neq.start()]
        return {"fact": _identify_fact(fact_part), "op": "neq", "value": _parse_value_token(m_neq.group(1))}

    # 5. Numeric boundaries: gte, lte, gt, lt
    # "X or more", "X or less"
    m_or_bound = re.search(r"(-?\d+)\s+(?:[a-z]+\s+){0,2}or\s+(more|less)\b", c, flags=re.IGNORECASE)
    if m_or_bound:
        op = "gte" if m_or_bound.group(2).lower() == "more" else "lte"
        val = int(m_or_bound.group(1))
        fact_phrase = c[: m_or_bound.start()] + " " + c[m_or_bound.end():]
        return {"fact": _identify_fact(fact_phrase), "op": op, "value": val}

    m_prefix_bound = re.search(r"\b(at\s+least|no\s+more\s+than|at\s+most|more\s+than|greater\s+than|less\s+than|fewer\s+than)\s+(-?\d+)\b", c, flags=re.IGNORECASE)
    if m_prefix_bound:
        kw = m_prefix_bound.group(1).lower()
        val = int(m_prefix_bound.group(2))
        op = {
            "at least": "gte",
            "no more than": "lte",
            "at most": "lte",
            "more than": "gt",
            "greater than": "gt",
            "less than": "lt",
            "fewer than": "lt",
        }[re.sub(r"\s+", " ", kw)]
        fact_phrase = c[: m_prefix_bound.start()] + " " + c[m_prefix_bound.end():]
        return {"fact": _identify_fact(fact_phrase), "op": op, "value": val}

    # 6. eq
    m_eq = re.search(r"\b(?:is\s+equal\s+to|equals|is|was)\s+(.+)$", c, flags=re.IGNORECASE)
    if m_eq:
        fact_part = c[: m_eq.start()]
        return {"fact": _identify_fact(fact_part), "op": "eq", "value": _parse_value_token(m_eq.group(1))}

    # Fallback: boolean fact ("counterparty is confirmed fraud", etc.)
    return {"fact": _identify_fact(c), "op": "eq", "value": True}


def _parse_condition(text: str) -> dict[str, Any]:
    """Recursively parse a condition expression."""
    s = text.strip().rstrip(".")
    low = s.lower()

    # Empty condition lists
    if "empty list of conditions" in low:
        if "always true" in low or "all of" in low:
            return {"all": []}
        return {"any": []}

    # Negation: "it is not the case that ..."
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.IGNORECASE | re.DOTALL)
    if m_not:
        return {"not": _parse_condition(m_not.group(1))}

    # Spoken list: "three things come together: ..." / "all of these: ..." / "any one of these: ..."
    m_group = re.match(
        r"^(?:(all\s+of\s+these|any\s+one\s+of\s+these|any\s+of\s+these|(?:\w+\s+things(?:\s+come\s+together)?)))\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_group:
        header = m_group.group(1).lower()
        body = m_group.group(2)
        masked, ph = _mask_protected(body)
        raw_items = _split_list_items(masked)
        children = [_parse_condition(_unmask(it, ph)) for it in raw_items]
        if "any" in header:
            return {"any": children}
        return {"all": children}

    # Strip "on top of both of those" / "on top of that" connector
    s = re.sub(r"\bon\s+top\s+of\s+(?:both\s+of\s+those|that)\b\s*", "", s, flags=re.IGNORECASE).strip()

    masked, ph = _mask_protected(s)

    # Check top-level `and`
    and_parts = _split_top_level_and_or(masked, "and")
    if len(and_parts) > 1:
        # Handle "both X" prefix on first part
        children = []
        for idx, p in enumerate(and_parts):
            unmasked = _unmask(p, ph)
            if idx == 0:
                unmasked = re.sub(r"^both\s+", "", unmasked, flags=re.IGNORECASE).strip()
            children.append(_parse_condition(unmasked))
        return {"all": children}

    # Check top-level `or`
    or_parts = _split_top_level_and_or(masked, "or")
    if len(or_parts) > 1:
        children = []
        for idx, p in enumerate(or_parts):
            unmasked = _unmask(p, ph)
            if idx == 0:
                unmasked = re.sub(r"^either\s+", "", unmasked, flags=re.IGNORECASE).strip()
            children.append(_parse_condition(unmasked))
        return {"any": children}

    # Strip leading "both " or "either " if single clause
    s_clean = re.sub(r"^(?:both|either)\s+", "", s, flags=re.IGNORECASE).strip()
    return _parse_leaf(s_clean)


def compile_rule(rule_dict: dict[str, Any]) -> CompiledRule:
    """Compile a single JSON rule object with English `text` into a `CompiledRule`."""
    rule_id = str(rule_dict["id"])
    priority = int(rule_dict["priority"])
    enabled = bool(rule_dict["enabled"])
    text = str(rule_dict["text"])

    cond_text, decision, reason, freeze, stop = _extract_outcome_and_condition(text)
    when = _parse_condition(cond_text)

    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
    )


def compile_ruleset(ruleset_dict: dict[str, Any]) -> CompiledRuleset:
    """Compile an entire ruleset dict, raising ApiError(422, 'COMPILATION_FAILED') on failure."""
    try:
        version = str(ruleset_dict["version"])
        default_obj = ruleset_dict["default"]
        default_decision = str(default_obj["decision"])
        default_reason = str(default_obj["reason"])
        compiled_rules = [compile_rule(r) for r in ruleset_dict.get("rules", [])]
        # Sort by priority ascending, then id ascending code-point order
        compiled_rules.sort(key=lambda r: (r.priority, r.id))
        return CompiledRuleset(
            version=version,
            default_decision=default_decision,
            default_reason=default_reason,
            rules=compiled_rules,
        )
    except Exception as exc:
        raise ApiError(422, "COMPILATION_FAILED") from exc
