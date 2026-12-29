import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "Notification": ("app.modules.notifications.models", "Notification"),
    "PushSubscription": ("app.modules.notifications.models", "PushSubscription"),
    "NotificationRepository": ("app.modules.notifications.repository", "NotificationRepository"),
    "NotificationDispatchBatch": ("app.modules.notifications.service", "NotificationDispatchBatch"),
    "NotificationService": ("app.modules.notifications.service", "NotificationService"),
    "router": ("app.modules.notifications.router", "router"),
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr = _EXPORTS[name]
        return getattr(importlib.import_module(mod_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
