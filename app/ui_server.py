"""Serve Astra's UI as a single version, preserving the WebView2 storage origin."""

import io
from pathlib import Path
from socketserver import ThreadingMixIn
from threading import Thread
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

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
    ".svg": "image/svg+xml",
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


class _AssetServer(ThreadingMixIn, WSGIServer):
    # Three WebViews request their ES modules concurrently. On Windows the
    # default five pending connections can lose a dependency during startup.
    request_queue_size = 64
    daemon_threads = True


class _AssetHandler(WSGIRequestHandler):
    def log_message(self, *args, **kwargs):
        # pythonw and windowed executables have no standard error stream.
        pass

    def get_stderr(self):
        return super().get_stderr() or io.StringIO()


class AstraUIServer(BottleServer):
    """Use pywebview's WSGI support and native WebView2 JS bridge."""

    @classmethod
    def start_server(cls, urls, http_port, **kwargs):
        root = UI_DIR.resolve()
        app = ui_application(root)
        if kwargs.get("keyfile") and kwargs.get("certfile"):
            address, _, server = super().start_server([app], http_port, **kwargs)
        else:
            # Bind synchronously before any WebView begins its first navigation.
            server = cls()
            server.httpd = make_server("127.0.0.1", http_port or 0, app,
                                       server_class=_AssetServer, handler_class=_AssetHandler)
            server.port = server.httpd.server_port
            address = f"http://127.0.0.1:{server.port}/"
            server.js_api_endpoint = f"{address}js_api/{server.uid}"
            server.thread = Thread(target=server.httpd.serve_forever, name="Astra UI", daemon=True)
            server.thread.start()
            server.running = True
        server.address = address + UI_PREFIX
        server.root_path = server.common_path = str(root)
        return server.address, server.common_path, server
