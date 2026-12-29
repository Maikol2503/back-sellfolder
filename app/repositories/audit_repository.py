"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.audit.repository`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.audit.repository")
