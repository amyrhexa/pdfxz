"""Lightweight persisted settings for pdfxz (currently just the TUI theme).

Default locations:

- Linux/macOS: ``$XDG_CONFIG_HOME/pdfxz/config.json`` (``~/.config/pdfxz``)
- Windows: ``%APPDATA%/pdfxz/config.json``

Set ``PDFXZ_CONFIG_DIR`` to override the directory.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger("pdfxz.config")

_THEME_KEY = "theme"


def config_dir() -> Path:
    """Return the directory used for pdfxz configuration."""
    override = os.environ.get("PDFXZ_CONFIG_DIR")
    if override:
        return Path(override).expanduser()

    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "pdfxz"

    xdg_config_home = os.environ.get("XDG_CONFIG_HOME")
    base = (
        Path(xdg_config_home).expanduser()
        if xdg_config_home
        else Path.home() / ".config"
    )
    return base / "pdfxz"


def config_path() -> Path:
    """Return the path to the JSON config file."""
    return config_dir() / "config.json"


def log_path() -> Path:
    """Where the TUI writes its debug log (never to the terminal)."""
    return config_dir() / "pdfxz.log"


def load_config() -> dict[str, object]:
    """Load config from disk, returning an empty dict on any problem."""
    path = config_path()

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read pdfxz config from %s", path)
        return {}

    return data if isinstance(data, dict) else {}


def save_config(config: dict[str, object]) -> None:
    """Persist config atomically where possible."""
    path = config_path()
    tmp_path = path.with_name(path.name + ".tmp")

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(
            json.dumps(config, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except OSError:
        logger.warning("Could not save pdfxz config to %s", path)

        with contextlib.suppress(OSError):
            tmp_path.unlink()


def load_theme(default: str | None = None) -> str | None:
    """Return the persisted theme name, or ``default`` if none is stored."""
    theme = load_config().get(_THEME_KEY)

    if isinstance(theme, str) and theme.strip():
        return theme

    return default


def save_theme(theme: str) -> None:
    """Persist the selected theme name."""
    if not theme:
        return

    config = load_config()
    config[_THEME_KEY] = theme
    save_config(config)
