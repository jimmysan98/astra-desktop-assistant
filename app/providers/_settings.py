"""Settings shared by the speech and network adapters."""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit


def resource_path(variable: str, default: str) -> Path:
    path = os.getenv(variable)
    if path:
        return Path(path).expanduser()
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[2]))
    return root / "resources" / default


def allow_cloud() -> bool:
    return os.getenv("ASTRA_OFFLINE", "").strip().lower() not in {"1", "true", "yes", "on"} and os.getenv("ASTRA_ALLOW_CLOUD", "").strip().lower() in {"1", "true", "yes"}


def cuda_has_room(min_free_gib: int) -> bool:
    try:
        import torch

        if torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            return total >= 6 * 1024**3 and free >= min_free_gib * 1024**3
    except (ImportError, OSError, RuntimeError):
        pass
    return False


def api_endpoint(base: str, suffix: str) -> str:
    """The only default destination is loopback. Never follow HTTP redirects."""
    url = urlsplit(base)
    if not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("Invalid API base URL")
    if url.hostname in {"127.0.0.1", "::1", "localhost"}:
        if url.scheme not in {"http", "https"}:
            raise ValueError("Expected an HTTP(S) endpoint")
    elif not allow_cloud() or url.scheme != "https":
        raise ValueError("External providers require ASTRA_ALLOW_CLOUD=1 and HTTPS")
    return base.rstrip("/") + suffix
