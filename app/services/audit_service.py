"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.audit.service`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.audit.service")
