"""Regression tests for .venv launcher routing and background worker startup error handling."""
from __future__ import annotations

import importlib
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant import run_astra

main_mod = importlib.import_module("astra_assistant.app.main")


@pytest.mark.parametrize("name,mime", [
    ("flow_editor.js", "text/javascript"), ("flow_graph.mjs", "text/javascript"),
    ("flow_editor.css", "text/css"), ("flow_editor.html", "text/html"),
])
def test_ui_serves_current_editor_without_reusing_old_standalone_cache(tmp_path, name, mime):
    from wsgiref.util import setup_testing_defaults
    from astra_assistant.app.ui_server import UI_PREFIX, ui_application

    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    asset = dashboard / name
    ui = ui_application(tmp_path)

    def get(path):
        env = {"PATH_INFO": path}
        setup_testing_defaults(env)
        response = {}
        stream = ui(env, lambda status, headers, *_: response.update(status=status, **dict(headers)))
        try:
            return response, b"".join(stream)
        finally:
            if hasattr(stream, "close"):
                stream.close()

    for content in (b"first build", b"next build!"):
        asset.write_bytes(content)
        headers, body = get(f"/{UI_PREFIX}dashboard/{name}")
        assert headers["status"].startswith("200") and body == content
        assert headers["Content-Type"].startswith(mime)
        assert headers["Cache-Control"] == "no-store"
    assert get("/dashboard/" + name)[0]["status"].startswith("404")


def _make_fake_venv(root: Path) -> tuple[Path, Path, Path]:
    venv_dir = root / ".venv"
    if os.name == "nt":
        scripts = venv_dir / "Scripts"
        scripts.mkdir(parents=True)
        py = scripts / "python.exe"
        pyw = scripts / "pythonw.exe"
        py.write_bytes(b"")
        pyw.write_bytes(b"")
        return venv_dir, py, pyw
    bin_dir = venv_dir / "bin"
    bin_dir.mkdir(parents=True)
    py = bin_dir / "python"
    py.write_bytes(b"")
    return venv_dir, py, py


def test_maybe_reexec_in_venv_skips_when_disabled_or_already_in_venv(tmp_path, monkeypatch):
    venv_dir, _, _ = _make_fake_venv(tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda *a, **kw: calls.append(("call", a, kw)) or 0)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: calls.append(("popen", a, kw)))

    monkeypatch.setenv("ASTRA_NO_VENV_REEXEC", "1")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "global_py"))
    run_astra._maybe_reexec_in_venv(tmp_path)
    assert calls == []

    monkeypatch.delenv("ASTRA_NO_VENV_REEXEC", raising=False)
    monkeypatch.setattr(sys, "prefix", str(venv_dir))
    run_astra._maybe_reexec_in_venv(tmp_path)
    assert calls == []


def test_maybe_reexec_in_venv_uses_console_python_for_cli_or_check(tmp_path, monkeypatch):
    _, venv_py, _ = _make_fake_venv(tmp_path)
    recorded = {}

    def fake_call(cmd, *, cwd, env):
        recorded["cmd"] = cmd
        recorded["cwd"] = cwd
        recorded["env"] = env
        return 7

    monkeypatch.delenv("ASTRA_NO_VENV_REEXEC", raising=False)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "global_py"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "global_py" / "pythonw.exe"))
    monkeypatch.setattr(sys, "argv", [str(Path(run_astra.__file__)), "--check"])
    monkeypatch.setattr(subprocess, "call", fake_call)
    monkeypatch.setattr(subprocess, "Popen", MagicMock())

    with pytest.raises(SystemExit) as exc:
        run_astra._maybe_reexec_in_venv(tmp_path)

    assert exc.value.code == 7
    assert recorded["cmd"] == [str(venv_py), "-X", "utf8", str(Path(run_astra.__file__).resolve()), "--check"]
    assert recorded["cwd"] == str(tmp_path)
    assert recorded["env"]["ASTRA_NO_VENV_REEXEC"] == "1"


@pytest.mark.skipif(os.name != "nt", reason="pythonw.exe windowless launch is Windows-specific")
def test_maybe_reexec_in_venv_uses_pythonw_when_launched_windowless(tmp_path, monkeypatch):
    _, _, venv_pyw = _make_fake_venv(tmp_path)
    recorded = {}

    def fake_popen(cmd, *, cwd, env, creationflags):
        recorded["cmd"] = cmd
        recorded["cwd"] = cwd
        recorded["env"] = env
        recorded["creationflags"] = creationflags
        return MagicMock()

    monkeypatch.delenv("ASTRA_NO_VENV_REEXEC", raising=False)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "global_py"))
    monkeypatch.setattr(sys, "executable", r"C:\Python313\pythonw.exe")
    monkeypatch.setattr(sys, "argv", [str(Path(run_astra.__file__))])
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subprocess, "call", MagicMock())

    with pytest.raises(SystemExit) as exc:
        run_astra._maybe_reexec_in_venv(tmp_path)

    assert exc.value.code == 0
    assert recorded["cmd"] == [str(venv_pyw), "-X", "utf8", str(Path(run_astra.__file__).resolve())]
    assert recorded["cwd"] == str(tmp_path)
    assert recorded["env"]["ASTRA_NO_VENV_REEXEC"] == "1"
    assert recorded["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_main_handles_background_worker_failure(monkeypatch, caplog):
    bridge_instance = MagicMock()
    bridge_instance.start_background_workers.side_effect = RuntimeError("boom")

    wm_instance = MagicMock()
    wm_instance.create_windows.return_value = ("avatar_win", "dashboard_win")

    fake_webview = MagicMock()
    monkeypatch.setattr(sys, "argv", ["run_astra.py"])
    monkeypatch.setattr(main_mod, "HAS_CORE", False)
    monkeypatch.setattr(main_mod, "core_ffi", None)
    monkeypatch.setattr(main_mod, "HAS_WEBVIEW", True)
    monkeypatch.setattr(main_mod, "webview", fake_webview)
    monkeypatch.setattr(main_mod, "FlowEngine", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(main_mod, "WindowManager", MagicMock(return_value=wm_instance))
    monkeypatch.setattr(main_mod, "AstraBridge", MagicMock(return_value=bridge_instance))

    msg_calls = []
    if sys.platform == "win32":
        import ctypes
        monkeypatch.setattr(
            ctypes,
            "windll",
            SimpleNamespace(
                shell32=SimpleNamespace(SetCurrentProcessExplicitAppUserModelID=MagicMock()),
                user32=SimpleNamespace(MessageBoxW=lambda *a: msg_calls.append(a) or 1),
            ),
            raising=False,
        )

    with caplog.at_level(logging.ERROR, logger="astra_assistant.main"):
        code = main_mod.main()

    assert code == 1
    bridge_instance.start_background_workers.assert_called_once_with()
    bridge_instance.quit_app.assert_called_once_with()
    fake_webview.start.assert_not_called()
    assert "Failed to start background workers: boom" in caplog.text
    if sys.platform == "win32":
        assert len(msg_calls) == 1
        assert "boom" in msg_calls[0][1]
        assert msg_calls[0][2] == "Astra Assistant — Ошибка"
