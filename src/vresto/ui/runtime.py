"""Runtime helpers for launching the NiceGUI UI."""

import os
import sys

from vresto._env import public_mode_enabled

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def should_auto_open_browser() -> bool:
    """Return whether the UI should try to open a browser automatically."""
    override = os.getenv("VRESTO_UI_SHOW_BROWSER")
    if override:
        normalized = override.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False

    return not sys.platform.startswith("linux")


def webserver_host() -> str:
    """Return the address the web server listens on (``NICEGUI_WEBSERVER_HOST``).

    Outside public mode the app has no login and uses the owner's Copernicus account, so by default
    only this computer can open it. Public mode is meant for visitors, so it listens everywhere.
    """
    return os.getenv("NICEGUI_WEBSERVER_HOST") or ("0.0.0.0" if public_mode_enabled() else "127.0.0.1")
