"""Replaceable clock so SLA tests can use a shortened/fast-forwarded test clock (FR-11)."""
from datetime import datetime, timedelta

_offset = timedelta(0)


def now() -> datetime:
    return datetime.now().replace(microsecond=0) + _offset


def advance(seconds: float) -> None:
    global _offset
    _offset += timedelta(seconds=seconds)


def reset() -> None:
    global _offset
    _offset = timedelta(0)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat()
