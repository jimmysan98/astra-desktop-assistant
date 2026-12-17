"""Targets shared by profile commands and the desktop flow executor."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


_SYSTEM_APPS = {"notepad.exe", "calc.exe", "mspaint.exe"}
_EXE_ERROR = "Укажите один полный локальный путь к файлу .exe без аргументов."
_URL_ERROR = "Укажите адрес HTTP или HTTPS без имени пользователя и пароля."

LAUNCH_REPLIES = {
    "steam": "Сейчас открою игру.",
    "app": "Сейчас запущу программу.",
    "url": "Сейчас открою сайт.",
}


@dataclass(frozen=True)
class CommandLaunch:
    """Snapshot of a saved or built-in command, never constructed from model text."""
    key: str
    row: dict
    thread_id: str
    wake_name: str

    @property
    def reply(self) -> str:
        if "reply" in self.row:
            return self.row["reply"]
        return LAUNCH_REPLIES[self.row["action"]]


def web_url(value: str) -> str:
    # urlsplit silently discards some control characters. Reject them first.
    if (not isinstance(value, str) or not value or len(value) > 2048
            or re.search(r'[\s\x00-\x1f\x7f\\<>"]', value)):
        raise ValueError(_URL_ERROR)
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise ValueError(_URL_ERROR) from None
    if (url.scheme not in ("https", "http") or not host or url.username is not None
            or "%" in host or port == 0 or url.netloc.endswith(":")):
        raise ValueError(_URL_ERROR)
    return value


def local_executable(value: str, *, system_apps: bool = False) -> Path:
    """Validate syntax without touching the filesystem or searching PATH."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ValueError(_EXE_ERROR)
    if system_apps and value.lower() in _SYSTEM_APPS:
        root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        value = str(root / "System32" / value.lower())
    if (not re.match(r"^[A-Za-z]:[\\/]", value) or not value.lower().endswith(".exe")
            or re.search(r'[\x00-\x1f\x7f:*?"<>|&^%;`]|\.exe\s', value[2:], re.I)
            or (system_apps and "!" in value)):
        raise ValueError(_EXE_ERROR)
    parts = re.split(r"[\\/]", value[3:])
    if (len(parts[-1]) <= 4 or any(not part or part.endswith((".", " ")) for part in parts)
            or (hasattr(os.path, "isreserved") and os.path.isreserved(value))):
        raise ValueError(_EXE_ERROR)
    return Path(value)
