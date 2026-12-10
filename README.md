# Night Watch — Real-Time Fraud Rule Engine API

Production-oriented FastAPI implementation of **Night Watch**, the real-time fraud rule engine for Byte City Bank (RUET CSE Fest 2K27 — BYTE CITY AI Hackathon, Mission 01).

## Architecture Overview

```
app/
├── main.py             # FastAPI app, GET /health, POST /decide, JSON & error handling
├── config.py           # Environment configuration & logging
├── models.py           # Domain constants, AST models, Hold/History/Response dataclasses
├── validator.py        # Strict envelope, type, enum, timestamp, and account validation (400)
├── rule_compiler.py    # Deterministic natural-language -> AST compiler (Rule Language §1.7 & §2)
├── rule_engine.py      # Priority-sorted evaluator, strict JSON typing, NFC substring matching
├── feature_engine.py   # 8 built-in facts + 39 windowed historical features
├── ledger.py           # 7-step decision pipeline, balances, holds, capacity, freezes, verdicts
└── session_manager.py  # Per-session async isolation, OOO sequencing, gap timeout, idempotency
```

### Key Design Decisions
- **Deterministic NL Rule Compiler**: Compiles spoken English rules (`Rule Language §1.7`) directly to ASTs in sub-millisecond time without external LLM network latency, guaranteeing `< 8s` per-request SLA even under burst load.
- **Per-Session Ordering & Gap Timeout**: Uses per-session `asyncio.Condition` queues so out-of-order events (`seq > next_expected_seq`) wait up to `config.gap_timeout_ms` (1500 ms) before skipping missing sequences (`409 STALE_SEQ` on late arrival).
- **Idempotency**: Every processed `seq` stores its exact HTTP status, JSON body, and original payload; duplicate deliveries return the exact original response even after `RULES_UPDATE`, while conflicting payloads return `409 PAYLOAD_MISMATCH`.
- **In-Memory Isolated State**: Each `session_id` has an isolated `NightLedger` instance, matching the specification requirement that nights are completely isolated and nothing carries over between nights.

## Local Setup & Running

### Prerequisites
- Python 3.11+ (tested on Python 3.14.8)

### Installation
```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

### Start the Server
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### Docker Deployment
```bash
docker compose up --build -d
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `APP_HOST` | `0.0.0.0` | Bind host |
| `APP_PORT` | `8000` | Bind port |
| `LOG_LEVEL` | `INFO` | Logging level |
| `DEFAULT_GAP_TIMEOUT_MS` | `1500` | Fallback gap timeout if needed |

## API Documentation

### `GET /health`
Returns `200 OK`:
```json
{"status": "ok"}
```

### `POST /decide`
Accepts any of the 15 event types (`SESSION_START`, `SESSION_END`, `RULES_UPDATE`, `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`, `SALARY_CREDIT`, `REMITTANCE_IN`, `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`).

#### Example Response (Money-Out Event)
```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  },
  "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
}
```

#### Error Responses
- `400`: `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`
- `409`: `PAYLOAD_MISMATCH`, `STALE_SEQ`
- `422`: `COMPILATION_FAILED`

## Running Tests
```bash
python -m pytest -v
```
All 11 test suites (`test_night0.py`, `test_validator.py`, `test_rule_compiler_and_engine.py`, `test_features_and_ledger.py`, `test_ooo_concurrency.py`) verify exact Night 0 parity, validation errors, NL rule compilation, strict typing, feature computation, bank ledger mechanics, out-of-order gap timeouts, idempotency, and rush-hour concurrency.
