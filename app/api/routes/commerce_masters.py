"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.sales.masters_router`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.sales.masters_router")
