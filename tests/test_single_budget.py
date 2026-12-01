"""v0.25.0 — ONE budget for everything (`single_budget`).

Live 2026-11-29: a game booked to "Other" hit its 60-min category cap and
the kid heard "Noch 5 Minuten Bildschirmzeit" with 1h33m of the day left,
while the parent's +150 min had gone to the Movies cap. The household rule is
"30 minutes of everything", so with `single_budget` on, the category caps
are ignored everywhere and extensions lift only the daily pool.
"""
from __future__ import annotations

import importlib.util
import types
from datetime import date
from pathlib import Path

from tests.test_notify_group_extension import DOMAIN, audit_mod

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "appletv_mgmt"

_spec = importlib.util.spec_from_file_location("appletv_mgmt_schedule_sb", PKG / "schedule.py")
schedule = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(schedule)

SUNDAY = date(2026, 11, 29)


def _profile(single_budget):
    return types.SimpleNamespace(
        single_budget=single_budget,
        group_budgets={"movies": 30, "other": 60},
        weekday_group_budgets_min={"sun": {"gaming": 15}},
    )


def test_caps_apply_normally():
    assert schedule.profile_group_budgets(_profile(False), SUNDAY) == {
        "movies": 30, "other": 60, "gaming": 15,
    }


def test_single_budget_ignores_every_cap_including_weekday_overrides():
    assert schedule.profile_group_budgets(_profile(True), SUNDAY) == {}


def test_caps_stay_stored_for_switching_back():
    p = _profile(True)
    schedule.profile_group_budgets(p, SUNDAY)
    assert p.group_budgets == {"movies": 30, "other": 60}


def _hass_with(single_budget, enforce_reason="group:other"):
    coord = types.SimpleNamespace(
        _profile=types.SimpleNamespace(single_budget=single_budget),
        _enforcer=types.SimpleNamespace(enforce_reason=enforce_reason),
        data={"current_group": "other"},
    )
    return types.SimpleNamespace(data={DOMAIN: {"p1": {"coordinator": coord}}})


def test_extension_tags_the_binding_group_normally():
    assert audit_mod.resolve_extension_target_group(_hass_with(False), "p1") == "other"


def test_single_budget_extension_lifts_the_daily_pool_only():
    hass = _hass_with(True)
    assert audit_mod.resolve_extension_target_group(hass, "p1") is None
    assert audit_mod.resolve_extension_target_group(
        hass, "p1", fallback_most_used=True
    ) is None


def test_storage_profile_carries_the_flag():
    import sys
    storage = sys.modules["custom_components.appletv_mgmt.storage"]
    fields = storage.Profile.__dataclass_fields__
    assert "single_budget" in fields
    assert fields["single_budget"].default is False
