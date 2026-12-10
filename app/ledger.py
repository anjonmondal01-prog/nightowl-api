"""Bank ledger, decision pipeline (§10), holds, freezes, and analyst verdicts."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.feature_engine import compute_facts
from app.models import (
    ACK_BODY,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    CompiledRuleset,
    HistoryEntry,
    HoldRecord,
)
from app.rule_engine import evaluate_ruleset, extract_referenced_facts


def _format_fact_val(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


class NightLedger:
    """Isolated per-night state for balances, holds, freezes, ruleset, and history."""

    def __init__(
        self,
        accounts: list[dict[str, Any]],
        hold_capacity_per_hour: int,
        ruleset: CompiledRuleset,
    ) -> None:
        self.balances: dict[str, int] = {
            acc["account_id"]: int(acc["balance"]) for acc in accounts
        }
        self.known_accounts: set[str] = set(self.balances.keys())
        self.frozen_accounts: set[str] = set()
        self.hold_capacity_per_hour = hold_capacity_per_hour
        self.holds_by_hour: dict[tuple[date, int], int] = {}
        self.open_holds: dict[int, HoldRecord] = {}
        self.confirmed_fraud_payees: set[str] = set()
        self.history: list[HistoryEntry] = []
        self.event_by_seq: dict[int, dict[str, Any]] = {}
        self.ruleset = ruleset

    def process_event(self, event: dict[str, Any], ts: datetime) -> dict[str, Any]:
        """Process a valid, in-order, non-duplicate event and return its HTTP 200 body."""
        seq = int(event["seq"])
        ev_type = event["type"]

        # Record in event lookup (for future ANALYST_VERDICT)
        self.event_by_seq[seq] = event

        # Non-money events
        if ev_type not in MONEY_IN_TYPES and ev_type not in MONEY_OUT_TYPES:
            if ev_type == "ANALYST_VERDICT":
                self._apply_analyst_verdict(int(event["ref_seq"]), event["verdict"])
            self.history.append(HistoryEntry(seq=seq, ts=ts, event=event))
            return dict(ACK_BODY)

        account_id = event["account_id"]
        amount = int(event["amount"])

        # Step 1: Money coming in (always credited, even into a frozen account)
        if ev_type in MONEY_IN_TYPES:
            self.balances[account_id] += amount
            balance_after = self.balances[account_id]
            self.history.append(HistoryEntry(seq=seq, ts=ts, event=event))
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": balance_after,
                "explanation": f"APPROVE {ev_type} of {amount} credited to {account_id}.",
            }

        # Step 2: Frozen account
        if account_id in self.frozen_accounts:
            balance_after = self.balances[account_id]
            self.history.append(HistoryEntry(seq=seq, ts=ts, event=event))
            return {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": balance_after,
                "explanation": f"DECLINE {ev_type}: account {account_id} is frozen (ACCOUNT_FROZEN).",
            }

        # Step 3: Funds check
        avail = self.balances[account_id]
        if avail < amount:
            self.history.append(HistoryEntry(seq=seq, ts=ts, event=event))
            return {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": avail,
                "explanation": f"DECLINE {ev_type}: available balance {avail} < amount {amount} (INSUFFICIENT_FUNDS).",
            }

        # Step 4: Rule engine
        fact_names = extract_referenced_facts(self.ruleset)
        facts = compute_facts(
            fact_names=fact_names,
            event=event,
            ts=ts,
            history=self.history,
            available_balance=avail,
            confirmed_fraud_payees=self.confirmed_fraud_payees,
        )
        decision, reason_codes, matched_rules, should_freeze = evaluate_ruleset(
            self.ruleset, event, facts
        )

        # Step 5: Hold capacity
        if decision == "HOLD":
            hour_key = (ts.date(), ts.hour)
            used = self.holds_by_hour.get(hour_key, 0)
            if used >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_by_hour[hour_key] = used + 1

        # Step 6: Freeze
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and should_freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            self.frozen_accounts.add(account_id)

        # Step 7: Apply money effect and store
        if decision == "APPROVE":
            self.balances[account_id] -= amount
            if ev_type == "TRANSFER" and event.get("rail") == "INTERNAL":
                cp_acc = event["counterparty"]["account_id"]
                self.balances[cp_acc] += amount
        elif decision == "HOLD":
            self.balances[account_id] -= amount
            self.open_holds[seq] = HoldRecord(
                seq=seq,
                account_id=account_id,
                amount=amount,
                event_type=ev_type,
                rail=event.get("rail"),
                counterparty_account_id=event.get("counterparty", {}).get("account_id")
                if ev_type == "TRANSFER"
                else None,
                status="OPEN",
            )

        balance_after = self.balances[account_id]
        self.history.append(HistoryEntry(seq=seq, ts=ts, event=event))

        facts_str = ", ".join(f"{k}={_format_fact_val(v)}" for k, v in facts.items())
        rules_str = ", ".join(matched_rules) if matched_rules else "default"
        reasons_str = ", ".join(reason_codes)
        explanation = f"{decision} by {rules_str} ({reasons_str})" + (
            f"; facts: {facts_str}." if facts_str else "."
        )

        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": balance_after,
            "facts": facts,
            "explanation": explanation,
        }

    def _apply_analyst_verdict(self, ref_seq: int, verdict: str) -> None:
        ref_event = self.event_by_seq.get(ref_seq)
        if ref_event is not None and ref_event.get("type") == "TRANSFER" and verdict == "FRAUD":
            cp_acc = ref_event["counterparty"]["account_id"]
            self.confirmed_fraud_payees.add(cp_acc)

        hold = self.open_holds.get(ref_seq)
        if hold is None or hold.status != "OPEN":
            return

        if verdict == "FRAUD":
            self.balances[hold.account_id] += hold.amount
            hold.status = "RESOLVED_FRAUD"
        elif verdict == "LEGIT":
            hold.status = "RESOLVED_LEGIT"
            if (
                hold.event_type == "TRANSFER"
                and hold.rail == "INTERNAL"
                and hold.counterparty_account_id is not None
            ):
                self.balances[hold.counterparty_account_id] += hold.amount
