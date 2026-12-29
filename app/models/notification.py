"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.notifications.models`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.notifications.models")
