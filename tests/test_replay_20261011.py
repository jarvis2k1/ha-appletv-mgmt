"""v0.24.0 — replay the real recorder trace of 2026-10-10/11 through the room
resolver, the open-event sync and the stale-session check.

Two leaks, both seen live:

  * Morning of 2026-10-11 — the TV sat on HDMI1 (the Apple TV) from 08:29:25
    to 11:47:26 local while pyatv reported `idle` with no app_id the whole
    time (an Apple TV game publishes no now-playing info). The resolver read
    that as the home screen and booked nothing: 3h18m of play, 0 min counted.
  * Evening of 2026-10-10 — the Samsung reported `off` for ~11 s about every
    20 min while plainly on. Each blip that hit a push-quiet Apple TV closed
    the open movie back at pyatv's last push (18-20 min lost a time), and the
    staleness gate then refused to reopen until the next push.

The fixture is the recorder's own rows for the three watched entities
(state + app_id/source only), so this is the production input, not a
synthetic one. Ticks every 30 s like COORDINATOR_TICK_SECONDS; state changes
re-resolve immediately like `_handle_state_change`. pyatv reloads are already
in the trace (the unavailable -> unknown -> idle flickers every ~10.5 min).
"""
from __future__ import annotations

import asyncio
import json
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.test_native_tv import (
    APPLE_TV,
    EXCL,
    SAMSUNG,
    XBOX_TRACKER,
    _Coord,
    _make_native_profile,
    _secondary_xbox,
    cat_mod,
    storage_mod,
)

FIXTURE = Path(__file__).parent / "fixtures" / "replay_20261011.json"
CEST = timezone(timedelta(hours=2))
TICK = timedelta(seconds=30)

TV_INPUT = cat_mod.TV_INPUT_BUNDLE_ID
NATIVE = cat_mod.NATIVE_TV_BUNDLE_ID
WATCHLIST = "com.apple.TVWatchList"


def _local(day, hh, mm, ss=0):
    return datetime(2026, 10, day, hh, mm, ss, tzinfo=CEST).astimezone(timezone.utc)


def _replay(
    start: datetime, end: datetime, *, phase_s: int = 0
) -> dict[str, float]:
    """Drive the coordinator through [start, end]; return minutes booked per
    bundle inside that window. `phase_s` shifts the 30 s tick grid: an 11 s
    Samsung blip is only seen by a tick that lands inside it, which is how
    production lost time last night (its ticks hit :02 of a :00-:11 blip)."""
    raw = json.loads(FIXTURE.read_text())
    changes = sorted(
        (datetime.fromtimestamp(ts, timezone.utc), eid, st, attrs)
        for eid, rows in raw.items()
        for ts, st, attrs in rows
    )

    profile = _make_native_profile(
        secondaries=[_secondary_xbox()],
        excluded=list(EXCL),
        tv_shutdown_target=SAMSUNG,
    )
    states: dict = {}
    c = _Coord(profile, states=states)
    store = storage_mod.AppleTVMgmtStore(MagicMock())
    store.async_save = AsyncMock(return_value=None)
    c._store = store
    c._fire_app_started = MagicMock()
    c._fire_app_ended = MagicMock()

    def apply(ts, eid, st, attrs):
        prev = states.get(eid)
        changed = ts if prev is None or prev.state != st else prev.last_changed
        states[eid] = types.SimpleNamespace(
            state=st, attributes=dict(attrs), last_updated=ts, last_changed=changed
        )

    async def resolve_and_sync(now):
        eff, sec = c._resolve_room_activity(now)
        await c._sync_open_event(effective=eff, from_secondary=sec, now=now)

    async def run():
        i = 0
        # Seed: everything recorded before the window is the starting state.
        while i < len(changes) and changes[i][0] <= start:
            apply(*changes[i])
            i += 1
        await resolve_and_sync(start)
        t = start + timedelta(seconds=phase_s)
        while t < end:
            nxt = t + TICK
            while i < len(changes) and changes[i][0] <= nxt:
                ts, eid, st, attrs = changes[i]
                apply(ts, eid, st, attrs)
                if eid in (APPLE_TV, SAMSUNG, XBOX_TRACKER):
                    await resolve_and_sync(ts)
                i += 1
            t = nxt
            await c._check_for_stale_session(now=t)
            await resolve_and_sync(t)

    asyncio.run(run())

    booked: dict[str, float] = {}
    for e in store._events:
        a = max(e.started_at, start)
        b = min(e.ended_at or end, end)
        if b > a:
            booked[e.bundle_id] = booked.get(e.bundle_id, 0.0) + (b - a).total_seconds() / 60
    return booked


def test_morning_apple_tv_game_on_hdmi1_is_booked():
    """08:29:25-11:47:26 on HDMI1 with pyatv `idle`/no app = ~198 min. Before
    v0.24.0 the whole stretch booked 0 min (only the 12 s of Live TV at the
    end was counted)."""
    booked = _replay(_local(11, 8, 20), _local(11, 11, 50))
    on_hdmi1 = (_local(11, 11, 47, 26) - _local(11, 8, 29, 25)).total_seconds() / 60
    # v0.27.0 — the TV was on WITHOUT a source from 08:25:38; that counts too.
    tv_on = (_local(11, 11, 47, 26) - _local(11, 8, 25, 38)).total_seconds() / 60
    assert booked.get(TV_INPUT, 0.0) >= on_hdmi1 - 3, booked
    # ...and never more than the TV was actually on that input.
    assert booked.get(TV_INPUT, 0.0) <= tv_on + 0.5, booked
    # The pyatv reload flicker must not have fragmented it into short pieces
    # that lose time, nor leaked into any other bucket.
    assert set(booked) <= {TV_INPUT, NATIVE}, booked
    assert booked.get(NATIVE, 0.0) < 1, booked


@pytest.mark.parametrize("phase_s", range(0, 30, 2))
def test_evening_movie_survives_samsung_off_blips(phase_s):
    """19:40-23:20 the Apple TV app was playing with the TV on HDMI1 except
    for ~11 s Samsung blips. Whatever second the ticks land on, the movie is
    booked as the movie (Apple TV wins; tv.input never double-counts it) and
    no blip costs the push-quiet stretch before it. Pre-v0.24.0, tick grids
    that hit a blip lost up to ~60 min here."""
    start, end = _local(10, 19, 40), _local(10, 23, 20)
    booked = _replay(start, end, phase_s=phase_s)
    total = sum(booked.values())
    window = (end - start).total_seconds() / 60
    assert total <= window + 0.01, booked  # one room, one clock
    assert booked.get(WATCHLIST, 0.0) >= 205, booked
