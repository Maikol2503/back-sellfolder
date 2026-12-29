import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "AiPromptTemplate": ("app.modules.catalog.models", "AiPromptTemplate"),
    "AttributeDefinition": ("app.modules.catalog.models", "AttributeDefinition"),
    "AttributeOption": ("app.modules.catalog.models", "AttributeOption"),
    "Folder": ("app.modules.catalog.models", "Folder"),
    "Photo": ("app.modules.catalog.models", "Photo"),
    "Product": ("app.modules.catalog.models", "Product"),
    "ProductAttributeValue": ("app.modules.catalog.models", "ProductAttributeValue"),
    "AIService": ("app.modules.catalog.services", "AIService"),
    "AiPromptTemplateService": ("app.modules.catalog.services", "AiPromptTemplateService"),
    "AttributeService": ("app.modules.catalog.services", "AttributeService"),
    "CatalogService": ("app.modules.catalog.services", "CatalogService"),
    "PhotoService": ("app.modules.catalog.services", "PhotoService"),
    "router": ("app.modules.catalog.router", "router"),
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr = _EXPORTS[name]
        return getattr(importlib.import_module(mod_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
