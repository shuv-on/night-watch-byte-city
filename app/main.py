"""FastAPI routes, raw-body parsing and the ordering gate.

Endpoints:

- ``GET /health``  -> 200 ``{"status": "ok"}``
- ``POST /decide`` -> one event in, one response out

``/decide`` deliberately does **not** use a pydantic request model: FastAPI
would answer 422 with its own error shape.  The raw body is parsed and
validated by hand so every error uses the contest's error codes.

Swagger UI still shows a Request body field for it: the OpenAPI document is
built by ``custom_openapi`` and the schema from ``app/schema.py`` is attached
to the operation.  That schema documents the contract only -- it never
validates, so the hand-written validation stays the authority.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse

from . import compiler
from .env import load_env
from .pipeline import process_event
from .responses import ack, error
from .schema import EVENT_SCHEMA, REQUEST_BODY_EXAMPLES
from .session import Pending, Session, event_epoch, payload_key, sessions
from .timeutil import ts_epoch
from .validation import (
    UNKNOWN_SESSION,
    ValidationError,
    validate_accounts,
    validate_envelope,
    validate_type_fields,
)

# A local .env file fills in anything not already in the environment.
load_env()

logger = logging.getLogger("nightwatch")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Install the mock rule table and pre-warm the LLM client.

    The warm-up runs in the background so ``/health`` answers immediately.
    """
    if compiler.compiler_mode() == "mock":
        from . import mockdata

        mockdata.install()

    async def warm() -> None:
        try:
            if compiler.compiler_mode() != "mock":
                await compiler._llm_compile("approve it")
        except Exception:  # noqa: BLE001
            pass

    task = asyncio.create_task(warm())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


app = FastAPI(title="Night Watch", version="2.0.0", lifespan=lifespan)


def custom_openapi() -> dict:
    """Build the OpenAPI document, with the ``/decide`` body schema added.

    ``/decide`` parses the raw request body by hand so that every error uses
    the contest's error codes instead of FastAPI's 422.  A consequence is
    that FastAPI cannot infer a request-body schema for it, and Swagger UI
    would show no body field at all.

    The schema is therefore attached to the generated document here.  It is
    documentation only -- ``app/validation.py`` remains the authority on what
    is valid.
    """
    if app.openapi_schema:
        return app.openapi_schema

    schema = get_openapi(
        title="Night Watch",
        version=app.version,
        description=(
            "Night Watch -- a real-time banking fraud rule engine.\n\n"
            "Every event is validated by hand, so errors use the contest's "
            "error codes (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, "
            "`UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`, "
            "`PAYLOAD_MISMATCH`, `STALE_SEQ`) rather than FastAPI's own 422."
        ),
        routes=app.routes,
    )

    operation = schema.get("paths", {}).get("/decide", {}).get("post")
    if operation is not None:
        operation["requestBody"] = {
            "required": True,
            "description": (
                "One event. Send `Content-Type: application/json`.\n\n"
                "The envelope (`session_id`, `seq`, `type`, `ts`, `received_at`) "
                "is always required. Each `type` adds its own fields -- a "
                "`SESSION_START` carries a `config` block, a `TRANSFER` carries "
                "`customer`, `account_id`, `amount`, `rail`, `device_id`, `geo` "
                "and `counterparty`.\n\n"
                "**The four examples below are one night, in order.** Send the "
                "`SESSION_START` first (seq 1) -- it opens the session and "
                "answers `ACK`. Then the `TRANSFER` (seq 2), the `LOGIN` "
                "(seq 3) and the `SIM_SWAP` (seq 4) follow it, and each one "
                "answers. Sending any of them before the `SESSION_START` "
                "answers `UNKNOWN_SESSION`, which is what the spec asks for."
            ),
            "content": {
                "application/json": {
                    "schema": EVENT_SCHEMA,
                    "examples": REQUEST_BODY_EXAMPLES,
                }
            },
        }
        operation["responses"] = {
            "200": {
                "description": "The decision.",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/DecideResponse"}}},
            },
            "400": {
                "description": "The event was rejected.",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
            },
            "409": {
                "description": "A payload mismatch, or the seq has been passed.",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
            },
            "422": {
                "description": "The ruleset could not be compiled.",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
            },
        }

    schema.setdefault("components", {}).setdefault("schemas", {}).update(
        {
            "DecideResponse": {
                "type": "object",
                "title": "DecideResponse",
                "properties": {
                    "decision": {"type": "string", "enum": ["ACK", "APPROVE", "HOLD", "DECLINE"]},
                    "reason_codes": {"type": "array", "items": {"type": "string"}},
                    "matched_rules": {"type": "array", "items": {"type": "string"}},
                    "actions": {"type": "array", "items": {"type": "object"}},
                    "balance_after": {"type": "integer"},
                    "explanation": {"type": "string"},
                    "facts": {"type": "object"},
                },
                "required": ["decision", "reason_codes", "matched_rules", "actions"],
            },
            "ErrorResponse": {
                "type": "object",
                "title": "ErrorResponse",
                "properties": {"error": {"type": "string"}},
                "required": ["error"],
            },
        }
    )

    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi


# --- helpers ---------------------------------------------------------------


def _json_response(status: int, body: dict) -> JSONResponse:
    return JSONResponse(status_code=status, content=body)


def _session_accounts(session: Session) -> set[str]:
    return set(session.accounts.keys())


# --- routes ----------------------------------------------------------------


@app.get("/health")
async def health() -> JSONResponse:
    return _json_response(200, {"status": "ok"})


@app.post(
    "/decide",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"type": "object"},
                    "example": {
                        "session_id": "S-014",
                        "seq": 1,
                        "type": "SESSION_START",
                        "ts": "2026-12-10T22:30:00+06:00",
                        "received_at": "2026-12-10T22:30:00+06:00",
                        "config": {
                            "night_start": "2026-12-10T22:30:00+06:00",
                            "night_end": "2026-12-11T04:00:00+06:00",
                            "hold_capacity_per_hour": 5,
                            "gap_timeout_ms": 1500,
                            "accounts": [
                                {
                                    "account_id": "A-113",
                                    "customer_id": "C-113",
                                    "balance": 80000,
                                }
                            ],
                            "rules": {
                                "version": "R-1",
                                "default": {"decision": "APPROVE", "reason": "NONE"},
                                "rules": [],
                            },
                        },
                    },
                }
            },
        }
    },
)
async def decide(request: Request) -> JSONResponse:
    """Validate one event and answer it, honouring the seq ordering rules."""
    try:
        raw = await request.body()
    except Exception:  # noqa: BLE001
        return _json_response(400, error("MALFORMED_JSON"))

    try:
        event = json.loads(raw)
    except Exception:  # noqa: BLE001
        return _json_response(400, error("MALFORMED_JSON"))

    if not isinstance(event, dict):
        return _json_response(400, error("MALFORMED_JSON"))

    try:
        etype, seq = validate_envelope(event)
        validate_type_fields(event, etype)

        session_id = event["session_id"]
        session = sessions.get(session_id)

        if session is None:
            if etype != "SESSION_START":
                return _json_response(400, error(UNKNOWN_SESSION))
            # The session is created only once the event has fully validated,
            # so an invalid SESSION_START leaves no state behind.
            session = sessions.create(session_id)
            try:
                validate_accounts(event, etype, _session_accounts(session))
            except ValidationError:
                sessions.discard(session_id)
                raise
        else:
            validate_accounts(event, etype, _session_accounts(session))
    except ValidationError as exc:
        return _json_response(exc.status, error(exc.code))

    return await _submit(session, event, seq)


# --- the ordering gate (spec section 6) ------------------------------------


async def _submit(session: Session, event: dict, seq: int) -> JSONResponse:
    key = payload_key(event)

    # Already processed -> idempotent replay of the stored response.
    stored = session.stored.get(seq)
    if stored is not None:
        if stored.key == key:
            return _json_response(stored.status, stored.body)
        return _json_response(409, error("PAYLOAD_MISMATCH"))

    # Buffered but not yet processed -> wait on the same future.
    pending = session.pending.get(seq)
    if pending is not None:
        if pending.key != key:
            return _json_response(409, error("PAYLOAD_MISMATCH"))
        status, body = await asyncio.shield(pending.future)
        return _json_response(status, body)

    # The night already moved past this seq (it was given up).
    if seq < session.next_seq:
        return _json_response(409, error("STALE_SEQ"))

    loop = asyncio.get_running_loop()
    pending = Pending(event=event, key=key, future=loop.create_future())
    session.pending[seq] = pending

    # Start compiling as soon as the event arrives, not when its turn comes.
    if etype_compiles(event):
        ruleset = event["config"]["rules"] if event["type"] == "SESSION_START" else event["rules"]
        pending.compile_task = asyncio.create_task(_compile_and_store(session, pending, ruleset))

    await _pump(session)

    status, body = await asyncio.shield(pending.future)
    return _json_response(status, body)


def etype_compiles(event: dict) -> bool:
    return event.get("type") in ("SESSION_START", "RULES_UPDATE")


async def _compile_and_store(session: Session, pending: Pending, ruleset: dict) -> None:
    """Compile a ruleset and stash the result on the pending event."""
    try:
        result = await compiler.compile_ruleset(ruleset)
    except Exception as exc:  # noqa: BLE001
        logger.warning("compilation error: %s", exc)
        pending.compiled = None
        pending.compile_error = str(exc)
        return

    if not result.ok:
        pending.compiled = None
        pending.compile_error = result.error or "compilation failed"
        return

    pending.compiled = compiler.merge_ruleset(ruleset, result.rules)
    pending.compile_error = None


async def _pump(session: Session) -> None:
    """Process every consecutive ready seq, in order."""
    async with session.lock:
        while session.next_seq in session.pending:
            pending = session.pending.pop(session.next_seq)
            status, body = await _process_pending(session, pending)
            session.stored[pending.event["seq"]] = _stored(session, pending, status, body)
            session.next_seq += 1
            if not pending.future.done():
                pending.future.set_result((status, body))
        _arm_gap_timer(session)


def _stored(session: Session, pending: Pending, status: int, body: dict):
    from .session import Stored

    return Stored(status=status, body=body, key=pending.key)


async def _process_pending(session: Session, pending: Pending) -> tuple[int, dict]:
    """Process one pending event, awaiting its compile task if it has one."""
    event = pending.event
    etype = event["type"]

    if etype_compiles(event):
        if pending.compile_task is not None:
            try:
                await pending.compile_task
            except Exception as exc:  # noqa: BLE001
                logger.warning("compile task failed: %s", exc)
                pending.compiled = None
                pending.compile_error = str(exc)

        if pending.compiled is None:
            # A 422 takes the seq's turn and is stored; duplicates repeat it.
            if etype == "SESSION_START":
                # The night exists with config and accounts but no rules.
                session.ruleset = None
                session.ruleset_ok = False
                session.config = event.get("config") or {}
                session.accounts = {
                    account["account_id"]: account["balance"]
                    for account in session.config.get("accounts", [])
                    if isinstance(account, dict) and "account_id" in account
                }
                default = (session.config.get("rules") or {}).get("default") or {}
                session.ruleset = {
                    "version": (session.config.get("rules") or {}).get("version", ""),
                    "default": default,
                    "rules": [],
                }
            else:
                # A failed RULES_UPDATE keeps the previous ruleset live.
                pass
            session.append_history(event, event_epoch(event))
            return 422, error("COMPILATION_FAILED")

        session.compiled_ruleset = pending.compiled
        return process_event(session, event)

    return process_event(session, event)


def _arm_gap_timer(session: Session) -> None:
    """Arm the gap timer for the current ``next_seq`` if something is buffered."""
    if not session.pending:
        return
    if session.next_seq in session.pending:
        return
    if session.gap_armed_for == session.next_seq:
        return

    session.gap_armed_for = session.next_seq
    expected = session.next_seq
    delay = session.gap_timeout_ms / 1000.0

    async def on_gap() -> None:
        await _handle_gap(session, expected)

    try:
        session.gap_handle = asyncio.get_running_loop().call_later(delay, lambda: asyncio.create_task(on_gap()))
    except RuntimeError:
        pass


async def _handle_gap(session: Session, expected: int) -> None:
    """Give up the missing slots below the smallest buffered seq."""
    async with session.lock:
        if session.next_seq == expected and expected not in session.pending and session.pending:
            smallest = min(session.pending)
            session.next_seq = smallest
            session.gap_armed_for = None
        else:
            return
    await _pump(session)