"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.sales.repository`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.sales.repository")
