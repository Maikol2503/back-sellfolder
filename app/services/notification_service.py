"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.notifications.service`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.notifications.service")
