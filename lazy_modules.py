"""Deferred imports for stdlib modules most status refreshes never touch."""
import importlib


class LazyModule:
    """Import the module on first attribute access and forward everything to it."""

    def __init__(self, name):
        object.__setattr__(self, '_name', name)

    def _load(self):
        return importlib.import_module(object.__getattribute__(self, '_name'))

    def __getattr__(self, attribute):
        return getattr(self._load(), attribute)

    def __setattr__(self, attribute, value):
        setattr(self._load(), attribute, value)

    def __delattr__(self, attribute):
        delattr(self._load(), attribute)
