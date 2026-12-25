"""Проверка комплектности поставки, лаунчеров и ветвления ядра (Приказ № 6, Neon 1).

Инварианты изоляции:
- Модульный loopback-only ``sys.addaudithook`` блокирует любые не-loopback сокеты и DNS.
- Реальные файлы в ``core/target/release`` и ``core/target/debug`` не требуются и не изменяются.
- Никакого запуска PyInstaller, сборки Rust, ``pip install``, копирования моделей,
  ключей, профиля владельца, микрофона или реальных окон Win32.
- Статический анализ и прогон ``AstraStandalone.spec`` с заглушками НЕ заменяют
  проверку собранного ``AstraStandalone.exe``.
"""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import ui_server  # noqa: E402

# ---------------------------------------------------------------------------
# Модульная блокировка любых не-loopback сетевых обращений
# ---------------------------------------------------------------------------
_ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False
_AUDIT_ENABLED = False


def _loopback_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _AUDIT_ENABLED:
        return
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        addr = args[1]
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} -> {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _enforce_loopback_only():
    global _AUDIT_INSTALLED, _AUDIT_ENABLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_audit_hook)
        _AUDIT_INSTALLED = True
    _AUDIT_ENABLED = True
    try:
        yield
    finally:
        _AUDIT_ENABLED = False


def _parse_spec_hiddenimports() -> set[str]:
    spec_text = (ROOT / "AstraStandalone.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_text, filename="AstraStandalone.spec")
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "hiddenimports":
            value = ast.literal_eval(node.value)
            assert isinstance(value, list) and all(isinstance(x, str) for x in value)
            return set(value)
    raise AssertionError("hiddenimports не найден в AstraStandalone.spec")


def _walk_app_imports(paths: list[Path]) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Разделяет импорты на верхнеуровневые (статические) и отложенные (внутри функций/классов)."""
    top_level: dict[str, set[str]] = {}
    deferred: dict[str, set[str]] = {}

    def visit(node: ast.AST, depth: int, rel: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            depth += 1
        if isinstance(node, ast.Import):
            for alias in node.names:
                bucket = deferred if depth > 0 else top_level
                bucket.setdefault(alias.name, set()).add(rel)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            bucket = deferred if depth > 0 else top_level
            bucket.setdefault(node.module, set()).add(rel)
        for child in ast.iter_child_nodes(node):
            visit(child, depth, rel)

    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=rel)
        visit(tree, 0, rel)
    return top_level, deferred


def _safe_find_spec(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _wsgi_get(app: Any, path: str) -> tuple[str, dict[str, str], bytes]:
    captured: dict[str, Any] = {}

    def start_response(status: str, headers: list[tuple[str, str]], exc_info=None):
        captured["status"] = status
        captured["headers"] = {k.lower(): v for k, v in headers}

    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": path,
        "SCRIPT_NAME": "",
        "QUERY_STRING": "",
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "80",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    body_iter = app(environ, start_response)
    try:
        body = b"".join(body_iter)
    finally:
        if hasattr(body_iter, "close"):
            body_iter.close()
    return captured["status"], captured["headers"], body


def _make_spec_sandbox(tmp_path: Path, *, with_release: bool, dll_bytes: bytes = b"v1", pyd_bytes: bytes = b"v1") -> Path:
    """Создаёт минимальную копию структуры проекта для безопасной проверки прелюдии spec."""
    sb = tmp_path / "sb"
    (sb / "ui" / "avatar").mkdir(parents=True)
    (sb / "ui" / "assets").mkdir(parents=True)
    (sb / "resources" / "silero").mkdir(parents=True)
    (sb / "resources" / "vision").mkdir(parents=True)
    (sb / "resources" / "models").mkdir(parents=True)
    (sb / "resources" / "icons").mkdir(parents=True)
    (sb / "ui" / "avatar" / "avatar.html").write_text("<html></html>", encoding="utf-8")
    (sb / "ui" / "assets" / "white_haired_girl.vrm").write_bytes(b"local-only")
    (sb / "resources" / "silero" / "silero_vad.onnx").write_bytes(b"vad")
    (sb / "resources" / "vision" / "object_detection_nanodet_2022nov.onnx").write_bytes(b"detector")
    (sb / "resources" / "vision" / "LICENSE").write_bytes(b"fixture")
    (sb / "resources" / "models" / "v5_6_ru.pt").write_bytes(b"tts")
    (sb / "resources" / "icons" / "astra-v2.ico").write_bytes(b"ico")
    (sb / "run_astra.py").write_text("def main(): return 0\n", encoding="utf-8")
    if with_release:
        rel = sb / "core" / "target" / "release"
        rel.mkdir(parents=True)
        (rel / "astra_core.dll").write_bytes(dll_bytes)
        (rel / "astra_core.pyd").write_bytes(pyd_bytes)
    return sb


def _exec_spec_in_subprocess(spec_root: Path, fake_api_version: Any, *, omit_api_version: bool = False) -> subprocess.CompletedProcess[str]:
    """Исполняет AstraStandalone.spec с заглушками PyInstaller/onnxruntime/astra_core в -I -B."""
    spec_path = ROOT / "AstraStandalone.spec"
    runner = f"""
import importlib.abc, importlib.machinery, json, pathlib, sys, types

root = pathlib.Path({str(spec_root)!r}).resolve()
pyd = (root / "core" / "target" / "release" / "astra_core.pyd").resolve()
omit = {omit_api_version!r}
api_ver = {fake_api_version!r}

# Заглушка PyInstaller.utils.hooks
pyi = types.ModuleType("PyInstaller")
pyi_utils = types.ModuleType("PyInstaller.utils")
pyi_hooks = types.ModuleType("PyInstaller.utils.hooks")
pyi_hooks.collect_data_files = lambda *a, **kw: []
pyi_hooks.collect_dynamic_libs = lambda *a, **kw: []
sys.modules.update({{
    "PyInstaller": pyi,
    "PyInstaller.utils": pyi_utils,
    "PyInstaller.utils.hooks": pyi_hooks,
}})

# Заглушка onnxruntime/capi/onnxruntime.dll
ort_dir = root / "_fake_ort"
(ort_dir / "capi").mkdir(parents=True, exist_ok=True)
(ort_dir / "capi" / "onnxruntime.dll").write_bytes(b"ort")
ort = types.ModuleType("onnxruntime")
ort.__file__ = str(ort_dir / "__init__.py")
ort.__spec__ = importlib.machinery.ModuleSpec("onnxruntime", loader=None, origin=ort.__file__)
sys.modules["onnxruntime"] = ort

# MetaPathFinder для astra_core, чтобы sys.path.insert(0, str(release)) находил нашу заглушку
class _FakeCoreLoader(importlib.abc.Loader):
    def create_module(self, spec):
        mod = types.ModuleType("astra_core")
        mod.__file__ = str(pyd)
        if not omit:
            mod.API_VERSION = api_ver
        return mod
    def exec_module(self, module):
        pass

class _FakeCoreFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "astra_core":
            return importlib.machinery.ModuleSpec("astra_core", _FakeCoreLoader(), origin=str(pyd))
        return None

sys.meta_path.insert(0, _FakeCoreFinder())

captured = {{}}
class _Analysis:
    def __init__(self, *args, **kwargs):
        self.datas = list(kwargs.get("datas", []))
        self.binaries = list(kwargs.get("binaries", []))
        self.pure = []
        self.scripts = []
        captured["datas"] = self.datas
        captured["binaries"] = self.binaries
        captured["hiddenimports"] = kwargs.get("hiddenimports", [])

ns = {{
    "__name__": "__main__",
    "SPECPATH": str(root),
    "Analysis": _Analysis,
    "PYZ": lambda pure: object(),
    "EXE": lambda *a, **kw: (captured.__setitem__("exe_icon", kw.get("icon")), object())[1],
    "COLLECT": lambda *a, **kw: (captured.__setitem__("final_datas", a[2]), object())[1],
}}
code = pathlib.Path({str(spec_path)!r}).read_text(encoding="utf-8")
exec(compile(code, "AstraStandalone.spec", "exec"), ns)
print(json.dumps({{
    "final_datas": [pathlib.Path(p).name for p, _ in captured["final_datas"]],
    "binaries": [pathlib.Path(p).name for p, _ in captured["binaries"]],
    "exe_icon": pathlib.Path(captured["exe_icon"]).name,
    "hidden_count": len(captured["hiddenimports"]),
}}))
"""
    return subprocess.run(
        [sys.executable, "-I", "-B", "-c", runner],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )


def _probe_core_ffi_in_subprocess(core_dir: Path | None, fake_api_version: Any, *, omit_api_version: bool = False) -> dict[str, Any]:
    """Проверяет core_ffi.streaming_core() и выбор PortableCore в Runtime без реального release/."""
    release_expr = repr(str(core_dir)) if core_dir is not None else "None"
    runner = f"""
import importlib.abc, importlib.machinery, json, pathlib, sys, types

sys.path.insert(0, {str(ROOT.parent)!r})
rel = {release_expr}
omit = {omit_api_version!r}
api_ver = {fake_api_version!r}

if rel is None:
    # Запрещаем случайный импорт реального astra_core / astra_core.dll из репозитория до импорта core_ffi
    _orig_exists = pathlib.Path.exists
    pathlib.Path.exists = lambda self: False if self.name in ("astra_core.pyd", "astra_core.dll") else _orig_exists(self)
    class _BlockCore(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path, target=None):
            if fullname == "astra_core":
                raise ImportError("no release build")
            return None
    sys.meta_path.insert(0, _BlockCore())
    import astra_assistant.app.core_ffi as core_ffi
else:
    pyd = pathlib.Path(rel) / "astra_core.pyd"
    class _Loader(importlib.abc.Loader):
        def create_module(self, spec):
            mod = types.ModuleType("astra_core")
            mod.__file__ = str(pyd)
            if not omit:
                mod.API_VERSION = api_ver
            return mod
        def exec_module(self, module):
            pass
    class _Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path, target=None):
            if fullname == "astra_core":
                return importlib.machinery.ModuleSpec("astra_core", _Loader(), origin=str(pyd))
            return None
    sys.meta_path.insert(0, _Finder())
    import astra_assistant.app.core_ffi as core_ffi

sc = core_ffi.streaming_core()
print(json.dumps({{
    "backend": core_ffi.get_backend_name(),
    "streaming_is_none": sc is None,
    "api_version": getattr(sc, "API_VERSION", None) if sc is not None else None,
}}))
"""
    res = subprocess.run(
        [sys.executable, "-I", "-B", "-c", runner],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip())


# ===========================================================================
# 1. Лаунчеры: статика + поведение с .venv и без .venv на кириллице и пробелах
# ===========================================================================
def test_launchers_static_no_legacy_python38_or_auto_install() -> None:
    run_bat = (ROOT / "run.bat").read_text(encoding="utf-8")
    assert 'set "ROOT_DIR=%~dp0"' in run_bat
    assert '".venv\\Scripts\\python.exe" -X utf8 run_astra.py %*' in run_bat
    assert 'call "%TARGET_BAT%" %*' in run_bat

    offline_bat = (ROOT / "AstraOffline.bat").read_text(encoding="utf-8")
    assert 'cd /d "%~dp0"' in offline_bat
    for expected in (
        'set "ASTRA_OFFLINE=1"',
        'set "ASTRA_ALLOW_CLOUD=0"',
        'set "ASTRA_STT=vosk"',
        'set "ASTRA_TTS=silero"',
        'set "HF_HUB_OFFLINE=1"',
        'set "TRANSFORMERS_OFFLINE=1"',
        'set "HF_HUB_DISABLE_TELEMETRY=1"',
        '".venv\\Scripts\\python.exe" -X utf8 run_astra.py %*',
    ):
        assert expected in offline_bat

    scripts_run = (ROOT / "scripts" / "run.bat").read_text(encoding="utf-8")
    assert '"%ASTRA_DIR%\\.venv\\Scripts\\python.exe" -X utf8 "%ASTRA_DIR%\\run_astra.py" %*' in scripts_run
    # Резервная ветка не должна ссылаться на устаревшие Python 3.8, pyttsx3, requirements.txt и build_core.bat,
    # а в исполняемых строках (кроме справочных echo) не должно быть pip install.
    for forbidden in ("3.8", "pyttsx3", "requirements.txt", "build_core.bat"):
        assert forbidden.casefold() not in scripts_run.casefold(), f"Устаревшая ссылка {forbidden!r} в scripts/run.bat"
    exec_lines = [
        ln.strip() for ln in scripts_run.splitlines()
        if ln.strip() and not ln.strip().casefold().startswith(("rem ", "echo "))
    ]
    assert not any("pip install" in ln.casefold() for ln in exec_lines), exec_lines
    for required in ("3.13", "requirements-streaming.txt", "SOURCE_SETUP.md", "win32crypt", "PIL", "aiohttp"):
        assert required in scripts_run, f"Отсутствует {required!r} в scripts/run.bat"

    run_astra = (ROOT / "run_astra.py").read_text(encoding="utf-8")
    ast.parse(run_astra, filename="run_astra.py")
    assert 'sys.modules["astra_assistant"] = pkg' in run_astra
    assert "def _maybe_reexec_in_venv" in run_astra
    assert "from astra_assistant.app.main import main" in run_astra


def test_launchers_with_and_without_venv_on_cyrillic_path(tmp_path: Path) -> None:
    app_root = tmp_path / "Тест Астра Пробел"
    (app_root / "scripts").mkdir(parents=True)
    (app_root / "app").mkdir(parents=True)
    ui_dir = app_root / "ui"
    (ui_dir / "avatar").mkdir(parents=True)
    (ui_dir / "assets").mkdir(parents=True)

    shutil.copy2(ROOT / "run.bat", app_root / "run.bat")
    shutil.copy2(ROOT / "AstraOffline.bat", app_root / "AstraOffline.bat")
    shutil.copy2(ROOT / "scripts" / "run.bat", app_root / "scripts" / "run.bat")
    shutil.copy2(ROOT / "run_astra.py", app_root / "run_astra.py")
    (app_root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (app_root / "app" / "main.py").write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "def main():\n"
        "    print(json.dumps({\n"
        "        'root': str(Path(__file__).resolve().parent.parent),\n"
        "        'argv': sys.argv[1:],\n"
        "        'offline': os.environ.get('ASTRA_OFFLINE'),\n"
        "    }, ensure_ascii=False))\n"
        "    return 0\n",
        encoding="utf-8",
    )
    for rel in ("avatar/avatar.html", "avatar/pc_bar.mjs", "avatar/pc_bar.css", "assets/astra-v2.png"):
        shutil.copy2(ROOT / "ui" / rel, ui_dir / rel)

    # --- Ветка БЕЗ .venv: заглушки py.bat/python.bat в начале PATH (никакой установки и замены окружения) ---
    stub_bin = tmp_path / "stub_bin"
    stub_bin.mkdir()
    sys32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")

    def run_no_venv(bat: str, stub_mode: str, args: list[str] = ()) -> subprocess.CompletedProcess[str]:
        log_file = tmp_path / f"stub-{bat.replace(os.sep, '_')}-{stub_mode}.log"
        # stub_mode: 'no313' | 'nodeps' | 'ok'
        if stub_mode == "no313":
            py_body = "@echo off\r\nexit /b 1\r\n"
        elif stub_mode == "nodeps":
            py_body = (
                "@echo off\r\n"
                "setlocal\r\n"
                f'echo %*>>"{log_file}"\r\n'
                'echo %* | findstr /C:"sys.version_info" >nul && exit /b 0\r\n'
                'echo %* | findstr /C:"print(" >nul && (echo Python 3.13.17 & exit /b 0)\r\n'
                'echo %* | findstr /C:"import webview" >nul && exit /b 1\r\n'
                "exit /b 1\r\n"
            )
        else:
            proxy = tmp_path / "py_proxy.py"
            proxy.write_text(
                "import subprocess, sys\n"
                "args = sys.argv[1:]\n"
                "if args and args[0] == '-3.13':\n"
                "    args = args[1:]\n"
                "raise SystemExit(subprocess.call([sys.executable, *args]))\n",
                encoding="utf-8",
            )
            py_body = (
                "@echo off\r\n"
                f'echo %*>>"{log_file}"\r\n'
                f'"{sys.executable}" "{proxy}" %*\r\n'
                "exit /b %errorlevel%\r\n"
            )
        (stub_bin / "py.bat").write_text(py_body, encoding="utf-8")
        (stub_bin / "python.bat").write_text("@echo off\r\nexit /b 1\r\n", encoding="utf-8")
        env = dict(os.environ)
        env["PATH"] = f"{stub_bin};{sys32}"
        env["ASTRA_NO_VENV_REEXEC"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            ["cmd", "/c", bat, *args],
            cwd=str(app_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )

    res_no313 = run_no_venv(r"scripts\run.bat", "no313")
    assert res_no313.returncode == 1
    assert "Python 3.13" in res_no313.stdout and "requirements-streaming.txt" in res_no313.stdout

    res_nodeps = run_no_venv(r"scripts\run.bat", "nodeps")
    assert res_nodeps.returncode == 1
    assert "requirements-streaming.txt" in res_nodeps.stdout
    assert "Automatic installation is disabled" in res_nodeps.stdout
    stub_log = (tmp_path / "stub-scripts_run.bat-nodeps.log").read_text(encoding="utf-8")
    assert "pip" not in stub_log.casefold()

    res_ok = run_no_venv(r"scripts\run.bat", "ok", ["--probe"])
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    payload_line = [ln for ln in res_ok.stdout.splitlines() if ln.strip().startswith("{")][-1]
    payload = json.loads(payload_line)
    assert Path(payload["root"]).resolve() == app_root.resolve()
    assert payload["argv"] == ["--probe"]

    res_off_missing = run_no_venv("AstraOffline.bat", "no313")
    assert res_off_missing.returncode == 1
    assert "Local environment missing" in res_off_missing.stdout

    # --- Ветка С .venv: только лёгкий python.exe (255 КБ) + pyvenv.cfg (5 строк), без копирования моделей ---
    venv_scripts = app_root / ".venv" / "Scripts"
    venv_scripts.mkdir(parents=True)
    shutil.copy2(ROOT / ".venv" / "Scripts" / "python.exe", venv_scripts / "python.exe")
    shutil.copy2(ROOT / ".venv" / "pyvenv.cfg", app_root / ".venv" / "pyvenv.cfg")

    env_venv = dict(os.environ)
    env_venv["PYTHONDONTWRITEBYTECODE"] = "1"
    for bat, expect_offline in (
        ("run.bat", None),
        (r"scripts\run.bat", None),
        ("AstraOffline.bat", "1"),
    ):
        res = subprocess.run(
            ["cmd", "/c", bat, "--probe"],
            cwd=str(app_root),
            env=env_venv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        assert res.returncode == 0, f"{bat}: {res.stdout}\n{res.stderr}"
        data = json.loads(res.stdout.strip().splitlines()[-1])
        assert Path(data["root"]).resolve() == app_root.resolve()
        assert data["argv"] == ["--probe"]
        if expect_offline is not None:
            assert data["offline"] == expect_offline

    # WSGI-раздача UI из пути с пробелами и кириллицей
    wsgi_app = ui_server.ui_application(ui_dir.resolve())
    for url_path, expected_mime in (
        (f"/{ui_server.UI_PREFIX}avatar/avatar.html", "text/html"),
        (f"/{ui_server.UI_PREFIX}avatar/pc_bar.mjs", "text/javascript"),
        (f"/{ui_server.UI_PREFIX}avatar/pc_bar.css", "text/css"),
    ):
        status, headers, body = _wsgi_get(wsgi_app, url_path)
        assert status.startswith("200") and expected_mime in headers.get("content-type", "")
        assert headers.get("cache-control") == "no-store" and len(body) > 0
    status, _, png = _wsgi_get(wsgi_app, f"/{ui_server.UI_PREFIX}assets/astra-v2.png")
    assert status.startswith("200") and png.startswith(b"\x89PNG\r\n\x1a\n")


# ===========================================================================
# 2. Временные сценарии ядра v0/v1/несовместимой пары и отказ упаковки spec
# ===========================================================================
def test_dual_core_branches_without_requiring_local_release_binaries(tmp_path: Path) -> None:
    api_rs = (ROOT / "core" / "src" / "api.rs").read_text(encoding="utf-8")
    assert 'm.add("API_VERSION", 1)?;' in api_rs
    export_block = re.search(r"export!\((.*?)\);", api_rs, re.S)
    assert export_block is not None
    exported = set(re.findall(r"\b([a-z_]+)\b", export_block.group(1)))
    # Проверяем только нужные контракты v1, без привязки к точному числу экспортов
    for fn in (
        "start_hub",
        "stop_hub",
        "publish",
        "read_event",
        "configure_capture",
        "set_speech_pause",
        "audio_error",
        "capture_running",
        "begin_playback",
        "write_pcm",
        "cancel_playback",
    ):
        assert fn in exported, f"В core/src/api.rs отсутствует {fn}"

    core_ffi_text = (ROOT / "app" / "core_ffi.py").read_text(encoding="utf-8")
    assert 'getattr(_CORE_PYO3, "API_VERSION", None) == 1' in core_ffi_text
    runtime_text = (ROOT / "app" / "runtime.py").read_text(encoding="utf-8")
    assert "from .portable_core import PortableCore" in runtime_text
    assert "self.core.start_hub(self.token)" in runtime_text
    assert "self.core.read_event" in runtime_text

    # (a) Нет release-библиотеки -> исходники идут в PortableCore, spec отказывает
    sb_missing = _make_spec_sandbox(tmp_path / "missing", with_release=False)
    res_missing = _exec_spec_in_subprocess(sb_missing, 1)
    assert res_missing.returncode != 0
    assert "FileNotFoundError" in res_missing.stderr
    ffi_missing = _probe_core_ffi_in_subprocess(None, None)
    assert ffi_missing["streaming_is_none"] is True and ffi_missing["backend"] == "mock"

    # (b) Несовместимая пара DLL/PYD -> spec отказывает
    sb_mismatch = _make_spec_sandbox(tmp_path / "mismatch", with_release=True, dll_bytes=b"dll-a", pyd_bytes=b"pyd-b")
    res_mismatch = _exec_spec_in_subprocess(sb_mismatch, 1)
    assert res_mismatch.returncode != 0
    assert "Mismatched native libraries" in res_mismatch.stderr

    # (c) Совпадающая пара, но неверный API_VERSION (None и 2) -> core_ffi отказывается, spec отказывает
    for label, api_ver, omit in (("none", None, True), ("v2", 2, False)):
        sb_bad = _make_spec_sandbox(tmp_path / f"bad_{label}", with_release=True, dll_bytes=b"same", pyd_bytes=b"same")
        res_bad = _exec_spec_in_subprocess(sb_bad, api_ver, omit_api_version=omit)
        assert res_bad.returncode != 0
        assert "Expected the release build of astra_core API v1" in res_bad.stderr
        ffi_bad = _probe_core_ffi_in_subprocess(sb_bad / "core" / "target" / "release", api_ver, omit_api_version=omit)
        assert ffi_bad["streaming_is_none"] is True

    # (d) Корректная совпадающая пара API_VERSION == 1 -> принимается core_ffi и прелюдией spec
    sb_ok = _make_spec_sandbox(tmp_path / "ok_v1", with_release=True, dll_bytes=b"valid-v1", pyd_bytes=b"valid-v1")
    res_ok = _exec_spec_in_subprocess(sb_ok, 1)
    assert res_ok.returncode == 0, res_ok.stderr
    info = json.loads(res_ok.stdout.strip())
    assert "astra_core.dll" in info["binaries"] and "astra_core.pyd" in info["binaries"]
    assert info["exe_icon"] == "astra-v2.ico"
    assert "white_haired_girl.vrm" not in [name.casefold() for name in info["final_datas"]]
    ffi_ok = _probe_core_ffi_in_subprocess(sb_ok / "core" / "target" / "release", 1)
    assert ffi_ok["streaming_is_none"] is False and ffi_ok["api_version"] == 1


# ===========================================================================
# 3. Реально необходимые UI-ресурсы, зависимости из AST и структура spec
# ===========================================================================
def test_ui_resource_graph_and_required_offline_assets() -> None:
    missing: list[tuple[str, str, str]] = []
    visited: set[Path] = set()
    queue: list[tuple[Path, dict[str, str], Path]] = [
        (ROOT / "ui" / "avatar" / "avatar.html", {}, ROOT / "ui" / "avatar"),
        (ROOT / "ui" / "dashboard" / "dashboard.html", {}, ROOT / "ui" / "dashboard"),
    ]
    while queue:
        current, active_map, page_dir = queue.pop(0)
        current = current.resolve()
        if current in visited or not current.exists():
            continue
        visited.add(current)
        if "vendor" in current.parts:
            continue
        text = current.read_text(encoding="utf-8", errors="replace")
        rel = current.relative_to(ROOT).as_posix()
        if current.suffix == ".html":
            imap = re.search(r'<script\s+type="importmap">(.*?)</script>', text, re.S)
            page_map = json.loads(imap.group(1)).get("imports", {}) if imap else active_map
            for ref in re.findall(r'(?:href|src)="([^"]+)"', text):
                if ref.startswith(("http:", "https:", "data:", "#", "javascript:")):
                    continue
                clean_ref = ref.split("?", 1)[0].split("#", 1)[0]
                target = (current.parent / clean_ref).resolve()
                if not target.exists():
                    missing.append((rel, ref, "MISSING"))
                elif target.suffix in (".js", ".mjs", ".css"):
                    queue.append((target, page_map, current.parent))
        elif current.suffix in (".js", ".mjs"):
            stripped = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
            stripped = re.sub(r"(?m)^\s*//.*$", "", stripped)
            refs = (
                *re.findall(r"""(?:from|import)\s+['"]([^'"]+)['"]""", stripped),
                *re.findall(r"""import\s*\(\s*['"]([^'"]+)['"]\s*\)""", stripped),
            )
            for ref in refs:
                if ref.startswith("."):
                    target = (current.parent / ref).resolve()
                    if not target.exists():
                        missing.append((rel, ref, "MISSING"))
                    else:
                        queue.append((target, active_map, page_dir))
                else:
                    mapped = active_map.get(ref)
                    if not mapped:
                        for prefix, replacement in active_map.items():
                            if prefix.endswith("/") and ref.startswith(prefix):
                                mapped = replacement + ref[len(prefix):]
                                break
                    if mapped:
                        target = (page_dir / mapped).resolve()
                        if not target.exists():
                            missing.append((rel, f"{ref} -> {mapped}", "MISSING"))
                    else:
                        missing.append((rel, ref, "UNMAPPED_BARE"))
    assert missing == [], f"Неразрешённые ссылки в UI: {missing}"

    avatar_html = (ROOT / "ui" / "avatar" / "avatar.html").read_text(encoding="utf-8")
    assert 'src="../assets/astra-v2.png"' in avatar_html
    assert 'href="./pc_bar.css"' in avatar_html
    assert (ROOT / "ui" / "assets" / "astra-v2.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    dashboard_js = (ROOT / "ui" / "dashboard" / "dashboard.js").read_text(encoding="utf-8")
    assert "window.addEventListener('astra-open-pc'" in dashboard_js

    for res_rel in (
        "resources/icons/astra-v2.ico",
        "resources/silero/silero_vad.onnx",
        "resources/vision/object_detection_nanodet_2022nov.onnx",
        "resources/vision/LICENSE",
        "resources/vosk/vosk-model-small-ru-0.22/am/final.mdl",
    ):
        assert (ROOT / res_rel).is_file(), f"Не найден обязательный ресурс: {res_rel}"
    assert any((ROOT / "resources" / "models" / name).is_file() for name in ("v5_6_ru.pt", "v5_ru.pt"))


def test_required_runtime_and_dynamic_modules_exist_and_spec_covers_groups() -> None:
    app_paths = sorted((ROOT / "app").rglob("*.py"))
    top_level, deferred = _walk_app_imports(app_paths)

    # Проверяем реальную классификацию: ключевые модули захвата/OCR/PC-Control отложены в функции
    assert "PIL" in deferred
    assert {"app/attachments.py", "app/pc_vision.py", "app/pc_windows.py"} <= deferred["PIL"]
    for winrt_mod in (
        "winrt.windows.globalization",
        "winrt.windows.graphics.imaging",
        "winrt.windows.media.ocr",
        "winrt.windows.storage.streams",
    ):
        assert winrt_mod in deferred
    assert {"bottle", "webview"} <= set(top_level)

    # Все реально необходимые для запуска из исходников Python-зависимости доступны в .venv
    for mod in (
        "PIL.Image", "PIL.ImageGrab", "PIL.ImageChops", "PIL.ImageOps",
        "PIL.ImageDraw", "PIL.ImageFont", "comtypes.client",
        "PIL.JpegImagePlugin", "PIL.PngImagePlugin", "PIL.WebPImagePlugin", "PIL.BmpImagePlugin",
        "winrt.windows.media.ocr", "winrt.windows.graphics.imaging",
        "winrt.windows.globalization", "winrt.windows.storage.streams",
        "win32gui", "win32api", "win32con", "win32process", "win32crypt",
        "bottle", "pypdf", "defusedxml.ElementTree", "onnxruntime", "numpy",
        "aiohttp", "psutil", "sounddevice", "vosk", "webview",
    ):
        assert _safe_find_spec(mod), f"Отсутствует зависимость в .venv: {mod}"

    # CLR-пространства имён приходят через pythonnet, а не как Python-пакеты
    for clr_ns in ("System.Drawing", "System.Windows.Forms", "Microsoft.Win32"):
        assert clr_ns in deferred and not _safe_find_spec(clr_ns)

    # В AstraStandalone.spec проверяем наличие ключевых групп без привязки к точному числу записей
    spec_text = (ROOT / "AstraStandalone.spec").read_text(encoding="utf-8")
    ast.parse(spec_text, filename="AstraStandalone.spec")
    hidden = _parse_spec_hiddenimports()
    assert any(m.startswith("winrt.") for m in hidden)
    assert any(m.startswith("PIL.") for m in hidden)
    assert {"comtypes.client", "PIL.ImageDraw", "PIL.ImageFont"} <= hidden
    assert {"win32gui", "win32api", "win32con", "win32process", "win32crypt"} <= hidden
    assert {"bottle", "pypdf", "defusedxml.ElementTree", "onnxruntime", "numpy"} <= hidden
    for pc_mod in (
        "astra_assistant.app.pc_commands",
        "astra_assistant.app.pc_control",
        "astra_assistant.app.pc_cursor",
        "astra_assistant.app.pc_independent",
        "astra_assistant.app.pc_vision",
        "astra_assistant.app.pc_windows",
        "astra_assistant.app.pc_win_input",
        "astra_assistant.app.attachments",
        "astra_assistant.app.overlay",
        "astra_assistant.app.ui_server",
    ):
        assert pc_mod in hidden
    assert '(str(root / "ui"), "ui")' in spec_text
    assert '!= "white_haired_girl.vrm"' in spec_text
    assert 'icon=str(root / "resources" / "icons" / "astra-v2.ico")' in spec_text
