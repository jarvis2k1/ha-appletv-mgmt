"""v0.25.0 (SECURITY) — only parents may change anything.

Home Assistant lets every logged-in user call every service and toggle every
entity. For a parental-control integration that meant a child with their own
HA login (a tablet on the family dashboard, the Companion app, Assist) could
pause enforcement, switch on adult mode, grant themselves +240 min, reset the
day, rewrite the limits or approve their own extension request.

The rule here is deliberately small:

* **No user** (automations, scripts started by a trigger, the integration
  itself) — allowed. Those run because a parent configured them.
* **An admin, or a system-generated user** (the Supervisor user that add-ons
  such as the companion panel act through, Home Assistant Cloud) — allowed.
* **Anyone else** — refused.

Asking for more time (`POST /request_extension`) and every read stay open to
all users: a child requesting minutes is the point of that endpoint.
"""
from __future__ import annotations

from typing import Any

try:  # pragma: no cover - exercised under real HA
    from homeassistant.exceptions import Unauthorized
except Exception:  # noqa: BLE001 — test stubs without homeassistant.exceptions
    class Unauthorized(PermissionError):  # type: ignore[no-redef]
        def __init__(self, context: Any = None, **_: Any) -> None:
            super().__init__("Unauthorized")
            self.context = context


def user_is_parent(user: Any) -> bool:
    """True for an admin or a system-generated user (Supervisor, Cloud)."""
    if user is None:
        return False
    return bool(getattr(user, "is_admin", False) or getattr(user, "system_generated", False))


async def async_user_id_is_parent(hass: Any, user_id: str | None) -> bool:
    """`user_id=None` is an automation / the system — allowed."""
    if not user_id:
        return True
    user = await hass.auth.async_get_user(user_id)
    return user_is_parent(user)


async def async_require_parent(hass: Any, context: Any) -> None:
    """Raise `Unauthorized` unless the caller behind `context` is a parent."""
    user_id = getattr(context, "user_id", None) if context is not None else None
    if not await async_user_id_is_parent(hass, user_id):
        raise Unauthorized(context=context)


async def async_require_parent_for_entity(entity: Any) -> None:
    """Guard for switch/select actions. HA stamps the calling service's context
    on the entity (`async_set_context`) before running the action; a call with
    no recent context is the integration itself or an automation."""
    hass = getattr(entity, "hass", None) or getattr(entity, "_hass", None)
    context = getattr(entity, "_context", None)
    if hass is None or context is None:
        return
    await async_require_parent(hass, context)
