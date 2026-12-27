"""Compare our local Windows build with its sources and optionally run a smoke test.

Use the same venv used for PyInstaller. The smoke uses application code from
the verified PYZ, the bundled native engine and UI, and venv dependencies.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib.abc import Loader, MetaPathFinder
from importlib.util import module_from_spec, spec_from_file_location, spec_from_loader
import os
from pathlib import Path
import runpy
import sys
import tempfile

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "astra_assistant"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def check_bundle(folder):
    exe = folder / "AstraStandalone.exe"
    assets = folder / "_internal"
    archive = CArchiveReader(str(exe)).open_embedded_archive("PYZ.pyz")
    files = {}
    for name, entry in archive.toc.items():
        if name != PACKAGE and not name.startswith(PACKAGE + "."):
            continue
        stem = ROOT.joinpath(*name.split(".")[1:])
        source = stem / "__init__.py" if entry[0] == 1 else stem.with_suffix(".py")
        code = archive.extract(name)
        if code != compile(source.read_bytes(), code.co_filename, "exec", dont_inherit=True, optimize=0):
            raise ValueError(f"Stale application code in PYZ: {name}")
        files[name] = code
    required = {"clr", "clr_loader", "pythonnet", "webview", "vosk", "winrt.windows.media.ocr",
                "comtypes.client", "PIL.ImageDraw", "PIL.ImageFont"}
    required |= {PACKAGE + ".app." + n for n in (
        "pc_access", "pc_apps", "pc_app_discovery", "pc_commands", "pc_control", "pc_live", "command_bar", "pc_messages", "pc_notepad", "pc_vision", "pc_windows",
        "pc_win_input", "pc_independent", "pc_cursor", "live_stt", "runtime", "desktop_api", "desktop_intents", "assistant_services", "pipeline",
        "attachments", "displays", "local_vision", "ui_server", "overlay", "window_manager",
        "bridge", "main", "avatar_library",
    )}
    missing = required.difference(archive.toc)
    if missing:
        raise ValueError(f"Missing modules in PYZ: {sorted(missing)}")
    checked_ui = 0
    for path in (ROOT / "ui").rglob("*"):
        is_kujira = path.is_relative_to(ROOT / "ui/avatar/assets/characters") and path.suffix in {".png", ".webp", ".json"}
        if path.is_file() and (is_kujira or path.suffix.lower() in {".html", ".js", ".mjs", ".css", ".svg"}):
            if digest(path) != digest(assets / path.relative_to(ROOT)):
                raise ValueError(f"Stale UI file: {path.name}")
            checked_ui += 1
    release = ROOT / "core" / "target" / "release"
    hashes = {digest(directory / ("astra_core." + ext))
              for directory in (assets, release) for ext in ("dll", "pyd")}
    if len(hashes) != 1:
        raise ValueError("Mismatched native engine binaries")
    for item in ("pythonnet/runtime/Python.Runtime.dll", "vosk/libvosk.dll",
                 "resources/silero/silero_vad.onnx", "resources/vosk/vosk-model-small-ru-0.22/am/final.mdl",
                 "onnxruntime/capi/onnxruntime.dll"):
        if not (assets / item).stat().st_size:
            raise ValueError(f"Missing or empty file: {item}")
    if not any((assets / "winrt").glob("_winrt_windows_media_ocr*.pyd")):
        raise ValueError("Missing Windows OCR bindings")
    for filename in ("object_detection_nanodet_2022nov.onnx", "LICENSE"):
        path = Path("resources/vision") / filename
        if digest(ROOT / path) != digest(assets / path):
            raise ValueError(f"Stale or missing vision asset: {filename}")
    print(f"PASS | {len(files)} application modules and {checked_ui} UI files match the workspace")
    print(f"Native core SHA256 {next(iter(hashes))}")
    print(f"EXE SHA256 {digest(exe)}")
    return assets, files


class BundledApp(MetaPathFinder, Loader):
    def __init__(self, assets, files):
        self.assets, self.files = assets, files

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.files:
            package = Path(self.files[fullname].co_filename).name == "__init__.py"
            return spec_from_loader(fullname, self, is_package=package)
        if fullname.startswith(PACKAGE + "."):
            raise ImportError(f"Refusing to load a workspace copy of {fullname}")
        return None

    def exec_module(self, module):
        code = self.files[module.__name__]
        module.__file__ = str(self.assets / code.co_filename)
        exec(code, module.__dict__)


def smoke_test(assets, files, *, independent=False, microphone="", live=False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        os.environ.update(USERPROFILE=home, ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0")
        sys.meta_path.insert(0, BundledApp(assets, files))
        sys.frozen, sys._MEIPASS = True, str(assets)
        spec = spec_from_file_location("astra_core", assets / "astra_core.pyd")
        core = module_from_spec(spec)
        sys.modules["astra_core"] = core
        spec.loader.exec_module(core)
        assert core.LIVE_STT and core.API_VERSION == 1
        if live:
            smoke = str(ROOT / "scripts" / "live_bar_smoke.py")
            sys.argv = [smoke]
            runpy.run_path(smoke, run_name="__main__")
            assert sys.modules[PACKAGE + ".app.config"].UI_DIR == assets / "ui"
            assert Path(sys.modules[PACKAGE + ".app.command_bar"].__file__).is_relative_to(assets)
            print("PASS | packaged command bar, avatar, dashboard and native engine")
            return
        if independent:
            smoke = str(ROOT / "scripts" / "independent_input_smoke.py")
            sys.argv = [smoke]
            runpy.run_path(smoke, run_name="__main__")
            assert Path(sys.modules[PACKAGE + ".app.pc_independent"].__file__).is_relative_to(assets)
            print("PASS | real applications with packaged independent input code")
            return
        smoke = str(ROOT / "scripts" / "webview_smoke.py")
        sys.argv = [smoke, "--native", "--without-personal"]
        if microphone:
            sys.argv.extend(["--check-input", microphone])
        runpy.run_path(smoke, run_name="__main__")
        config = sys.modules[PACKAGE + ".app.config"]
        assert config.UI_DIR == assets / "ui" and Path(core.__file__).parent == assets
        print("PASS | offline WebView2 with packaged code, UI and astra_core")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="AstraStandalone directory from this local build")
    smoke = parser.add_mutually_exclusive_group()
    smoke.add_argument("--webview", action="store_true")
    smoke.add_argument("--live", action="store_true", help="Exercise the compact UI in hidden WebView2 windows")
    smoke.add_argument("--independent", action="store_true",
                       help="Open test windows in Calculator, Notepad and a disposable local Edge profile")
    parser.add_argument("--check-input", default="")
    args = parser.parse_args()
    assets, files = check_bundle(args.folder.resolve())
    if args.webview or args.independent or args.live:
        smoke_test(assets, files, independent=args.independent, microphone=args.check_input, live=args.live)
