"""Per-session state management, out-of-order sequencing, gap timeouts, and idempotency."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from app.ledger import NightLedger
from app.models import ACK_BODY, ApiError, CompiledRuleset, StoredResponse
from app.rule_compiler import compile_ruleset
from app.validator import validate_session_accounts


class SessionContext:
    """Isolated async context for a single simulated night (session_id)."""

    def __init__(self, gap_timeout_ms: int, ledger: NightLedger) -> None:
        self.gap_timeout_ms = gap_timeout_ms
        self.ledger = ledger
        self.cond = asyncio.Condition()
        self.next_expected_seq: int = 1
        self.stored_responses: dict[int, StoredResponse] = {}
        self.pending_payloads: dict[int, dict[str, Any]] = {}
        self.gap_deadlines: dict[int, float] = {}


class SessionManager:
    """Manages all active night sessions concurrently."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionContext] = {}
        self._global_lock = asyncio.Lock()

    async def handle_event(self, event: dict[str, Any], ts: datetime) -> tuple[int, dict[str, Any]]:
        session_id: str = event["session_id"]
        seq: int = int(event["seq"])
        ev_type: str = event["type"]

        if ev_type == "SESSION_START":
            return await self._handle_session_start(session_id, seq, event, ts)

        async with self._global_lock:
            ctx = self._sessions.get(session_id)

        if ctx is None:
            raise ApiError(400, "UNKNOWN_SESSION")

        validate_session_accounts(event, ctx.ledger.known_accounts)

        async with ctx.cond:
            # 1. Duplicate check
            if seq in ctx.stored_responses:
                stored = ctx.stored_responses[seq]
                if stored.payload == event:
                    return stored.status_code, stored.body
                raise ApiError(409, "PAYLOAD_MISMATCH")

            # 2. Stale seq check (skipped after gap timeout)
            if seq < ctx.next_expected_seq:
                raise ApiError(409, "STALE_SEQ")

            # 3. Concurrent duplicate for same pending seq
            if seq in ctx.pending_payloads:
                if ctx.pending_payloads[seq] != event:
                    raise ApiError(409, "PAYLOAD_MISMATCH")
                while seq not in ctx.stored_responses:
                    await ctx.cond.wait()
                stored = ctx.stored_responses[seq]
                return stored.status_code, stored.body

            # 4. Register as pending and wait for turn
            ctx.pending_payloads[seq] = event
            loop = asyncio.get_running_loop()

            try:
                while seq > ctx.next_expected_seq:
                    now = loop.time()
                    missing = ctx.next_expected_seq
                    if missing not in ctx.pending_payloads and missing not in ctx.gap_deadlines:
                        ctx.gap_deadlines[missing] = now + (ctx.gap_timeout_ms / 1000.0)

                    # Also record deadlines for any other missing seqs < seq
                    for m in range(ctx.next_expected_seq, seq):
                        if m not in ctx.pending_payloads and m not in ctx.gap_deadlines:
                            ctx.gap_deadlines[m] = now + (ctx.gap_timeout_ms / 1000.0)

                    deadline = ctx.gap_deadlines.get(missing)
                    if deadline is None:
                        await ctx.cond.wait()
                    else:
                        remaining = deadline - now
                        if remaining <= 0:
                            ctx.gap_deadlines.pop(missing, None)
                            ctx.next_expected_seq += 1
                            ctx.cond.notify_all()
                        else:
                            try:
                                await asyncio.wait_for(ctx.cond.wait(), timeout=remaining)
                            except asyncio.TimeoutError:
                                pass

                # Now seq == ctx.next_expected_seq
                status_code, body = self._execute_in_order(ctx, event, ts)
                ctx.stored_responses[seq] = StoredResponse(
                    status_code=status_code,
                    body=body,
                    payload=event,
                )
                ctx.gap_deadlines.pop(seq, None)
                ctx.next_expected_seq += 1
                ctx.cond.notify_all()
                return status_code, body
            finally:
                ctx.pending_payloads.pop(seq, None)

    async def _handle_session_start(
        self,
        session_id: str,
        seq: int,
        event: dict[str, Any],
        ts: datetime,
    ) -> tuple[int, dict[str, Any]]:
        async with self._global_lock:
            existing = self._sessions.get(session_id)
            if existing is not None:
                if seq in existing.stored_responses:
                    stored = existing.stored_responses[seq]
                    if stored.payload == event:
                        return stored.status_code, stored.body
                    raise ApiError(409, "PAYLOAD_MISMATCH")
                raise ApiError(409, "PAYLOAD_MISMATCH")

            cfg = event["config"]
            rules_dict = cfg["rules"]
            compilation_failed = False
            try:
                ruleset = compile_ruleset(rules_dict)
            except ApiError:
                compilation_failed = True
                default_obj = rules_dict.get("default", {}) if isinstance(rules_dict, dict) else {}
                ruleset = CompiledRuleset(
                    version=str(rules_dict.get("version", "")) if isinstance(rules_dict, dict) else "",
                    default_decision=str(default_obj.get("decision", "APPROVE")),
                    default_reason=str(default_obj.get("reason", "NONE")),
                    rules=[],
                )

            ledger = NightLedger(
                accounts=cfg["accounts"],
                hold_capacity_per_hour=int(cfg["hold_capacity_per_hour"]),
                ruleset=ruleset,
            )
            ctx = SessionContext(gap_timeout_ms=int(cfg["gap_timeout_ms"]), ledger=ledger)

            if compilation_failed:
                status_code = 422
                body: dict[str, Any] = {"error": "COMPILATION_FAILED"}
            else:
                status_code = 200
                body = ledger.process_event(event, ts)

            ctx.stored_responses[seq] = StoredResponse(
                status_code=status_code,
                body=body,
                payload=event,
            )
            ctx.next_expected_seq = seq + 1
            self._sessions[session_id] = ctx
            return status_code, body

    def _execute_in_order(
        self,
        ctx: SessionContext,
        event: dict[str, Any],
        ts: datetime,
    ) -> tuple[int, dict[str, Any]]:
        if event["type"] == "RULES_UPDATE":
            try:
                new_ruleset = compile_ruleset(event["rules"])
            except ApiError:
                return 422, {"error": "COMPILATION_FAILED"}
            ctx.ledger.ruleset = new_ruleset
            body = ctx.ledger.process_event(event, ts)
            return 200, body

        body = ctx.ledger.process_event(event, ts)
        return 200, body
