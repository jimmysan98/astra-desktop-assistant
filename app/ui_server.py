"""Serve Astra's UI as a single version, preserving the WebView2 storage origin."""

from pathlib import Path

import bottle
from webview.http import BottleServer

from .config import UI_DIR


# Older standalone builds used /dashboard/... on the same persistent origin.
# Never reuse those cached URLs. Keep host and port so localStorage survives.
UI_PREFIX = "astra-ui/"
_CONTENT_TYPES = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".html": "text/html",
    ".json": "application/json",
}


def ui_application(root: Path):
    app = bottle.Bottle()

    @app.get(f"/{UI_PREFIX}<filename:path>")
    def asset(filename):
        content_type = _CONTENT_TYPES.get(Path(filename).suffix.lower())
        response = bottle.static_file(filename, root=str(root), mimetype=content_type or True)
        # static_file returns its own response. Headers set on bottle.response
        # before that call don't reliably reach the browser.
        if content_type:
            response.set_header("Cache-Control", "no-store")
        return response

    return app


class AstraUIServer(BottleServer):
    """Use pywebview's WSGI support and native WebView2 JS bridge."""

    @classmethod
    def start_server(cls, urls, http_port, **kwargs):
        root = UI_DIR.resolve()
        address, _, server = super().start_server([ui_application(root)], http_port, **kwargs)
        server.address = address + UI_PREFIX
        server.root_path = server.common_path = str(root)
        return server.address, server.common_path, server
