"""v0.24.0 — the TV's input as evidence the room is in use.

When the TV is on and showing a TRACKED device's input (one of
`native_tv_excluded_sources`) but no tracked device claims the room — an Apple
TV game (pyatv: `idle`, no app_id) or a console whose presence signal failed —
the resolver books `tv.input` instead of dropping the time. Plus the Samsung
"off"-blip debounce in `decide_stale_action`.

The end-to-end proof against the real 2026-10-10/11 trace lives in
test_replay_20261011.py; this file pins the rules one by one.
"""
from __future__ import annotations

import asyncio
import types
from datetime import timedelta
from unittest.mock import MagicMock

from tests.test_native_tv import (
    APPLE_TV,
    EXCL,
    NOW,
    SAMSUNG,
    XBOX_BUNDLE,
    XBOX_TRACKER,
    _Coord,
    _make_native_profile,
    _secondary_xbox,
    _state,
    cat_mod,
    const_mod,
    ma_mod,
)

TV_INPUT = cat_mod.TV_INPUT_BUNDLE_ID
StaleAction = ma_mod.StaleAction


# ---------------------------------------------------------------------------
# media_attribution.tracked_input_is_active — the pure rule
# ---------------------------------------------------------------------------


def _ti(tv_state, source, excluded=EXCL):
    return ma_mod.tracked_input_is_active(
        tv_state=tv_state, source=source, excluded_sources=excluded
    )


def test_tracked_input_true_on_apple_tv_and_xbox_inputs():
    assert _ti("on", "HDMI1") is True
    assert _ti("on", "HDMI2/DVI") is True


def test_tracked_input_casefold_and_whitespace_like_native():
    assert _ti("on", " hdmi1 ") is True


def test_tracked_input_false_on_native_source():
    assert _ti("on", "TV") is False


def test_tracked_input_false_when_tv_not_on():
    for st in ("off", "standby", "unavailable", "unknown", None):
        assert _ti(st, "HDMI1") is False


def test_tv_on_without_source_still_counts():
    """v0.27.0 — live: 87 min in 15 days of TV-on with no source went uncounted."""
    assert _ti("on", None) is True
    assert _ti("on", "") is True
    assert _ti("off", None) is False


def test_tracked_input_false_without_excluded_list():
    assert _ti("on", "HDMI1", excluded=None) is False
    assert _ti("on", "HDMI1", excluded=[]) is False


def test_tv_input_is_registered_like_the_other_synthetic_bundles():
    assert cat_mod.CURATED[TV_INPUT] == cat_mod.GROUP_OTHER
    assert const_mod.app_display_name(TV_INPUT) == "Unreported app"


# ---------------------------------------------------------------------------
# coordinator._resolve_room_activity — precedence
# ---------------------------------------------------------------------------


def _resolve(states, **profile_kw):
    profile_kw.setdefault("secondaries", [_secondary_xbox()])
    c = _Coord(_make_native_profile(**profile_kw), states=states)
    return c._resolve_room_activity(NOW)


def test_apple_tv_game_idle_no_app_on_hdmi1_books_tv_input():
    """The 2026-10-11 leak: pyatv idle with no app_id, TV on HDMI1."""
    states = {
        APPLE_TV: _state("idle", attrs={"app_id": ""}),
        XBOX_TRACKER: _state("not_home"),
        SAMSUNG: _state("on", attrs={"source": "HDMI1"}),
    }
    assert _resolve(states) == (TV_INPUT, True)


def test_apple_tv_entity_state_is_not_consulted():
    """pyatv reloads flicker the entity through unavailable/unknown; the TV
    input must keep the room booked through them, not close and reopen."""
    for st in ("unavailable", "unknown", "off", "idle"):
        states = {
            APPLE_TV: _state(st),
            SAMSUNG: _state("on", attrs={"source": "HDMI1"}),
        }
        assert _resolve(states) == (TV_INPUT, True), st


def test_named_apple_tv_app_wins_over_tv_input():
    states = {
        APPLE_TV: _state("playing", attrs={"app_id": "com.netflix.Netflix"}),
        SAMSUNG: _state("on", attrs={"source": "HDMI1"}),
    }
    assert _resolve(states) == ("com.netflix.Netflix", False)


def test_idle_grace_keeps_the_last_app_before_tv_input():
    """A pause inside idle_grace stays the app it was, not tv.input."""
    c = _Coord(_make_native_profile(), states={
        APPLE_TV: _state("idle", attrs={"app_id": ""}),
        SAMSUNG: _state("on", attrs={"source": "HDMI1"}),
    })
    c._last_known_bundle_id = "com.netflix.Netflix"
    c._last_known_seen_at = NOW - timedelta(minutes=2)
    assert c._resolve_room_activity(NOW) == ("com.netflix.Netflix", False)


def test_xbox_presence_wins_over_tv_input():
    states = {
        APPLE_TV: _state("off"),
        XBOX_TRACKER: _state("home"),
        SAMSUNG: _state("on", attrs={"source": "HDMI2/DVI"}),
    }
    assert _resolve(states) == (XBOX_BUNDLE, True)


def test_silent_xbox_on_hdmi2_is_booked_as_tv_input():
    """Presence says not_home, but the TV shows the Xbox's input: the room is
    in use — book it rather than lose it."""
    states = {
        APPLE_TV: _state("off"),
        XBOX_TRACKER: _state("not_home"),
        SAMSUNG: _state("on", attrs={"source": "HDMI2/DVI"}),
    }
    assert _resolve(states) == (TV_INPUT, True)


def test_native_source_still_books_live_tv():
    states = {
        APPLE_TV: _state("off"),
        SAMSUNG: _state("on", attrs={"source": "TV"}),
    }
    assert _resolve(states) == (cat_mod.NATIVE_TV_BUNDLE_ID, True)


def test_tv_on_without_source_books_tv_input():
    states = {APPLE_TV: _state("idle"), SAMSUNG: _state("on", attrs={})}
    assert _resolve(states) == (TV_INPUT, True)


def test_no_tv_input_when_tv_off():
    states = {APPLE_TV: _state("idle"), SAMSUNG: _state("off", attrs={"source": "HDMI1"})}
    assert _resolve(states) == (None, False)


def test_no_tv_input_when_native_tracking_is_off():
    """The excluded-source list is part of the native-TV setup; without it
    turned on the list was never validated, so the TV input is not trusted."""
    states = {APPLE_TV: _state("idle"), SAMSUNG: _state("on", attrs={"source": "HDMI1"})}
    assert _resolve(states, track_native_tv=False) == (None, False)


# ---------------------------------------------------------------------------
# open-event sync + stale-session handling of a tv.input event
# ---------------------------------------------------------------------------


def test_tv_input_opens_against_a_stale_apple_tv_entity():
    """from_secondary=True bypasses the pyatv staleness gate — the Apple TV
    sat push-quiet at idle for most of the morning."""
    c = _Coord(_make_native_profile(), states={
        APPLE_TV: _state("idle", last_updated=NOW - timedelta(minutes=30)),
        SAMSUNG: _state("on", attrs={"source": "HDMI1"}),
    })
    eff, sec = c._resolve_room_activity(NOW)
    asyncio.run(c._sync_open_event(effective=eff, from_secondary=sec, now=NOW))
    c._store.open_event.assert_called_once()
    assert c._store.open_event.call_args.args[1] == TV_INPUT


def test_tv_input_never_stitches():
    c = _Coord(_make_native_profile(), states={})
    asyncio.run(c._sync_open_event(effective=TV_INPUT, from_secondary=True, now=NOW))
    c._store.reopen_recent_event_if_match.assert_not_called()
    c._store.open_event.assert_called_once()


def test_stale_apple_tv_does_not_close_a_tv_input_event():
    """Below the ceiling the Apple-TV staleness machinery leaves it alone,
    even with the Apple TV entity 3 h quiet."""
    open_evt = MagicMock(id="evt", bundle_id=TV_INPUT,
                         started_at=NOW - timedelta(minutes=90))
    c = _Coord(_make_native_profile(), states={
        APPLE_TV: _state("idle", last_updated=NOW - timedelta(hours=3)),
        SAMSUNG: _state("off"),
    })
    c._store.open_event_for.return_value = open_evt
    asyncio.run(c._check_for_stale_session(now=NOW))
    c._store.close_open_event.assert_not_called()


def test_tv_input_runaway_ceiling_closes_at_now_not_last_push():
    """Past 2.5 h the ceiling segments the event at `now`. The Apple-TV
    branch would have closed at pyatv's last push and erased the session."""
    open_evt = MagicMock(
        id="evt", bundle_id=TV_INPUT,
        started_at=NOW - timedelta(seconds=ma_mod.STALE_RUNAWAY_CEILING_S + 60),
    )
    c = _Coord(_make_native_profile(), states={
        APPLE_TV: _state("idle", last_updated=NOW - timedelta(hours=3)),
        SAMSUNG: _state("on", attrs={"source": "HDMI1"}),
    })
    c._store.open_event_for.return_value = open_evt
    c._store.close_open_event.return_value = open_evt
    c._fire_app_ended = MagicMock()
    asyncio.run(c._check_for_stale_session(now=NOW))
    c._store.close_open_event.assert_called_once()
    assert c._store.close_open_event.call_args.kwargs["at"] == NOW


# ---------------------------------------------------------------------------
# decide_stale_action — Samsung "off" blip debounce
# ---------------------------------------------------------------------------


def _decide(tv_state, tv_state_age_s):
    return ma_mod.decide_stale_action(
        apple_tv_state="playing",
        apple_tv_last_updated_age_s=20 * 60,
        stale_threshold_s=5 * 60,
        has_open_event=True,
        open_event_age_s=20 * 60,
        tv_entity_configured=True,
        tv_state=tv_state,
        tv_state_age_s=tv_state_age_s,
    )


def test_off_blip_younger_than_debounce_keeps_open():
    assert _decide("off", 2.0) is StaleAction.KEEP_OPEN
    assert _decide("off", ma_mod.TV_OFF_DEBOUNCE_S - 1) is StaleAction.KEEP_OPEN


def test_off_past_debounce_still_closes_at_last_updated():
    assert _decide("off", ma_mod.TV_OFF_DEBOUNCE_S) is StaleAction.CLOSE_AT_LAST_UPDATED
    assert _decide("standby", 3600) is StaleAction.CLOSE_AT_LAST_UPDATED


def test_unknown_off_age_keeps_pre_v024_behaviour():
    assert _decide("off", None) is StaleAction.CLOSE_AT_LAST_UPDATED


def test_coordinator_passes_tv_last_changed_to_the_debounce():
    """A Samsung that flipped to off 2 s ago must not close a push-quiet
    movie (live 2026-10-10: 18-20 min lost per blip)."""
    open_evt = MagicMock(id="evt", bundle_id="com.apple.TVWatchList",
                         started_at=NOW - timedelta(minutes=20))
    tv = types.SimpleNamespace(state="off", attributes={},
                               last_updated=NOW - timedelta(seconds=2),
                               last_changed=NOW - timedelta(seconds=2))
    c = _Coord(_make_native_profile(), states={
        APPLE_TV: _state("playing", last_updated=NOW - timedelta(minutes=20),
                         attrs={"app_id": "com.apple.TVWatchList"}),
        SAMSUNG: tv,
    })
    c._store.open_event_for.return_value = open_evt
    c._fire_app_ended = MagicMock()
    asyncio.run(c._check_for_stale_session(now=NOW))
    c._store.close_open_event.assert_not_called()

    # ...and once it has really been off for a while, it closes as before.
    tv.last_changed = NOW - timedelta(minutes=5)
    c._store.close_open_event.return_value = open_evt
    asyncio.run(c._check_for_stale_session(now=NOW))
    c._store.close_open_event.assert_called_once()


# ---------------------------------------------------------------------------
# enforcement — the game has to actually stop, and stay stopped
# ---------------------------------------------------------------------------

from tests.test_native_tv import STATE_ENFORCING, _make_enforcer  # noqa: E402


def _game_states(source="HDMI1"):
    return {
        APPLE_TV: _state("idle", attrs={"app_id": ""}),
        XBOX_TRACKER: _state("not_home"),
        SAMSUNG: _state("on", attrs={"source": source}),
    }


def test_enforcing_a_tv_input_session_kills_apple_tv_and_tv():
    """Budget spent during an Apple TV game: the normal Apple-TV path runs
    (TV on HDMI1 is not native TV), turning off the Apple TV AND the TV."""
    p = _make_native_profile(tv_shutdown_target=SAMSUNG,
                             secondaries=[_secondary_xbox()])
    e, hass, adguard, calls = _make_enforcer(p, states=_game_states())
    asyncio.run(e._enter_enforcing())
    assert {c[0] for c in calls} >= {APPLE_TV, SAMSUNG}, calls
    assert e._is_blocked is True


def test_watchdog_rekills_tv_when_game_resumes_under_enforcing():
    """The kid turns TV + Apple TV back on and keeps playing. The Apple TV
    says `idle`, so the pyatv watchdog stays quiet; the tracked-input
    watchdog must turn the TV off again."""
    p = _make_native_profile(tv_shutdown_target=SAMSUNG)
    e, hass, adguard, calls = _make_enforcer(p, states=_game_states())
    e._state = STATE_ENFORCING
    e._is_blocked = True
    asyncio.run(e.reassert())
    assert any(c[0] == SAMSUNG for c in calls), calls


def test_watchdog_rekills_tv_for_a_silent_xbox_on_hdmi2():
    p = _make_native_profile(tv_shutdown_target=SAMSUNG,
                             secondaries=[_secondary_xbox()])
    e, hass, adguard, calls = _make_enforcer(p, states=_game_states("HDMI2/DVI"))
    e._state = STATE_ENFORCING
    e._is_blocked = True
    asyncio.run(e.reassert())
    assert any(c[0] == SAMSUNG for c in calls), calls


def test_input_watchdog_quiet_without_a_tv_shutdown_target():
    """No TV target configured → no new kill path is invented."""
    p = _make_native_profile(tv_shutdown_target=None, tv_shutdown_enabled=False)
    e, hass, adguard, calls = _make_enforcer(p, states=_game_states())
    e._state = STATE_ENFORCING
    e._is_blocked = True
    asyncio.run(e.reassert())
    assert all(c[0] != SAMSUNG for c in calls), calls


def test_input_watchdog_quiet_when_not_enforcing():
    p = _make_native_profile(tv_shutdown_target=SAMSUNG)
    e, hass, adguard, calls = _make_enforcer(p, states=_game_states())
    asyncio.run(e.reassert())
    assert calls == []


# ---------------------------------------------------------------------------
# v0.27.0 — an Xbox on the network with the TV off is not play
# ---------------------------------------------------------------------------


def test_xbox_night_wake_with_tv_off_is_not_booked():
    """Live: ~7 min almost every night 03:00-05:40, TV off, booked as gaming."""
    states = {
        APPLE_TV: _state("off"),
        XBOX_TRACKER: _state("home"),
        SAMSUNG: _state("off"),
    }
    assert _resolve(states) == (None, False)


def test_xbox_counts_when_tv_state_is_unknown():
    """A broken TV entity must never hide real play."""
    for tv in ("unavailable", "unknown"):
        states = {APPLE_TV: _state("off"), XBOX_TRACKER: _state("home"), SAMSUNG: _state(tv)}
        assert _resolve(states) == (XBOX_BUNDLE, True), tv
