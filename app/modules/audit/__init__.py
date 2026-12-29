import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "AuditLog": ("app.modules.audit.models", "AuditLog"),
    "AuditLogChange": ("app.modules.audit.models", "AuditLogChange"),
    "AuditRepository": ("app.modules.audit.repository", "AuditRepository"),
    "AuditService": ("app.modules.audit.service", "AuditService"),
    "router": ("app.modules.audit.router", "router"),
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr = _EXPORTS[name]
        return getattr(importlib.import_module(mod_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
