"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.sales.masters_service`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.sales.masters_service")
