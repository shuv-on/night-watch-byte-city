"""Per-session state, the ordering buffer, the gap timer and ``pump()``.

Implements spec sections 5 and 6.  The important invariants:

* processing is strictly in ``seq`` order, one event at a time per session;
* a duplicate of a *pending* (buffered) seq waits on the **same** future;
* the gap timer gives up only the missing slots below the **smallest buffered**
  seq (never a buffered seq);
* invalid (400) events never enter the buffer and never consume a seq.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from .timeutil import ts_epoch

#: Fields of the wire format that are not part of the payload identity
#: (spec 13 / A6).  ``received_at`` is always excluded.
IGNORED_PAYLOAD_FIELDS = {"received_at"}


def payload_key(event: dict) -> str:
    """Canonical payload identity of an event.

    ``received_at`` is removed and the remaining dict is dumped with sorted
    keys, so a resend with a different ``received_at`` is still a duplicate.
    """
    trimmed = {k: v for k, v in event.items() if k not in IGNORED_PAYLOAD_FIELDS}
    return json.dumps(trimmed, sort_keys=True, separators=(",", ":"), default=str)


@dataclass
class Stored:
    """A processed event: its response and its payload identity."""

    status: int
    body: dict
    key: str


@dataclass
class Pending:
    """A buffered, not-yet-processed event."""

    event: dict
    key: str
    future: asyncio.Future
    compile_task: asyncio.Task | None = None
    compiled: dict | None = None
    compile_error: str | None = None


@dataclass
class Hold:
    """An open or resolved hold created by a HOLD decision."""

    account: str
    amount: int
    status: str  # open | released | captured
    rail: str | None = None
    cp_account: str | None = None


@dataclass
class Session:
    """All state of one simulated banking night."""

    session_id: str
    config: dict = field(default_factory=dict)
    accounts: dict[str, int] = field(default_factory=dict)
    frozen: set[str] = field(default_factory=set)
    ruleset: dict | None = None
    ruleset_ok: bool = True
    compiled_ruleset: dict | None = None
    history: list[dict] = field(default_factory=list)
    stored: dict[int, Stored] = field(default_factory=dict)
    pending: dict[int, Pending] = field(default_factory=dict)
    next_seq: int = 1
    holds: dict[int, Hold] = field(default_factory=dict)
    hold_used: dict[tuple, int] = field(default_factory=dict)
    fraud_payees: set[str] = field(default_factory=set)
    beneficiary_adds: list[tuple[str, str, int]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    gap_armed_for: int | None = None
    gap_handle: asyncio.TimerHandle | None = None

    # -- config helpers -----------------------------------------------------

    @property
    def gap_timeout_ms(self) -> int:
        value = self.config.get("gap_timeout_ms")
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else 1500

    @property
    def hold_capacity_per_hour(self) -> int:
        value = self.config.get("hold_capacity_per_hour")
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0

    # -- history ------------------------------------------------------------

    def append_history(self, event: dict, epoch: int) -> None:
        """Append a processed event to the history (spec 5, HISTORY RULE).

        Every valid, non-duplicate processed event goes in -- money events and
        non-money events alike, whatever the decision was.
        """
        record = dict(event)
        record["_epoch"] = epoch
        record["_seq"] = event.get("seq")
        self.history.append(record)

    def event_by_seq(self, seq: int) -> dict | None:
        """The history record of a processed event, if any."""
        for record in self.history:
            if record.get("_seq") == seq:
                return record
        return None


class SessionRegistry:
    """The global registry of sessions.

    The only module-level mutable state in the service (besides the rule
    compile cache).  Sessions are fully isolated from each other.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def create(self, session_id: str) -> Session:
        session = Session(session_id=session_id)
        self._sessions[session_id] = session
        return session

    def discard(self, session_id: str) -> None:
        """Remove a session (used when its SESSION_START fails validation)."""
        self._sessions.pop(session_id, None)

    def __contains__(self, session_id: object) -> bool:
        return session_id in self._sessions

    def __len__(self) -> int:
        return len(self._sessions)

    def clear(self) -> None:
        self._sessions.clear()


#: The process-wide registry.
sessions = SessionRegistry()


def event_epoch(event: dict) -> int:
    """Epoch seconds of an event's ``ts``."""
    epoch = ts_epoch(event.get("ts"))
    return epoch if epoch is not None else 0
