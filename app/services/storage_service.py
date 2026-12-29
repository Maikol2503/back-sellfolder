"""Compatibilidad retroactiva: redirige al módulo canónico `app.shared.storage.backend`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.shared.storage.backend")
