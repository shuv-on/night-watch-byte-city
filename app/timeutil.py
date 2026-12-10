"""Timestamp parsing and Dhaka (UTC+6) helpers.

All timestamps in the contest wire format are ``YYYY-MM-DDTHH:MM:SS+06:00``
and denote Dhaka wall-clock time.  We store them as epoch seconds (UTC) and
also derive the Dhaka calendar date / hour for bucketing.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DHAKA = timezone(timedelta(hours=6))


def is_int(x) -> bool:
    """Strict integer test: ``bool`` is a subclass of ``int`` in Python."""
    return isinstance(x, int) and not isinstance(x, bool)


def parse_ts(value) -> datetime | None:
    """Parse a wire timestamp into an aware UTC datetime, or ``None``."""
    if not isinstance(value, str) or not TS_RE.match(value):
        return None
    try:
        naive = datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return naive.replace(tzinfo=DHAKA).astimezone(timezone.utc)


def ts_epoch(value) -> int | None:
    """Parse a wire timestamp into epoch seconds (UTC)."""
    dt = parse_ts(value)
    return None if dt is None else int(dt.timestamp())


def parse_date(value) -> date | None:
    """Parse a ``YYYY-MM-DD`` calendar date, or ``None``."""
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def dhaka_date(epoch: int) -> date:
    """The Dhaka calendar date of an epoch-second timestamp."""
    return datetime.fromtimestamp(epoch, DHAKA).date()


def dhaka_hour(epoch: int) -> int:
    """The Dhaka hour (0-23) of an epoch-second timestamp."""
    return datetime.fromtimestamp(epoch, DHAKA).hour


def dhaka_hour_key(epoch: int) -> tuple[date, int]:
    """Hold-capacity bucket key: ``(Dhaka date, Dhaka hour)``.

    Section 13 / A7 of the spec.
    """
    return (dhaka_date(epoch), dhaka_hour(epoch))
