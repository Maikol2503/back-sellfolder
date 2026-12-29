import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "TenantCarrier": ("app.modules.sales.masters_models", "TenantCarrier"),
    "TenantMarketplace": ("app.modules.sales.masters_models", "TenantMarketplace"),
    "TenantCarrierRepository": ("app.modules.sales.masters_repository", "TenantCarrierRepository"),
    "TenantMarketplaceRepository": (
        "app.modules.sales.masters_repository",
        "TenantMarketplaceRepository",
    ),
    "CommerceMastersService": ("app.modules.sales.masters_service", "CommerceMastersService"),
    "build_tracking_url": ("app.modules.sales.masters_service", "build_tracking_url"),
    "Sale": ("app.modules.sales.models", "Sale"),
    "SaleAttachment": ("app.modules.sales.models", "SaleAttachment"),
    "SaleRepository": ("app.modules.sales.repository", "SaleRepository"),
    "SaleService": ("app.modules.sales.service", "SaleService"),
    "carriers_router": ("app.modules.sales.router", "carriers_router"),
    "marketplaces_router": ("app.modules.sales.router", "marketplaces_router"),
    "sales_router": ("app.modules.sales.router", "sales_router"),
    "router": ("app.modules.sales.router", "router"),
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr = _EXPORTS[name]
        return getattr(importlib.import_module(mod_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
