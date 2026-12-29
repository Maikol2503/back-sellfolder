"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.notifications.repository`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.notifications.repository")
