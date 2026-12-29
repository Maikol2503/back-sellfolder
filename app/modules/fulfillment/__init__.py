import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "Shipment": ("app.modules.fulfillment.models", "Shipment"),
    "ShipmentRepository": ("app.modules.fulfillment.repository", "ShipmentRepository"),
    "ShipmentService": ("app.modules.fulfillment.service", "ShipmentService"),
    "router": ("app.modules.fulfillment.router", "router"),
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr = _EXPORTS[name]
        return getattr(importlib.import_module(mod_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
