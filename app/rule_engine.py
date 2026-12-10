"""Exact rule evaluator implementing Rule Language §1.3, §1.4, and §1.5."""

from __future__ import annotations

import unicodedata
from typing import Any

from app.models import CompiledRule, CompiledRuleset, DECISION_SEVERITY


def _strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _strict_eq(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    return a == b


def get_event_field(event: dict[str, Any], path: str) -> Any:
    """Resolve `event.<dotted.path>` from current event; returns None if missing."""
    if not path.startswith("event."):
        return None
    parts = path[6:].split(".")
    cur: Any = event
    for part in parts:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _collect_facts_from_cond(cond: dict[str, Any], out: set[str]) -> None:
    if "fact" in cond:
        f = cond["fact"]
        if not f.startswith("event.") and f != "__unknown__":
            out.add(f)
    elif "all" in cond:
        for child in cond["all"]:
            _collect_facts_from_cond(child, out)
    elif "any" in cond:
        for child in cond["any"]:
            _collect_facts_from_cond(child, out)
    elif "not" in cond:
        _collect_facts_from_cond(cond["not"], out)


def extract_referenced_facts(ruleset: CompiledRuleset) -> list[str]:
    """Return all built-in facts and f.* features read by enabled rules, preserving first-seen order."""
    seen: set[str] = set()
    ordered: list[str] = []

    def _walk(cond: dict[str, Any]) -> None:
        if "fact" in cond:
            f = cond["fact"]
            if not f.startswith("event.") and f != "__unknown__" and f not in seen:
                seen.add(f)
                ordered.append(f)
        elif "all" in cond:
            for c in cond["all"]:
                _walk(c)
        elif "any" in cond:
            for c in cond["any"]:
                _walk(c)
        elif "not" in cond:
            _walk(cond["not"])

    for rule in ruleset.rules:
        if rule.enabled:
            _walk(rule.when)
    return ordered


def eval_condition(cond: dict[str, Any], event: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Evaluate a compiled condition AST node."""
    if "all" in cond:
        return all(eval_condition(c, event, facts) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, event, facts) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], event, facts)

    fact_name = cond["fact"]
    op = cond["op"]
    target = cond.get("value")

    if fact_name == "__unknown__":
        val = None
    elif fact_name.startswith("event."):
        val = get_event_field(event, fact_name)
    else:
        val = facts.get(fact_name)

    if op == "is_missing":
        return val is None

    # For every operator except is_missing, missing/null fact is always false
    if val is None:
        return False

    if op == "eq":
        return _strict_eq(val, target)
    if op == "neq":
        if type(val) is not type(target):
            return False
        return val != target
    if op in ("gt", "gte", "lt", "lte"):
        if not _strict_int(val) or not _strict_int(target):
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        return val <= target
    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_eq(val, item) for item in target)
    if op == "not_in":
        if not isinstance(target, list):
            return False
        return not any(_strict_eq(val, item) for item in target)
    if op == "contains_any":
        if not isinstance(val, str) or not isinstance(target, list):
            return False
        val_norm = unicodedata.normalize("NFC", val).lower()
        for item in target:
            if isinstance(item, str):
                item_norm = unicodedata.normalize("NFC", item).lower()
                if item_norm in val_norm:
                    return True
        return False

    return False


def evaluate_ruleset(
    ruleset: CompiledRuleset,
    event: dict[str, Any],
    facts: dict[str, Any],
) -> tuple[str, list[str], list[str], bool]:
    """
    Evaluate all enabled rules in priority order.
    Returns (decision, reason_codes, matched_rules, should_freeze).
    """
    matched_rules: list[str] = []
    reasons_raw: list[str] = []
    best_decision: str | None = None
    should_freeze = False

    for rule in ruleset.rules:
        if not rule.enabled:
            continue
        if eval_condition(rule.when, event, facts):
            matched_rules.append(rule.id)
            reasons_raw.append(rule.reason)
            if best_decision is None or DECISION_SEVERITY[rule.decision] > DECISION_SEVERITY[best_decision]:
                best_decision = rule.decision
            if rule.decision == "DECLINE" and rule.freeze:
                should_freeze = True
            if rule.stop:
                break

    if not matched_rules:
        return ruleset.default_decision, [ruleset.default_reason], [], False

    non_none = []
    seen_r: set[str] = set()
    for r in reasons_raw:
        if r != "NONE" and r not in seen_r:
            seen_r.add(r)
            non_none.append(r)

    reason_codes = non_none if non_none else ["NONE"]
    return best_decision or ruleset.default_decision, reason_codes, matched_rules, should_freeze
