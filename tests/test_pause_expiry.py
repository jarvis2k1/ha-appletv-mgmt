"""v0.26.0 — a pause never outlives the household day it was set in.

Live: paused 23→29 Nov and again 30 Nov 20:54 → 5 Dec 09:01. Usage was counted
throughout but nothing was enforced. Rule: once the day rollover (05:00) has
passed since the pause was set, the room goes back to "enforced".
"""
from __future__ import annotations

import asyncio
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from tests.test_native_tv import _Coord, _make_native_profile, coord_mod

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "appletv_mgmt_schedule_pause",
    Path(__file__).resolve().parent.parent / "custom_components" / "appletv_mgmt" / "schedule.py",
)
schedule = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(schedule)

UTC = timezone.utc
DAY_START = datetime(2026, 12, 5, 5, 0, tzinfo=UTC)


def test_pause_set_before_the_day_started_has_expired():
    assert schedule.pause_has_expired(
        paused_since=DAY_START - timedelta(hours=8), day_start_utc=DAY_START)


def test_pause_set_today_still_holds():
    assert not schedule.pause_has_expired(
        paused_since=DAY_START + timedelta(hours=1), day_start_utc=DAY_START)


def test_pause_of_unknown_age_fails_toward_enforcement():
    assert schedule.pause_has_expired(paused_since=None, day_start_utc=DAY_START)


# ---------------------------------------------------------------------------
# coordinator wiring
# ---------------------------------------------------------------------------

def _row(at, detail, action="mode_changed"):
    return types.SimpleNamespace(action=action, detail=detail, at=at)


def _coord(mode, rows, *, now):
    p = _make_native_profile(day_rollover_hour=0)  # stub dt: as_local is identity
    p.mode = mode
    p.enforcement_enabled = mode == "enforced"
    c = _Coord(p, states={})
    c._store.actions_for_profile = MagicMock(return_value=list(rows))  # newest first
    c._store.get_profile = MagicMock(return_value=p)
    c._store.upsert_profile = MagicMock()
    c._end_pause_after_rollover = types.MethodType(
        coord_mod.AppleTVMgmtCoordinator._end_pause_after_rollover, c)
    return c, p


NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)          # day began 00:00 (rollover 0)


def test_week_old_pause_is_lifted_and_audited(monkeypatch):
    audit = MagicMock()
    monkeypatch.setattr(
        __import__("sys").modules["custom_components.appletv_mgmt.audit"],
        "record_admin_action", audit, raising=False)
    c, p = _coord("paused", [_row(NOW - timedelta(days=4), "enforced → paused")], now=NOW)
    asyncio.run(c._end_pause_after_rollover(NOW))
    assert p.mode == "enforced" and p.enforcement_enabled is True
    c._store.async_save.assert_awaited()
    assert audit.call_args.kwargs["detail"].startswith("paused → enforced")
    assert audit.call_args.kwargs["actor"] == "system"


def test_pause_set_this_morning_holds():
    c, p = _coord("paused", [_row(NOW - timedelta(hours=1), "enforced → paused")], now=NOW)
    asyncio.run(c._end_pause_after_rollover(NOW))
    assert p.mode == "paused"


def test_pause_whose_row_is_not_written_yet_holds():
    """The newest mode change is the one BEFORE this pause (the save await
    sits between setting the mode and writing its row): leave it alone."""
    rows = [_row(NOW - timedelta(days=1), "paused → enforced"),
            _row(NOW - timedelta(days=6), "enforced → paused")]
    c, p = _coord("paused", rows, now=NOW)
    asyncio.run(c._end_pause_after_rollover(NOW))
    assert p.mode == "paused"


def test_other_rows_between_do_not_matter():
    rows = [_row(NOW - timedelta(hours=2), "+15 min", action="extension"),
            _row(NOW - timedelta(days=2), "enforced → paused")]
    c, p = _coord("paused", rows, now=NOW)
    asyncio.run(c._end_pause_after_rollover(NOW))
    assert p.mode == "enforced"


def test_enforced_is_left_alone():
    for mode in ("enforced",):
        c, p = _coord(mode, [_row(NOW - timedelta(days=9), "enforced → paused")], now=NOW)
        asyncio.run(c._end_pause_after_rollover(NOW))
        assert p.mode == mode


def test_monitor_only_set_yesterday_is_also_lifted():
    """v0.27.0 — live 19-21 Dec: paused → monitor_only ran 41 h unenforced."""
    rows = [_row(NOW - timedelta(days=2), "paused → monitor_only"),
            _row(NOW - timedelta(days=2), "enforced → paused")]
    c, p = _coord("monitor_only", rows, now=NOW)
    asyncio.run(c._end_pause_after_rollover(NOW))
    assert p.mode == "enforced"


def test_monitor_only_set_today_holds():
    c, p = _coord("monitor_only", [_row(NOW - timedelta(hours=1), "enforced → monitor_only")], now=NOW)
    asyncio.run(c._end_pause_after_rollover(NOW))
    assert p.mode == "monitor_only"
