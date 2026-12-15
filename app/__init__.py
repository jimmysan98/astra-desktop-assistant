"""Importing AI providers must not start the desktop or load native libraries."""
from importlib import import_module

_EXPORTS = {
    "AstraBridge": "bridge", "BridgeAPI": "bridge", "WindowManager": "window_manager",
    "Win32Utils": "window_manager", "FlowEngine": "flow_engine", "AppConfig": "config",
    "config": "config", "DEFAULT_WORKFLOWS": "config", "main": "main",
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    module = import_module(f".{_EXPORTS[name]}", __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value
