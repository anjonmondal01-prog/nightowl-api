"""Tests for natural language rule compiler and strict rule engine evaluation."""

from app.rule_compiler import compile_ruleset
from app.rule_engine import eval_condition, evaluate_ruleset, extract_referenced_facts


def test_strict_types_and_missing_facts() -> None:
    # Boolean is NOT an integer
    assert eval_condition(
        {"fact": "counterparty.is_new", "op": "eq", "value": 1},
        {},
        {"counterparty.is_new": True},
    ) is False
    assert eval_condition(
        {"fact": "counterparty.is_new", "op": "eq", "value": True},
        {},
        {"counterparty.is_new": True},
    ) is True

    # neq and not_in on missing fact return False; surrounding not turns False -> True
    assert eval_condition(
        {"fact": "event.memo", "op": "neq", "value": "test"},
        {},
        {},
    ) is False
    assert eval_condition(
        {"not": {"fact": "event.memo", "op": "neq", "value": "test"}},
        {},
        {},
    ) is True
    assert eval_condition(
        {"fact": "event.memo", "op": "not_in", "value": []},
        {},
        {},
    ) is False
    assert eval_condition(
        {"fact": "event.memo", "op": "not_in", "value": []},
        {"memo": ""},
        {},
    ) is True

    # is_missing: empty string "" is present, null/absent is missing
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, {"memo": ""}, {}) is False
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, {"memo": None}, {}) is True
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, {}, {}) is True


def test_contains_any_nfc_and_empty_string() -> None:
    # Decomposed vs composed Unicode (NFC normalization)
    decomposed = "Cafe\u0301"
    composed = "caf\u00e9"
    assert eval_condition(
        {"fact": "event.memo", "op": "contains_any", "value": [composed]},
        {"memo": decomposed},
        {},
    ) is True
    assert eval_condition(
        {"fact": "event.memo", "op": "contains_any", "value": [""]},
        {"memo": "hello"},
        {},
    ) is True
    assert eval_condition(
        {"fact": "event.memo", "op": "contains_any", "value": []},
        {"memo": "hello"},
        {},
    ) is False


def test_compile_complex_english_rules_and_priority() -> None:
    ruleset_dict = {
        "version": "R-TEST",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-B",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the memo contains any of these, ignoring case: \"urgent\", \"prize\", "
                    "and it is not the case that the merchant's country is one of these: \"BD\", "
                    "then hold it for the analysts as a social engineering scam, and keep checking the rest."
                ),
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "text": (
                    "Decline it as card testing and freeze the account when both "
                    "the number of earlier card payments of the same card whose amount is at most 100 in the 10 minutes before this event is 3 or more "
                    "and the amount is more than 5000. Once that matches, don't check any further rules."
                ),
            },
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "text": "If the risk score is more than 50, then decline it as mule activity, and don't check any further rules.",
            },
        ],
    }

    cs = compile_ruleset(ruleset_dict)
    # R-A comes before R-B on tie priority 10
    enabled_ids = [r.id for r in cs.rules if r.enabled]
    assert enabled_ids == ["R-A", "R-B"]

    # Disabled rule's facts are not extracted
    refs = extract_referenced_facts(cs)
    assert refs == ["f.small_card_10m"]

    event = {"memo": "URGENT transfer", "amount": 6000, "merchant": {"country": "US"}}
    decision, reasons, matched, freeze = evaluate_ruleset(cs, event, {"f.small_card_10m": 3})
    assert decision == "DECLINE"
    assert reasons == ["CARD_TESTING"]
    assert matched == ["R-A"]
    assert freeze is True


def test_compile_empty_lists_and_unknown_fact() -> None:
    ruleset_dict = {
        "version": "R-EMPTY",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 1,
                "enabled": True,
                "text": "If all of an empty list of conditions are met, which is always true, then hold it for the analysts with no fraud reason, and keep checking the rest.",
            },
            {
                "id": "R-2",
                "priority": 2,
                "enabled": True,
                "text": "If the risk score is 50 or more, then decline it as mule activity, and don't check any further rules.",
            },
        ],
    }
    cs = compile_ruleset(ruleset_dict)
    decision, reasons, matched, freeze = evaluate_ruleset(cs, {}, {})
    assert decision == "HOLD"
    assert reasons == ["NONE"]
    assert matched == ["R-1"]
    assert freeze is False
