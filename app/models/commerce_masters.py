"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.sales.masters_models`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.sales.masters_models")
