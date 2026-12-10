"""FastAPI application entrypoint for Night Watch."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import configure_logging
from app.models import ApiError
from app.session_manager import SessionManager
from app.validator import validate_event_structure

configure_logging()
logger = logging.getLogger("night_watch")

app = FastAPI(
    title="Night Watch Fraud Rule Engine",
    version="1.0.0",
    description="Real-time fraud rule engine for Byte City Bank (RUET CSE Fest 2K27).",
)

session_manager = SessionManager()


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Process a single event and return the synchronous decision."""
    try:
        raw_body = await request.body()
        try:
            payload: Any = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise ApiError(400, "MALFORMED_JSON") from exc

        if not isinstance(payload, dict):
            raise ApiError(400, "MALFORMED_JSON")

        ts = validate_event_structure(payload)
        status_code, body = await session_manager.handle_event(payload, ts)
        return JSONResponse(status_code=status_code, content=body)

    except ApiError as err:
        return JSONResponse(status_code=err.status_code, content={"error": err.error_code})
    except Exception:
        logger.exception("Unhandled error in /decide")
        return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})
