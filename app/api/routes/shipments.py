"""Compatibilidad retroactiva: redirige al módulo canónico `app.modules.fulfillment.router`."""
import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.modules.fulfillment.router")
