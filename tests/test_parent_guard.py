"""v0.25.0 (SECURITY) — only parents may change anything.

Home Assistant lets every logged-in user call every service and toggle every
entity, and `requires_auth` on a REST view admits any logged-in user. A child
with their own HA login could therefore pause enforcement, switch on adult
mode, grant themselves +240 min, reset the day, rewrite the limits or approve
their own request. The guard in `auth.py` admits admins, system-generated
users (the Supervisor user the panel acts through) and calls with no user at
all (automations); everyone else is refused.

Two kinds of test, like test_api_auth.py:
  * behavioural tests of the rule itself (`auth.py`);
  * source-level tests that EVERY mutating entry point calls the guard, so a
    view, service or entity action added later cannot silently skip it.
"""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import types
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "appletv_mgmt"

_spec = importlib.util.spec_from_file_location("appletv_mgmt_auth_under_test", PKG / "auth.py")
auth = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(auth)


def _user(*, admin=False, system=False):
    return types.SimpleNamespace(is_admin=admin, system_generated=system)


class _Hass:
    def __init__(self, users):
        self._users = users
        self.auth = self

    async def async_get_user(self, user_id):
        return self._users.get(user_id)


HASS = _Hass({
    "parent": _user(admin=True),
    "supervisor": _user(system=True),
    "kid": _user(),
})


def _ctx(user_id):
    return types.SimpleNamespace(user_id=user_id)


# ---------------------------------------------------------------------------
# the rule
# ---------------------------------------------------------------------------


def test_admin_and_system_users_are_parents():
    assert auth.user_is_parent(_user(admin=True))
    assert auth.user_is_parent(_user(system=True))


def test_ordinary_user_and_missing_user_are_not_parents():
    assert not auth.user_is_parent(_user())
    assert not auth.user_is_parent(None)


@pytest.mark.parametrize("user_id", [None, "parent", "supervisor"])
def test_allowed_callers_pass(user_id):
    asyncio.run(auth.async_require_parent(HASS, _ctx(user_id)))


def test_no_context_at_all_is_the_system():
    asyncio.run(auth.async_require_parent(HASS, None))


@pytest.mark.parametrize("user_id", ["kid", "deleted-user"])
def test_child_or_unknown_user_is_refused(user_id):
    with pytest.raises(PermissionError):  # Unauthorized under real HA
        asyncio.run(auth.async_require_parent(HASS, _ctx(user_id)))


def test_entity_guard_uses_the_context_ha_stamped_on_the_entity():
    kid_toggle = types.SimpleNamespace(hass=HASS, _context=_ctx("kid"))
    with pytest.raises(PermissionError):
        asyncio.run(auth.async_require_parent_for_entity(kid_toggle))
    parent_toggle = types.SimpleNamespace(hass=HASS, _context=_ctx("parent"))
    asyncio.run(auth.async_require_parent_for_entity(parent_toggle))
    internal = types.SimpleNamespace(hass=HASS, _context=None)
    asyncio.run(auth.async_require_parent_for_entity(internal))


# ---------------------------------------------------------------------------
# every entry point calls it
# ---------------------------------------------------------------------------


def _tree(name):
    return ast.parse((PKG / name).read_text())


def _calls(fn: ast.AST) -> set[str]:
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            out.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return out


# The ONE mutating endpoint children may use: asking for more time.
OPEN_TO_CHILDREN = {("RequestExtensionView", "post")}


def test_every_mutating_rest_method_checks_for_a_parent():
    missing = []
    for cls in ast.walk(_tree("api.py")):
        if not isinstance(cls, ast.ClassDef):
            continue
        for fn in cls.body:
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            if fn.name not in ("post", "patch", "put", "delete"):
                continue
            if (cls.name, fn.name) in OPEN_TO_CHILDREN:
                continue
            called = _calls(fn)
            if "_forbid_unless_parent" in called:
                continue
            # PATCH/POST /limits both delegate to the guarded _handle_mutation.
            if "_handle_mutation" in called:
                continue
            missing.append(f"{cls.name}.{fn.name}")
    assert missing == [], f"mutating endpoints without the parent check: {missing}"


def test_limits_mutation_itself_is_guarded():
    for cls in ast.walk(_tree("api.py")):
        if isinstance(cls, ast.ClassDef) and cls.name == "ProfileLimitsView":
            fn = next(f for f in cls.body if getattr(f, "name", "") == "_handle_mutation")
            assert "_forbid_unless_parent" in _calls(fn)
            return
    pytest.fail("ProfileLimitsView._handle_mutation not found")


def test_children_can_still_ask_for_more_time():
    for cls in ast.walk(_tree("api.py")):
        if isinstance(cls, ast.ClassDef) and cls.name == "RequestExtensionView":
            fn = next(f for f in cls.body if getattr(f, "name", "") == "post")
            assert "_forbid_unless_parent" not in _calls(fn)
            return
    pytest.fail("RequestExtensionView not found")


@pytest.mark.parametrize("module,methods", [
    ("switch.py", {"async_turn_on", "async_turn_off"}),
    ("select.py", {"async_select_option"}),
])
def test_every_entity_action_checks_for_a_parent(module, methods):
    seen = 0
    missing = []
    for fn in ast.walk(_tree(module)):
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name in methods:
            seen += 1
            first = fn.body[0]
            if not (isinstance(first, ast.Expr) and isinstance(first.value, ast.Await)
                    and "async_require_parent_for_entity" in _calls(first)):
                missing.append(f"{fn.name}@{fn.lineno}")
    assert seen, f"no {methods} found in {module}"
    assert missing == [], f"{module}: actions not guarded first thing: {missing}"


def test_every_registered_service_handler_checks_for_a_parent():
    tree = _tree("__init__.py")
    handlers = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.AsyncFunctionDef):
            handlers[n.name] = n
    registered = []
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "async_register" and len(n.args) >= 3
                and isinstance(n.args[2], ast.Name)):
            registered.append(n.args[2].id)
    assert registered, "no service registrations found"
    missing = [h for h in registered if "async_require_parent" not in _calls(handlers[h])]
    assert missing == [], f"service handlers without the parent check: {missing}"


def test_notification_approve_deny_checks_for_a_parent():
    """A child's own Companion app can fire mobile_app_notification_action
    with the approve string; the listener must check who tapped it."""
    tree = _tree("notify.py")
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "_on_action")
    assert "async_user_id_is_parent" in _calls(fn)
