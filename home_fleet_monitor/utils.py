"""Small local helpers shared by the v4 package."""

from __future__ import annotations

import datetime as _dt


def json_object(value: object) -> dict:
    """Return a JSON object body, or an empty dict for any other JSON value.

    Endpoints read named fields out of the request body. A JSON array, string or
    number must behave like an absent body, so the field checks answer 400
    instead of raising ``AttributeError`` and turning a bad request into a 500.
    """
    return value if isinstance(value, dict) else {}


def utc_now_iso() -> str:
    """UTC timestamp with a trailing ``Z`` (stdlib only, Python 3.10 safe)."""
    return (_dt.datetime.now(tz=_dt.timezone.utc)
            .replace(microsecond=0).isoformat().replace("+00:00", "Z"))


def utc_now_ts() -> float:
    return _dt.datetime.now(tz=_dt.timezone.utc).timestamp()


def humanize_seconds(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
