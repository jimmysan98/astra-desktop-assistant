"""Tests for universal Windows app discovery, open-window matching, and window_action."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from astra_assistant.app import pc_app_discovery as disc
from astra_assistant.app import pc_windows
from astra_assistant.app.pc_commands import ControlError


# ---------------------------------------------------------------------------
# Helpers to craft real binary MS-SHLLINK (.lnk) files (zero COM/subprocesses)
# ---------------------------------------------------------------------------


def _build_lnk_linkinfo_ansi(target: str) -> bytes:
    header = bytearray(76)
    struct.pack_into("<I", header, 0, 0x4C)
    header[4:20] = disc._LNK_CLSID
    struct.pack_into("<I", header, 20, 0x00000002)  # HasLinkInfo

    vol_id = struct.pack("<IIII", 16, 3, 0, 0)  # minimal VolumeID (16 bytes)
    local_bytes = target.encode("mbcs" if os.name == "nt" else "utf-8") + b"\x00"
    suffix_bytes = b"\x00"
    hdr_size = 28
    vol_off = hdr_size
    local_off = vol_off + len(vol_id)
    suffix_off = local_off + len(local_bytes)
    info_size = suffix_off + len(suffix_bytes)
    link_info = (
        struct.pack("<IIIIIII", info_size, hdr_size, 0x01, vol_off, local_off, 0, suffix_off)
        + vol_id
        + local_bytes
        + suffix_bytes
    )
    return bytes(header) + link_info + struct.pack("<I", 0)


def _build_lnk_linkinfo_unicode(base: str, suffix: str = "") -> bytes:
    header = bytearray(76)
    struct.pack_into("<I", header, 0, 0x4C)
    header[4:20] = disc._LNK_CLSID
    struct.pack_into("<I", header, 20, 0x00000002 | 0x00000080)  # HasLinkInfo | IsUnicode

    vol_id = struct.pack("<IIII", 16, 3, 0, 0)
    ansi_base = b"\x00"
    ansi_suf = b"\x00"
    uni_base = base.encode("utf-16-le") + b"\x00\x00"
    uni_suf = suffix.encode("utf-16-le") + b"\x00\x00"
    hdr_size = 36
    vol_off = hdr_size
    ansi_base_off = vol_off + len(vol_id)
    ansi_suf_off = ansi_base_off + len(ansi_base)
    uni_base_off = ansi_suf_off + len(ansi_suf)
    uni_suf_off = uni_base_off + len(uni_base)
    info_size = uni_suf_off + len(uni_suf)
    link_info = (
        struct.pack(
            "<IIIIIIIII",
            info_size, hdr_size, 0x01, vol_off, ansi_base_off, 0, ansi_suf_off, uni_base_off, uni_suf_off,
        )
        + vol_id
        + ansi_base
        + ansi_suf
        + uni_base
        + uni_suf
    )
    return bytes(header) + link_info + struct.pack("<I", 0)


def _build_lnk_env_block(env_target: str) -> bytes:
    header = bytearray(76)
    struct.pack_into("<I", header, 0, 0x4C)
    header[4:20] = disc._LNK_CLSID
    struct.pack_into("<I", header, 20, 0x00000200 | 0x00000080)  # HasExpString | IsUnicode

    blk = bytearray(788)
    struct.pack_into("<II", blk, 0, 788, 0xA0000001)
    ansi = env_target.encode("ascii", errors="ignore")[:259]
    blk[8 : 8 + len(ansi)] = ansi
    uni = env_target.encode("utf-16-le")[:518]
    blk[268 : 268 + len(uni)] = uni
    return bytes(header) + bytes(blk) + struct.pack("<I", 0)


def _build_lnk_relative_path(rel_path: str) -> bytes:
    header = bytearray(76)
    struct.pack_into("<I", header, 0, 0x4C)
    header[4:20] = disc._LNK_CLSID
    struct.pack_into("<I", header, 20, 0x00000008 | 0x00000080)  # HasRelativePath | IsUnicode
    encoded = rel_path.encode("utf-16-le")
    return bytes(header) + struct.pack("<H", len(rel_path)) + encoded + struct.pack("<I", 0)


# ---------------------------------------------------------------------------
# 1. Binary .lnk parser tests
# ---------------------------------------------------------------------------


def test_binary_lnk_parser_reads_ansi_unicode_env_and_relative_paths(tmp_path, monkeypatch):
    exe1 = tmp_path / "Spotify.exe"
    exe1.write_bytes(b"MZ")
    lnk1 = tmp_path / "Spotify.lnk"
    lnk1.write_bytes(_build_lnk_linkinfo_ansi(str(exe1)))
    assert disc._parse_lnk_target(lnk1) == str(exe1)

    cyr_dir = tmp_path / "Программы"
    cyr_dir.mkdir()
    exe2 = cyr_dir / "obs64.exe"
    exe2.write_bytes(b"MZ")
    lnk2 = tmp_path / "OBS Studio.lnk"
    lnk2.write_bytes(_build_lnk_linkinfo_unicode(str(cyr_dir), "obs64.exe"))
    assert Path(disc._parse_lnk_target(lnk2)) == exe2

    env_dir = tmp_path / "EnvApp"
    env_dir.mkdir()
    exe3 = env_dir / "Antigravity.exe"
    exe3.write_bytes(b"MZ")
    monkeypatch.setenv("ASTRA_TEST_APP_ROOT", str(env_dir))
    lnk3 = tmp_path / "Antigravity.lnk"
    lnk3.write_bytes(_build_lnk_env_block(r"%ASTRA_TEST_APP_ROOT%\Antigravity.exe"))
    raw3 = disc._parse_lnk_target(lnk3)
    assert raw3 == r"%ASTRA_TEST_APP_ROOT%\Antigravity.exe"
    assert disc._is_safe_exe(raw3) == exe3

    sub = tmp_path / "sub"
    sub.mkdir()
    lnk4 = sub / "Relative.lnk"
    lnk4.write_bytes(_build_lnk_relative_path(r"..\Spotify.exe"))
    assert Path(disc._parse_lnk_target(lnk4)) == exe1

    # Corrupt / non-LNK files fail safely with None
    bad = tmp_path / "broken.lnk"
    bad.write_bytes(b"NOT_A_LNK")
    assert disc._parse_lnk_target(bad) is None


# ---------------------------------------------------------------------------
# 2. Discovery safety filters (Start Menu + App Paths + Cache)
# ---------------------------------------------------------------------------


def test_discover_installed_apps_filters_dangerous_scripts_uninstallers_and_merges(tmp_path):
    apps_dir = tmp_path / "apps"
    apps_dir.mkdir()
    menu = tmp_path / "StartMenu"
    menu.mkdir()

    def make_file(name: str) -> Path:
        p = apps_dir / name
        p.write_bytes(b"MZ")
        return p

    # Legitimate GUI apps
    obs_exe = make_file("obs64.exe")
    code_exe = make_file("Code.exe")
    word_exe = make_file("WINWORD.EXE")
    blender_exe = make_file("blender.exe")

    # Dangerous / excluded targets
    bad_files = [
        make_file("cmd.exe"),
        make_file("powershell.exe"),
        make_file("pwsh.exe"),
        make_file("regedit.exe"),
        make_file("taskmgr.exe"),
        make_file("keepassxc.exe"),
        make_file("1password.exe"),
        make_file("bitwarden.exe"),
        make_file("wscript.exe"),
        make_file("mshta.exe"),
        make_file("rundll32.exe"),
        make_file("regsvr32.exe"),
        make_file("git-bash.exe"),
        make_file("unins000.exe"),
        make_file("AppSetup.exe"),
        make_file("CrashReporter.exe"),
        make_file("Update.exe"),
        make_file("script.bat"),
        make_file("run.cmd"),
        make_file("tool.ps1"),
        make_file("macro.vbs"),
        make_file("installer.msi"),
    ]

    (menu / "OBS Studio.lnk").write_bytes(_build_lnk_linkinfo_unicode(str(obs_exe)))
    (menu / "Visual Studio Code.lnk").write_bytes(_build_lnk_linkinfo_unicode(str(code_exe)))
    # Shortcut names that must be skipped even when pointing to a safe .exe
    for skip_name in ("Uninstall Blender.lnk", "Удалить OBS.lnk", "Деинсталляция.lnk",
                      "README.lnk", "Help.lnk", "Справка.lnk", "Документация.lnk"):
        (menu / skip_name).write_bytes(_build_lnk_linkinfo_unicode(str(blender_exe)))
    # Dangerous target shortcuts
    for bf in bad_files:
        (menu / f"Run {bf.stem}.lnk").write_bytes(_build_lnk_linkinfo_unicode(str(bf)))
    # UNC path shortcut must be rejected
    (menu / "Remote.lnk").write_bytes(_build_lnk_linkinfo_unicode(r"\\evilserver\share\app.exe"))

    app_paths = {
        "WINWORD.EXE": str(word_exe),
        "Code.exe": str(code_exe),  # duplicates Start Menu -> must merge, keeping "Visual Studio Code"
        "blender.exe": str(blender_exe),
        "powershell.exe": str(apps_dir / "powershell.exe"),
        "missing.exe": str(apps_dir / "does_not_exist.exe"),
        "evil.bat": str(apps_dir / "script.bat"),
    }

    catalog = disc.discover_installed_apps(start_menu_dirs=[menu], app_paths=app_paths)
    stems = {item["stem"] for item in catalog}
    assert stems == {"obs64", "code", "winword", "blender"}

    by_stem = {item["stem"]: item for item in catalog}
    assert by_stem["code"]["name"] == "Visual Studio Code"
    assert "вс код" in by_stem["code"]["aliases"] and "vscode" in by_stem["code"]["aliases"]
    assert by_stem["code"]["launch"] == [str(code_exe)]
    assert "обс" in by_stem["obs64"]["aliases"]
    assert "ворд" in by_stem["winword"]["aliases"]
    assert "блендер" in by_stem["blender"]["aliases"]


def test_discover_cache_and_clear_cache(tmp_path, monkeypatch):
    disc.clear_cache()
    exe = tmp_path / "Spotify.exe"
    exe.write_bytes(b"MZ")
    menu = tmp_path / "Menu"
    menu.mkdir()
    (menu / "Spotify.lnk").write_bytes(_build_lnk_linkinfo_unicode(str(exe)))

    calls = {"n": 0}

    def fake_dirs():
        calls["n"] += 1
        return [menu]

    monkeypatch.setattr(disc, "_default_start_menu_dirs", fake_dirs)
    monkeypatch.setattr(disc, "_scan_registry_app_paths", lambda: [])

    first = disc.discover_installed_apps()
    second = disc.discover_installed_apps()
    assert calls["n"] == 1 and first == second and len(first) == 1
    disc.discover_installed_apps(force=True)
    assert calls["n"] == 2
    disc.clear_cache()
    disc.discover_installed_apps()
    assert calls["n"] == 3
    disc.clear_cache()


# ---------------------------------------------------------------------------
# 3. resolve_installed_app() — Russian aliases, idioms stop-list, ambiguity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("idiom", [
    "секрет", "тайна", "тайну", "душу", "глаза", "рот", "дверь", "тему",
    "вопрос", "книгу", "окно", "окна", "файл", "папку", "сайт", "вкладку",
    "страницу", "комнату", "комнате", "жизни", "теории", "истории", "памяти",
    "интернете", "компьютере", "диске", "экране", "музыку", "видео",
    "погоду", "время", "новости",
])
def test_resolve_installed_app_blocks_ordinary_russian_idioms(idiom):
    fake_catalog = (
        {"name": idiom.title(), "aliases": (idiom,), "exe": r"C:\Fake\app.exe", "stem": "app", "launch": [r"C:\Fake\app.exe"]},
        {"name": "Spotify", "aliases": ("spotify", "спотифай"), "exe": r"C:\Apps\Spotify.exe", "stem": "spotify", "launch": [r"C:\Apps\Spotify.exe"]},
    )
    assert disc.resolve_installed_app(idiom, catalog=fake_catalog) is None
    assert disc.resolve_installed_app(f"приложение {idiom}", catalog=fake_catalog) is None


def test_resolve_installed_app_aliases_declensions_and_ambiguity():
    catalog = (
        {"name": "OBS Studio", "aliases": ("obs studio", "obs64", "obs", "обс", "обс студио"), "exe": r"C:\OBS\obs64.exe", "stem": "obs64", "launch": [r"C:\OBS\obs64.exe"]},
        {"name": "Visual Studio Code", "aliases": ("visual studio code", "code", "vs code", "vscode", "вс код", "вижуал студио код"), "exe": r"C:\Code\Code.exe", "stem": "code", "launch": [r"C:\Code\Code.exe"]},
        {"name": "Spotify", "aliases": ("spotify", "спотифай"), "exe": r"C:\Spotify\Spotify.exe", "stem": "spotify", "launch": [r"C:\Spotify\Spotify.exe"]},
        {"name": "Blender", "aliases": ("blender", "блендер"), "exe": r"C:\Blender\blender.exe", "stem": "blender", "launch": [r"C:\Blender\blender.exe"]},
        {"name": "Antigravity", "aliases": ("antigravity", "антигравити"), "exe": r"C:\AG\Antigravity.exe", "stem": "antigravity", "launch": [r"C:\AG\Antigravity.exe"]},
        {"name": "7-Zip File Manager", "aliases": ("7-zip file manager", "7zfm", "7-zip", "7zip", "7 зип"), "exe": r"C:\7z\7zFM.exe", "stem": "7zfm", "launch": [r"C:\7z\7zFM.exe"]},
    )
    assert disc.resolve_installed_app("обс", catalog=catalog)["stem"] == "obs64"
    assert disc.resolve_installed_app("приложение «OBS Studio»", catalog=catalog)["stem"] == "obs64"
    assert disc.resolve_installed_app("вс код", catalog=catalog)["stem"] == "code"
    assert disc.resolve_installed_app("VSCode", catalog=catalog)["stem"] == "code"
    assert disc.resolve_installed_app("спотифай", catalog=catalog)["stem"] == "spotify"
    assert disc.resolve_installed_app("в Блендере", catalog=catalog)["stem"] == "blender"
    assert disc.resolve_installed_app("антигравити", catalog=catalog)["stem"] == "antigravity"
    assert disc.resolve_installed_app("7zip", catalog=catalog)["stem"] == "7zfm"
    # Ambiguous word "studio" matches both OBS Studio and Visual Studio Code -> None
    assert disc.resolve_installed_app("studio", catalog=catalog) is None
    # Unique whole word "visual" matches only Visual Studio Code
    assert disc.resolve_installed_app("visual", catalog=catalog)["stem"] == "code"
    # Unknown app -> None
    assert disc.resolve_installed_app("неизвестная программа", catalog=catalog) is None


# ---------------------------------------------------------------------------
# 4. match_open_window_app() — arbitrary open Windows desktop apps
# ---------------------------------------------------------------------------


def test_match_open_window_app_matches_arbitrary_apps_and_rejects_stop_words():
    rows = [
        {"id": 1, "pid": 101, "title": "OBS 30.1.2 - Profile: Main", "app": "obs64.exe"},
        {"id": 2, "pid": 102, "title": "Spotify Premium", "app": "Spotify.exe"},
        {"id": 3, "pid": 103, "title": "astra_assistant — Antigravity", "app": "Antigravity.exe"},
        {"id": 4, "pid": 104, "title": "main.py — Visual Studio Code", "app": "Code.exe"},
        {"id": 5, "pid": 105, "title": "Отчёт.docx — Word", "app": "WINWORD.EXE"},
        {"id": 6, "pid": 106, "title": "GNU Image Manipulation Program", "app": "gimp-2.10.exe"},
        {"id": 7, "pid": 107, "title": "Design System — Figma — Google Chrome", "app": "chrome.exe"},
    ]
    assert [r["id"] for r in disc.match_open_window_app("обс", rows)] == [1]
    assert [r["id"] for r in disc.match_open_window_app("OBS Studio", rows)] == [1]
    assert [r["id"] for r in disc.match_open_window_app("уже открытое окно Spotify", rows)] == [2]
    assert [r["id"] for r in disc.match_open_window_app("спотифай", rows)] == [2]
    assert [r["id"] for r in disc.match_open_window_app("антигравити", rows)] == [3]
    assert [r["id"] for r in disc.match_open_window_app("вс код", rows)] == [4]
    assert [r["id"] for r in disc.match_open_window_app("ворд", rows)] == [5]
    assert [r["id"] for r in disc.match_open_window_app("гимп", rows)] == [6]
    assert [r["id"] for r in disc.match_open_window_app("Figma", rows)] == [7]
    assert disc.match_open_window_app("секрет", rows) == []
    assert disc.match_open_window_app("окно", rows) == []


# ---------------------------------------------------------------------------
# 5. WindowsDesktop.window_action() — minimize / maximize / restore safety
# ---------------------------------------------------------------------------


def test_windows_desktop_window_action_valid_and_fail_closed():
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.independent = None
    desk.targets = {100: (10, 20, 1.0, "Spotify")}
    desk._hosted = {}
    desk._cloaked = lambda h: False
    desk.foreground = lambda: 999
    shown = []
    desk.gui = SimpleNamespace(
        error=OSError,
        IsWindow=lambda h: h == 100,
        IsWindowVisible=lambda h: h == 100,
        IsWindowEnabled=lambda h: h == 100,
        IsIconic=lambda h: True,  # restore MUST work on minimized windows
        GetWindowText=lambda h: "Spotify",
        ShowWindow=lambda h, cmd: shown.append((h, cmd)),
    )
    desk.process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (10, 20))

    cancel = threading.Event()
    assert desk.window_action(100, "minimize", cancel) == "minimize"
    assert desk.window_action(100, "maximize", cancel) == "maximize"
    assert desk.window_action(100, "restore", cancel) == "restore"
    assert shown == [(100, 6), (100, 3), (100, 9)]

    # Invalid operation -> ControlError, zero ShowWindow calls
    shown.clear()
    for bad_op in ("close", "kill", "", None):
        with pytest.raises(ControlError):
            desk.window_action(100, bad_op, cancel)
    assert not shown

    # Ungranted HWND -> ControlError
    with pytest.raises(ControlError, match="окно изменилось"):
        desk.window_action(999, "minimize", cancel)
    assert not shown

    # Cancelled event -> InterruptedError
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(InterruptedError):
        desk.window_action(100, "minimize", cancelled)
    assert not shown
