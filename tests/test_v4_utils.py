"""v4 utility helpers."""

from __future__ import annotations

import datetime as dt

from home_fleet_monitor.utils import humanize_seconds, utc_now_iso, utc_now_ts


def test_utc_now_iso_has_a_z_suffix_and_no_microseconds():
    text = utc_now_iso()
    assert text.endswith("Z")
    assert "." not in text
    dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")


def test_utc_now_ts_is_a_recent_epoch():
    now = dt.datetime.now(tz=dt.timezone.utc).timestamp()
    assert abs(utc_now_ts() - now) < 5


def test_humanize_seconds():
    assert humanize_seconds(None) == "—"
    assert humanize_seconds(-1) == "—"
    assert humanize_seconds(0) == "00:00:00"
    assert humanize_seconds(3661) == "01:01:01"
    assert humanize_seconds(90061) == "1d 01:01:01"
