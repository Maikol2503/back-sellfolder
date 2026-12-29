"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.audit.router`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.audit.router")
