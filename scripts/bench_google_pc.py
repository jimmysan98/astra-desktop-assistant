"""Autonomous, reproducible latency & load benchmark for Astra PC Control.

Scope & safety invariants:
- Strictly offline / local-only: installs a sys.addaudithook blocking any
  non-loopback socket or DNS call (no real network, no remote AI providers,
  no real API keys).
- Zero real OS input, zero real window manipulation, zero real screen capture,
  zero real global hooks, zero microphone I/O, zero edits to owner profile.
- Uses time.perf_counter_ns(), deterministic synthetic 1920x1080 & 3840x2160
  RGB images, a fake Win32/Desktop driver bound into the real Astra modules
  (app/pc_commands.py, app/pc_win_input.py, app/pc_windows.py, app/pc_vision.py,
  app/pc_control.py, app/pipeline.py, app/assistant_services.py, app/runtime.py,
  app/attachments.py, app/cloud_ai.py), and a local fake streaming model.
- Separates harness/stub overhead, excludes human confirmation wait and
  synthetic WAN latency from local-path timings, reports p50/p95/max/N/errors
  and machine parameters, and runs paired before/after optimization experiments
  without modifying app/ or weakening any safety checks.
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing, contextmanager, suppress
import ctypes as ct
from ctypes import wintypes as wt
import gc
import io
import json
import math
import os
from pathlib import Path
import platform
import queue
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from unittest.mock import patch
import uuid

import psutil
from PIL import Image, ImageChops, ImageDraw, ImageGrab, ImageOps

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import attachments, cloud_ai, pc_commands, pc_control, pc_vision, pc_win_input, pc_windows  # noqa: E402
from app.assistant_services import AssistantServices  # noqa: E402
from app.cloud_session import CloudSession  # noqa: E402
from app.contracts import PcmChunk  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402
from app.runtime import Runtime  # noqa: E402

ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
TEST_KEY = "fixture-pc-bench-key-never-real"
TARGET_HWND = 0x00123456
FOREIGN_HWND = 0x00999999
TARGET_TID = 4242
TARGET_PID = 8484
TARGET_FOCUS_HWND = 0x00123499
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WM_QUIT = 0x0012

_AUDIT_ENABLED = True


def _safety_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _AUDIT_ENABLED:
        return
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        address = args[1]
        host = address[0] if isinstance(address, tuple) and address else address
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} to {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup for {host!r}")
    elif event == "os.startfile":
        raise AssertionError(f"Blocked real os.startfile({args!r}) during benchmark")


def _stats_ns(samples_ns: list[int], errors: int = 0) -> dict[str, Any]:
    if not samples_ns:
        return {
            "n": 0,
            "errors": errors,
            "min_ms": None,
            "p50_ms": None,
            "p95_ms": None,
            "max_ms": None,
            "mean_ms": None,
        }
    ordered = sorted(samples_ns)
    n = len(ordered)
    to_ms = lambda ns: round(ns / 1_000_000.0, 4)
    p50_ns = statistics.median(ordered)
    p95_ns = ordered[max(0, math.ceil(n * 0.95) - 1)]
    return {
        "n": n,
        "errors": errors,
        "min_ms": to_ms(ordered[0]),
        "p50_ms": to_ms(p50_ns),
        "p95_ms": to_ms(p95_ns),
        "max_ms": to_ms(ordered[-1]),
        "mean_ms": to_ms(statistics.fmean(ordered)),
    }


def _cpu_brand() -> str:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if isinstance(val, str) and val.strip():
                    return val.strip()
        except OSError:
            pass
    return platform.processor() or "unknown"


def _measure_windows_timer_granularity() -> dict[str, Any]:
    ev = threading.Event()
    samples_ns: list[int] = []
    for _ in range(25):
        t0 = time.perf_counter_ns()
        ev.wait(0.001)
        samples_ns.append(time.perf_counter_ns() - t0)
    return _stats_ns(samples_ns)


def collect_machine_info() -> dict[str, Any]:
    import PIL
    try:
        import importlib.metadata as meta

        pywin32_ver = meta.version("pywin32")
    except Exception:
        pywin32_ver = "unknown"
    vm = psutil.virtual_memory()
    freq = psutil.cpu_freq()
    pc_modules = sorted(p.name for p in (ROOT / "app").glob("pc_*.py"))
    return {
        "os": platform.platform(),
        "windows_build": getattr(sys.getwindowsversion(), "build", None) if os.name == "nt" else None,
        "cpu_model": _cpu_brand(),
        "cpu_logical": psutil.cpu_count(logical=True),
        "cpu_physical": psutil.cpu_count(logical=False),
        "cpu_max_mhz": round(freq.max, 1) if freq else None,
        "ram_total_gb": round(vm.total / (1024**3), 2),
        "ram_available_gb": round(vm.available / (1024**3), 2),
        "python": sys.version.split()[0],
        "pillow": PIL.__version__,
        "psutil": psutil.__version__,
        "pywin32": pywin32_ver,
        "astra_offline": os.getenv("ASTRA_OFFLINE", ""),
        "temp_userprofile": os.getenv("USERPROFILE", ""),
        "discovered_pc_modules": pc_modules,
        "event_wait_1ms_granularity": _measure_windows_timer_granularity(),
    }


def make_synthetic_frame(width: int, height: int) -> Image.Image:
    """Deterministic desktop-like RGB image with realistic JPEG entropy."""
    img = Image.new("RGB", (width, height), (28, 32, 40))
    draw = ImageDraw.Draw(img)
    # Title bar & sidebar
    title_h = max(36, height // 24)
    side_w = max(220, width // 6)
    draw.rectangle((0, 0, width - 1, title_h), fill=(40, 46, 58))
    draw.rectangle((0, title_h, side_w, height - 1), fill=(34, 39, 49))
    # High-contrast toolbar buttons
    btn_w = max(90, width // 18)
    for i in range(8):
        x0 = side_w + 20 + i * (btn_w + 14)
        if x0 + btn_w < width - 20:
            color = (64 + (i * 19) % 120, 110 + (i * 23) % 100, 185 - (i * 11) % 90)
            draw.rounded_rectangle((x0, title_h + 14, x0 + btn_w, title_h + 48), radius=6, fill=color)
    # Content cards and simulated lines of text / table grid
    cols = 3
    card_top = title_h + 70
    card_w = (width - side_w - 80) // cols
    card_h = (height - card_top - 60) // 2
    for row in range(2):
        for col in range(cols):
            x0 = side_w + 20 + col * (card_w + 20)
            y0 = card_top + row * (card_h + 20)
            draw.rectangle((x0, y0, x0 + card_w, y0 + card_h), fill=(46, 52, 64), outline=(86, 98, 120), width=2)
            # Simulated text bars & checkboxes inside each card
            line_step = max(14, card_h // 16)
            for ln in range(1, 14):
                ly = y0 + ln * line_step
                if ly + 6 >= y0 + card_h - 10:
                    break
                seg_w = int((card_w - 40) * (0.35 + ((ln * 37 + col * 17 + row * 13) % 60) / 100.0))
                shade = 170 + ((ln * 29 + col * 41) % 75)
                draw.rectangle((x0 + 18, ly, x0 + 18 + seg_w, ly + 5), fill=(shade, shade - 10, shade - 20))
    # Fine grid overlay in bottom-right card for realistic high-frequency detail
    gx0 = side_w + 20 + 2 * (card_w + 20)
    gy0 = card_top + (card_h + 20)
    for x in range(gx0 + 8, gx0 + card_w - 8, 16):
        draw.line((x, gy0 + 8, x, gy0 + card_h - 8), fill=(72, 82, 102), width=1)
    for y in range(gy0 + 8, gy0 + card_h - 8, 16):
        draw.line((gx0 + 8, y, gx0 + card_w - 8, y), fill=(72, 82, 102), width=1)
    return img


# ---------------------------------------------------------------------------
# Fake Win32 environment wired into real WinInput and WindowsDesktop
# ---------------------------------------------------------------------------

class FakeWin32Error(Exception):
    pass


class FakeWin32Env:
    """In-memory deterministic Win32 desktop model for safe benchmarking."""

    def __init__(self, width: int = 1920, height: int = 1080, *, extra_windows: int = 24):
        self.width = width
        self.height = height
        self.left = 0
        self.top = 0
        self.target_hwnd = TARGET_HWND
        self.foreground_hwnd = TARGET_HWND
        self.focus_hwnd = TARGET_FOCUS_HWND
        self.window_title = "Блокнот — Тестовый документ"
        self.cursor_pos = (0, 0)
        self.window_rect = (0, 0, width, height)
        self.client_rect = (0, 0, width, height)
        self.client_origin = (0, 0)
        self.window_from_point_hwnd = TARGET_HWND
        self.held_keys: set[int] = set()
        self.extra_windows = extra_windows

        # Instrumentation & safety counters
        self.events: list[dict[str, Any]] = []
        self.syscalls: dict[str, int] = {}
        self.cancel_event: threading.Event | None = None
        self.cancel_set_ns: int | None = None
        self.actions_after_cancel_non_cleanup: int = 0
        self.foreign_window_inputs: int = 0
        self.first_send_ns: int | None = None
        self.on_send_input = None  # optional hook(env, index, event_dict)
        self.getmessage_extra_args_seen: int = 0

        # Hook thread message loop emulation
        self._hook_lock = threading.Lock()
        self._next_hook = 100
        self._hooks: dict[int, tuple[int, Any]] = {}
        self._thread_queues: dict[int, queue.Queue] = {}
        self._dpi_context = -1

    def reset_counters(self) -> None:
        self.events.clear()
        self.syscalls.clear()
        self.cancel_event = None
        self.cancel_set_ns = None
        self.actions_after_cancel_non_cleanup = 0
        self.foreign_window_inputs = 0
        self.first_send_ns = None
        self.on_send_input = None
        self.foreground_hwnd = self.target_hwnd
        self.window_from_point_hwnd = self.target_hwnd
        self.focus_hwnd = TARGET_FOCUS_HWND

    def bump(self, name: str) -> None:
        self.syscalls[name] = self.syscalls.get(name, 0) + 1

    def thread_queue(self, tid: int) -> queue.Queue:
        with self._hook_lock:
            q = self._thread_queues.get(tid)
            if q is None:
                q = queue.Queue()
                self._thread_queues[tid] = q
            return q

    def inject_external_hook_event(self, *, kind: int = 14, flags: int = 0, tag: int = 0) -> int:
        """Simulate user keyboard (13) or mouse (14) input entering the active hook."""
        t_ns = time.perf_counter_ns()
        with self._hook_lock:
            matching = [(hid, proc) for hid, (k, proc) in self._hooks.items() if k == kind]
        if not matching:
            raise RuntimeError(f"No active fake hook of kind {kind}")
        if kind == 13:
            struct = pc_win_input._KeyOrigin(flags=flags, time=0, tag=tag)
        else:
            struct = pc_win_input._MouseOrigin(flags=flags, time=0, tag=tag)
        ptr = ct.addressof(struct)
        for _hid, proc in matching:
            proc(0, 0x0200 if kind == 14 else 0x0100, ptr)
        return t_ns


class FakeWin32Api:
    def __init__(self, env: FakeWin32Env):
        self.env = env

    def GetModuleHandle(self, _name: Any) -> int:
        self.env.bump("GetModuleHandle")
        return 0x400000

    def GetAsyncKeyState(self, vk: int) -> int:
        self.env.bump("GetAsyncKeyState")
        return -32768 if vk in self.env.held_keys else 0

    def GetSystemMetrics(self, idx: int) -> int:
        self.env.bump("GetSystemMetrics")
        return {76: self.env.left, 77: self.env.top, 78: self.env.width, 79: self.env.height}[idx]

    def GetCursorPos(self) -> tuple[int, int]:
        self.env.bump("GetCursorPos")
        return self.env.cursor_pos

    def MonitorFromWindow(self, hwnd: int, _flags: int) -> int:
        self.env.bump("MonitorFromWindow")
        return 0x10001

    def GetMonitorInfo(self, _mon: int) -> dict[str, tuple[int, int, int, int]]:
        self.env.bump("GetMonitorInfo")
        return {"Monitor": (self.env.left, self.env.top, self.env.left + self.env.width, self.env.top + self.env.height)}


class FakeWin32User:
    def __init__(self, env: FakeWin32Env):
        self.env = env

    def SetThreadDpiAwarenessContext(self, ctx: int) -> int:
        self.env.bump("SetThreadDpiAwarenessContext")
        prev = self.env._dpi_context
        self.env._dpi_context = ctx
        return prev

    def GetLastActivePopup(self, hwnd: int) -> int:
        return hwnd

    def GetGUIThreadInfo(self, tid: int, info_ptr: Any) -> int:
        self.env.bump("GetGUIThreadInfo")
        obj = info_ptr._obj
        obj.active = self.env.foreground_hwnd
        obj.focus = self.env.focus_hwnd
        return 1

    def ShowWindowAsync(self, hwnd: int, cmd: int) -> int:
        self.env.bump("ShowWindowAsync")
        return 1

    def PeekMessageW(self, _msg_ptr: Any, _hwnd: Any, _fmin: int, _fmax: int, _rem: int) -> int:
        self.env.bump("PeekMessageW")
        tid = threading.get_native_id()
        self.env.thread_queue(tid)
        return 0

    def SetWindowsHookExW(self, kind: int, proc: Any, _hmod: int, _tid: int) -> int:
        self.env.bump("SetWindowsHookExW")
        with self.env._hook_lock:
            self.env._next_hook += 1
            hid = self.env._next_hook
            self.env._hooks[hid] = (kind, proc)
            return hid

    def UnhookWindowsHookEx(self, hid: int) -> int:
        self.env.bump("UnhookWindowsHookEx")
        with self.env._hook_lock:
            self.env._hooks.pop(hid, None)
        return 1

    def CallNextHookEx(self, _hhk: Any, _code: int, _wparam: int, _lparam: int) -> int:
        self.env.bump("CallNextHookEx")
        return 0

    def GetMessageW(self, msg_ptr: Any, _hwnd: Any, _fmin: int, _fmax: int, *extra: Any) -> int:
        self.env.bump("GetMessageW")
        if extra:
            self.env.getmessage_extra_args_seen += len(extra)
        tid = threading.get_native_id()
        q = self.env.thread_queue(tid)
        msg_code = q.get()
        if msg_code == WM_QUIT:
            return 0
        msg_ptr._obj.message = msg_code
        return 1

    def DispatchMessageW(self, _msg_ptr: Any) -> int:
        self.env.bump("DispatchMessageW")
        return 0

    def PostThreadMessageW(self, tid: int, msg: int, _wparam: int, _lparam: int) -> int:
        self.env.bump("PostThreadMessageW")
        self.env.thread_queue(tid).put(msg)
        return 1

    def SendInput(self, count: int, array: Any, _size: int) -> int:
        now_ns = time.perf_counter_ns()
        self.env.bump("SendInput")
        if self.env.first_send_ns is None:
            self.env.first_send_ns = now_ns
        if self.env.foreground_hwnd != self.env.target_hwnd:
            self.env.foreign_window_inputs += 1
        for i in range(count):
            ev = array[i]
            if ev.kind == 0:
                m = ev.event.mouse
                flags = int(m.flags)
                if (flags & (MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_MOVE)) == (MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_MOVE):
                    px = self.env.left + (int(m.x) * self.env.width) // 65536
                    py = self.env.top + (int(m.y) * self.env.height) // 65536
                    self.env.cursor_pos = (px, py)
                rec = {"kind": "mouse", "flags": flags, "x": int(m.x), "y": int(m.y),
                       "data": int(m.data), "tag": int(m.tag), "ts_ns": now_ns}
                is_cleanup = flags == MOUSEEVENTF_LEFTUP
            else:
                k = ev.event.key
                flags = int(k.flags)
                rec = {"kind": "key", "vk": int(k.vk), "scan": int(k.scan),
                       "flags": flags, "tag": int(k.tag), "ts_ns": now_ns}
                is_cleanup = bool(flags & 2)  # KEYEVENTF_KEYUP
            if self.env.cancel_event is not None and self.env.cancel_event.is_set() and not is_cleanup:
                self.env.actions_after_cancel_non_cleanup += 1
            self.env.events.append(rec)
            if self.env.on_send_input is not None:
                self.env.on_send_input(self.env, len(self.env.events), rec)
        return count


class FakeWin32Gui:
    error = FakeWin32Error

    def __init__(self, env: FakeWin32Env):
        self.env = env

    def EnumWindows(self, callback: Any, param: Any) -> None:
        self.env.bump("EnumWindows")
        callback(self.env.target_hwnd, param)
        for idx in range(self.env.extra_windows):
            callback(0x00200000 + idx, param)

    def IsWindowVisible(self, _hwnd: int) -> bool:
        self.env.bump("IsWindowVisible")
        return True

    def IsWindowEnabled(self, _hwnd: int) -> bool:
        self.env.bump("IsWindowEnabled")
        return True

    def IsWindow(self, _hwnd: int) -> bool:
        self.env.bump("IsWindow")
        return True

    def IsIconic(self, _hwnd: int) -> bool:
        self.env.bump("IsIconic")
        return False

    def GetWindowLong(self, _hwnd: int, _index: int) -> int:
        self.env.bump("GetWindowLong")
        return 0

    def GetWindowText(self, hwnd: int) -> str:
        self.env.bump("GetWindowText")
        if hwnd == self.env.target_hwnd:
            return self.env.window_title
        return f"Окно приложения #{hwnd & 0xFF}"

    def GetClassName(self, _hwnd: int) -> str:
        self.env.bump("GetClassName")
        return "Notepad"

    def GetForegroundWindow(self) -> int:
        self.env.bump("GetForegroundWindow")
        return self.env.foreground_hwnd

    def SetForegroundWindow(self, hwnd: int) -> int:
        self.env.bump("SetForegroundWindow")
        self.env.foreground_hwnd = hwnd
        return 1

    def ClientToScreen(self, _hwnd: int, _pt: tuple[int, int]) -> tuple[int, int]:
        self.env.bump("ClientToScreen")
        x, y = self.env.client_origin
        return x + _pt[0], y + _pt[1]

    def GetClientRect(self, _hwnd: int) -> tuple[int, int, int, int]:
        self.env.bump("GetClientRect")
        return self.env.client_rect

    def GetWindowRect(self, _hwnd: int) -> tuple[int, int, int, int]:
        self.env.bump("GetWindowRect")
        return self.env.window_rect

    def WindowFromPoint(self, _pt: tuple[int, int]) -> int:
        self.env.bump("WindowFromPoint")
        return self.env.window_from_point_hwnd

    def GetAncestor(self, hwnd: int, _flags: int) -> int:
        self.env.bump("GetAncestor")
        return hwnd


class FakeWin32Process:
    def __init__(self, env: FakeWin32Env):
        self.env = env

    def GetWindowThreadProcessId(self, hwnd: int) -> tuple[int, int]:
        self.env.bump("GetWindowThreadProcessId")
        if hwnd == self.env.target_hwnd:
            return (TARGET_TID, TARGET_PID)
        # Group synthetic windows across 6 distinct PIDs to mimic real multi-window apps
        return (5000 + (hwnd & 0xFF), 9000 + (hwnd % 6))


def build_fake_win_input(env: FakeWin32Env) -> pc_win_input.WinInput:
    wi = object.__new__(pc_win_input.WinInput)
    wi.api = FakeWin32Api(env)
    wi.tag = 0x5A5A5A5A
    wi.user = FakeWin32User(env)
    wi.callback_type = lambda fn: fn
    return wi


def build_fake_desktop(env: FakeWin32Env, *, pre_register_target: bool = True) -> pc_windows.WindowsDesktop:
    desk = object.__new__(pc_windows.WindowsDesktop)
    desk.gui = FakeWin32Gui(env)
    desk.process = FakeWin32Process(env)
    desk.input = build_fake_win_input(env)
    desk.user = desk.input.user
    desk.targets = {}
    if pre_register_target:
        desk.targets[env.target_hwnd] = (TARGET_TID, TARGET_PID, 1700000000.0, env.window_title)
    return desk


class _FakePsutilProcess:
    def __init__(self, pid: int):
        self._pid = pid

    def name(self) -> str:
        return "notepad.exe" if self._pid == TARGET_PID else f"app{self._pid % 6}.exe"

    def create_time(self) -> float:
        return 1700000000.0


class FakeVisionDriver:
    """Fast pre-allocated frame provider for pure pc_vision benchmarks."""

    def __init__(self, width: int, height: int):
        self.area_rect = (0, 0, width, height)
        self.field_hwnd = TARGET_FOCUS_HWND
        self.frame_queue: list[Image.Image] = []
        self.capture_calls = 0

    def push_frame(self, img: Image.Image) -> None:
        self.frame_queue.append(img)

    def field(self, _hwnd: int) -> int:
        return self.field_hwnd

    def capture(self, _hwnd: int, cancel: threading.Event) -> tuple[Image.Image, tuple[int, int, int, int]]:
        if cancel.is_set():
            raise InterruptedError
        self.capture_calls += 1
        return self.frame_queue.pop(), self.area_rect


# ---------------------------------------------------------------------------
# Section 0: Harness / stub overhead
# ---------------------------------------------------------------------------

def bench_harness_overhead(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    # 1. perf_counter_ns pair
    ns_timer: list[int] = []
    for _ in range(2000):
        t0 = time.perf_counter_ns()
        t1 = time.perf_counter_ns()
        ns_timer.append(t1 - t0)

    # 2. FakeWin32User.SendInput raw call
    env = FakeWin32Env(1920, 1080)
    wi = build_fake_win_input(env)
    ev = wi._key(13, 0)
    arr = (pc_win_input._Input * 1)(ev)
    ns_send: list[int] = []
    for _ in range(1000):
        env.events.clear()
        t0 = time.perf_counter_ns()
        wi.user.SendInput(1, arr, ct.sizeof(pc_win_input._Input))
        ns_send.append(time.perf_counter_ns() - t0)

    # 3. PIL.Image.copy() overhead (kept OUTSIDE timed observe/recheck via pre-allocation)
    ns_copy_1080: list[int] = []
    for _ in range(30):
        t0 = time.perf_counter_ns()
        c = img_1080.copy()
        ns_copy_1080.append(time.perf_counter_ns() - t0)
        c.close()

    ns_copy_4k: list[int] = []
    for _ in range(20):
        t0 = time.perf_counter_ns()
        c = img_4k.copy()
        ns_copy_4k.append(time.perf_counter_ns() - t0)
        c.close()

    # 4. Cross-thread threading.Event.set() -> Event.wait() wakeup
    ns_wakeup: list[int] = []
    for _ in range(80):
        gate = threading.Event()
        ready = threading.Event()
        t_set_box = [0]
        t_wake_box = [0]

        def waiter():
            ready.set()
            gate.wait(2.0)
            t_wake_box[0] = time.perf_counter_ns()

        th = threading.Thread(target=waiter, daemon=True)
        th.start()
        ready.wait(1.0)
        t_set_box[0] = time.perf_counter_ns()
        gate.set()
        th.join(1.0)
        ns_wakeup.append(max(0, t_wake_box[0] - t_set_box[0]))

    # 5. Fake async CloudSession (0 ms stub stream)
    async def _measure_fake_cloud() -> list[int]:
        async def stub_stream(_provider, _model, _key, _messages):
            yield '{"action":"done","text":"Ок"}'

        sess = CloudSession(stream_fn=stub_stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
        out_ns: list[int] = []
        with patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}):
            try:
                for i in range(60):
                    t0 = time.perf_counter_ns()
                    buf = []
                    async with aclosing(
                        sess.stream(
                            turn_id=f"stub-{i}",
                            thread_id="t1",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=[{"role": "user", "content": "ping"}],
                        )
                    ) as s:
                        async for tok in s:
                            buf.append(tok)
                    out_ns.append(time.perf_counter_ns() - t0)
                    assert "".join(buf) == '{"action":"done","text":"Ок"}'
            finally:
                await sess.aclose()
        return out_ns

    ns_cloud = asyncio.run(_measure_fake_cloud())

    return {
        "perf_counter_ns_pair": _stats_ns(ns_timer),
        "fake_send_input_call": _stats_ns(ns_send),
        "image_copy_1920x1080": _stats_ns(ns_copy_1080),
        "image_copy_3840x2160": _stats_ns(ns_copy_4k),
        "cross_thread_event_wakeup": _stats_ns(ns_wakeup),
        "fake_cloud_session_0ms_stream": _stats_ns(ns_cloud),
        "note": (
            "PIL.Image.copy() is executed before t0 via pre-allocated queues in "
            "frame preparation benchmarks so stub copying does not inflate observe/recheck."
        ),
    }


# ---------------------------------------------------------------------------
# Section 1: Cold start (fresh isolated child processes + warm watch lifecycle)
# ---------------------------------------------------------------------------

def _run_cold_child(snippet: str, runs: int = 7) -> dict[str, Any]:
    samples_ns: list[int] = []
    errors = 0
    env = os.environ.copy()
    env["ASTRA_OFFLINE"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    code = (
        "import time\n"
        "t0 = time.perf_counter_ns()\n"
        f"{snippet}\n"
        "print(time.perf_counter_ns() - t0)\n"
    )
    for _ in range(runs):
        try:
            res = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", code],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            samples_ns.append(int(res.stdout.strip().splitlines()[-1]))
        except Exception:
            errors += 1
    return _stats_ns(samples_ns, errors=errors)


def bench_cold_start() -> dict[str, Any]:
    # Pure passive imports & passive WinDLL prototype setup (zero hooks, zero input, zero capture)
    import_pc_stack = _run_cold_child(
        "import app.pc_commands, app.pc_win_input, app.pc_windows, app.pc_vision, app.pc_control"
    )
    import_pc_plus_pil = _run_cold_child(
        "import app.pc_commands, app.pc_win_input, app.pc_windows, app.pc_vision, app.pc_control; "
        "from PIL import Image, ImageChops, ImageGrab"
    )
    init_windows_desktop = _run_cold_child(
        "from app.pc_windows import WindowsDesktop; d = WindowsDesktop()"
    )
    import_pipeline_services = _run_cold_child(
        "import app.pipeline, app.assistant_services, app.runtime, app.desktop_api"
    )

    # Warm WinInput.watch() enter+exit thread handshake on fake user32
    env = FakeWin32Env(1920, 1080)
    wi = build_fake_win_input(env)
    ns_watch_enter: list[int] = []
    ns_watch_total: list[int] = []
    errors = 0
    for _ in range(40):
        cancel = threading.Event()
        try:
            t0 = time.perf_counter_ns()
            with wi.watch(cancel):
                t_enter = time.perf_counter_ns()
            t_exit = time.perf_counter_ns()
            ns_watch_enter.append(t_enter - t0)
            ns_watch_total.append(t_exit - t0)
        except Exception:
            errors += 1

    # Warm WindowsDesktop() repeated constructor cost (matches PCControl._execute line 156)
    ns_desk_ctor: list[int] = []
    for _ in range(40):
        t0 = time.perf_counter_ns()
        _d = pc_windows.WindowsDesktop()
        ns_desk_ctor.append(time.perf_counter_ns() - t0)

    return {
        "cold_child_import_pc_stack": import_pc_stack,
        "cold_child_import_pc_plus_pil": import_pc_plus_pil,
        "cold_child_init_windows_desktop": init_windows_desktop,
        "cold_child_import_pipeline_services": import_pipeline_services,
        "warm_windows_desktop_ctor_passive": _stats_ns(ns_desk_ctor),
        "warm_win_input_watch_enter_fake_user32": _stats_ns(ns_watch_enter, errors=errors),
        "warm_win_input_watch_enter_exit_fake_user32": _stats_ns(ns_watch_total, errors=errors),
        "bug_detected_getmessagew_extra_args_count": env.getmessage_extra_args_seen,
    }


# ---------------------------------------------------------------------------
# Section 2: Local command to first driver call + TTS / screen / OCR / cloud isolation
# ---------------------------------------------------------------------------

class _FakeCore:
    def __init__(self):
        self.events: list[dict[str, Any]] = []
        self.volume = 50
        self.muted = False
        self.first_driver_ns: int | None = None
        self.driver_calls: list[tuple[str, int]] = []
        self.pcm_writes = 0
        self.playback_cancelled = 0
        self._epoch = 0

    def reset(self) -> None:
        self.events.clear()
        self.first_driver_ns = None
        self.driver_calls.clear()
        self.pcm_writes = 0
        self.playback_cancelled = 0

    def _hit(self, name: str) -> None:
        now = time.perf_counter_ns()
        if self.first_driver_ns is None:
            self.first_driver_ns = now
        self.driver_calls.append((name, now))

    def publish(self, raw: str) -> None:
        self.events.append(json.loads(raw))

    def begin_playback(self) -> int:
        self._epoch += 1
        return self._epoch

    def cancel_playback(self, _epoch: int) -> None:
        self.playback_cancelled += 1

    def write_pcm(self, _epoch: int, _pcm: bytes, _rate: int) -> bool:
        self.pcm_writes += 1
        return True

    def drain_playback(self, _epoch: int) -> bool:
        return True

    def capture_running(self) -> bool:
        return True

    def set_volume(self, v: int) -> None:
        self._hit("set_volume")
        self.volume = v

    def get_volume(self) -> int:
        return self.volume

    def set_mute(self, v: bool) -> None:
        self._hit("set_mute")
        self.muted = v

    def get_mute(self) -> bool:
        return self.muted

    def minimize_all(self) -> None:
        self._hit("minimize_all")

    def media_control(self, _action: str) -> bool:
        self._hit("media_control")
        return True


class _SlowTTS:
    """Simulated slow local TTS to prove exact commands never wait for speech."""

    def __init__(self, delay_s: float = 0.25):
        self.delay_s = delay_s
        self.calls = 0
        self.cache = {}

    async def synthesize_stream(self, _text: str, _emotion: str, _voice: str):
        self.calls += 1
        await asyncio.sleep(self.delay_s)
        yield PcmChunk(pcm=bytes(640), sample_rate=16000)


class _DummySTT:
    async def transcribe(self, _pcm: bytes, _rate: int) -> str:
        return ""


class _DummyMemory:
    async def search(self, _query: str, _scope: str, limit: int = 5):
        return []

    async def facts(self, _query: str, _scope: str, limit: int = 5):
        return []

    async def add(self, _text: str, _scope: str):
        return None

    async def add_turn(self, _chat_id: str, _scope: str, _q: str, _a: str):
        return None


def bench_local_commands() -> dict[str, Any]:
    env = FakeWin32Env(1920, 1080)
    desk = build_fake_desktop(env)
    area = (0, 0, 1920, 1080)

    # 2a. Direct pc_commands -> WindowsDesktop.perform -> first SendInput
    direct_cases = [
        ("click", "ПК, кликни 400 300"),
        ("double_click", "ПК, двойной клик 400 300"),
        ("right_click", "ПК, правый клик 400 300"),
        ("move", "ПК, перемести мышь 400 300"),
        ("scroll", "ПК, прокрути вниз на 3"),
        ("key_single", "ПК, нажми enter"),
        ("key_chord", "ПК, нажми ctrl+f"),
        ("type_short", "ПК, напечатай привет мир"),
    ]
    direct_results: dict[str, Any] = {}
    for label, utterance in direct_cases:
        ns_first: list[int] = []
        ns_total: list[int] = []
        errors = 0
        for _ in range(100):
            env.reset_counters()
            cancel = threading.Event()
            try:
                t0 = time.perf_counter_ns()
                req = pc_commands.pc_request(utterance)
                assert req is not None
                action = pc_commands.parse_action(req)
                assert action is not None
                phys = pc_commands.to_pixels(action, area)
                desk.perform(phys, TARGET_HWND, area, cancel)
                t_end = time.perf_counter_ns()
                assert env.first_send_ns is not None
                assert env.foreign_window_inputs == 0
                ns_first.append(env.first_send_ns - t0)
                ns_total.append(t_end - t0)
            except Exception:
                errors += 1
        direct_results[label] = {
            "to_first_send_input": _stats_ns(ns_first, errors=errors),
            "full_perform": _stats_ns(ns_total, errors=errors),
        }

    # 2b. End-to-end through real Pipeline.run() + AssistantServices + PCControl
    # with slow TTS (250 ms) and strict tripwires on screen capture, OCR, and cloud.
    async def _bench_pipeline_isolation() -> dict[str, Any]:
        tts_delay_s = 0.25
        with tempfile.TemporaryDirectory(prefix="astra_pc_bench_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["volume"] = 100
            services.profile["wake_only"] = False
            core = _FakeCore()
            slow_tts = _SlowTTS(delay_s=tts_delay_s)
            pipe = Pipeline(core, _DummySTT(), slow_tts, services, _DummyMemory(),
                            fast_path=services.action, services=services)

            screen_calls = 0
            ocr_calls = 0
            cloud_calls = 0

            def trap_screenshot(*_a, **_kw):
                nonlocal screen_calls
                screen_calls += 1
                raise AssertionError("Unexpected screenshot call on exact local command")

            async def trap_ocr(*_a, **_kw):
                nonlocal ocr_calls
                ocr_calls += 1
                raise AssertionError("Unexpected OCR call on exact local command")

            async def trap_cloud(*_a, **_kw):
                nonlocal cloud_calls
                cloud_calls += 1
                raise AssertionError("Unexpected cloud call on exact local command")
                yield ""  # pragma: no cover

            services.cloud = CloudSession(stream_fn=trap_cloud)
            pc_env = FakeWin32Env(1920, 1080, extra_windows=24)
            pc_desk = build_fake_desktop(pc_env, pre_register_target=True)
            vision_observe_calls = 0

            orig_observe = pc_vision.observe

            def trap_observe(*a, **kw):
                nonlocal vision_observe_calls
                vision_observe_calls += 1
                return orig_observe(*a, **kw)

            services.pc.driver_factory = lambda: pc_desk

            out: dict[str, Any] = {}
            with (
                patch.object(attachments, "screenshot", side_effect=trap_screenshot),
                patch.object(attachments, "_ocr", side_effect=trap_ocr),
                patch.object(pc_vision, "observe", side_effect=trap_observe),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
            ):
                # Case 1: Built-in exact local_action ("громче") with 250 ms TTS
                ns_first_builtin: list[int] = []
                ns_total_builtin: list[int] = []
                err_builtin = 0
                for i in range(15):
                    core.reset()
                    t0 = time.perf_counter_ns()
                    await pipe.run(f"b-{i}", i + 1, text="громче", voice="xenia")
                    t_end = time.perf_counter_ns()
                    if core.first_driver_ns is None or (core.first_driver_ns - t0) >= 150_000_000:
                        err_builtin += 1
                    else:
                        ns_first_builtin.append(core.first_driver_ns - t0)
                        ns_total_builtin.append(t_end - t0)

                # Case 2: Direct hands-free voice PC scroll ("Астра, ПК, прокрути вниз")
                # Runs via Pipeline -> PCControl.run(direct=True) with 250 ms TTS active.
                ns_first_pc_direct: list[int] = []
                ns_total_pc_direct: list[int] = []
                err_pc_direct = 0
                for i in range(15):
                    core.reset()
                    pc_env.reset_counters()
                    t0 = time.perf_counter_ns()
                    await pipe.run(
                        f"pcd-{i}",
                        100 + i,
                        text="Астра, ПК, прокрути вниз",
                        recognized_ms=0.0,
                        voice="xenia",
                    )
                    t_end = time.perf_counter_ns()
                    if pc_env.first_send_ns is None or (pc_env.first_send_ns - t0) >= 150_000_000:
                        err_pc_direct += 1
                    else:
                        ns_first_pc_direct.append(pc_env.first_send_ns - t0)
                        ns_total_pc_direct.append(t_end - t0)

                # Case 3: Chat exact PC command ("ПК, кликни 400 300") with instant
                # auto-approve (0 ms human wait) to measure pure local dispatch + post-approve.
                ns_to_review: list[int] = []
                ns_post_approve_to_driver: list[int] = []
                ns_total_pc_chat: list[int] = []
                err_pc_chat = 0
                for i in range(25):
                    core.reset()
                    pc_env.reset_counters()
                    t_review_ns = [0]
                    t_approve_ns = [0]
                    orig_publish = core.publish

                    def intercept_publish(raw: str) -> None:
                        orig_publish(raw)
                        msg = json.loads(raw)
                        if msg.get("type") == "pc.review":
                            t_review_ns[0] = time.perf_counter_ns()
                            t_approve_ns[0] = time.perf_counter_ns()
                            services.pc.resolve(msg["token"], 0)

                    core.publish = intercept_publish  # type: ignore[method-assign]
                    try:
                        t0 = time.perf_counter_ns()
                        await pipe.run(f"pcc-{i}", 200 + i, text="ПК, кликни 400 300", voice="xenia")
                        t_end = time.perf_counter_ns()
                        if (
                            pc_env.first_send_ns is None
                            or t_review_ns[0] == 0
                            or pc_env.foreign_window_inputs != 0
                        ):
                            err_pc_chat += 1
                        else:
                            ns_to_review.append(t_review_ns[0] - t0)
                            ns_post_approve_to_driver.append(pc_env.first_send_ns - t_approve_ns[0])
                            ns_total_pc_chat.append(t_end - t0)
                    finally:
                        core.publish = orig_publish  # type: ignore[method-assign]

                # Case 4: Contrast check — desktop CommandLaunch ("открой блокнот")
                # Demonstrates that legacy CommandLaunch DOES wait for 250 ms TTS before execute().
                ns_launch_to_exec: list[int] = []
                err_launch = 0
                exec_ts = [0]

                def fake_execute(_row):
                    exec_ts[0] = time.perf_counter_ns()
                    return "Готово."

                with patch.object(AssistantServices, "execute", staticmethod(fake_execute)):
                    for i in range(6):
                        core.reset()
                        exec_ts[0] = 0
                        t0 = time.perf_counter_ns()
                        await pipe.run(f"ln-{i}", 300 + i, text="открой блокнот", voice="xenia")
                        if exec_ts[0] == 0:
                            err_launch += 1
                        else:
                            ns_launch_to_exec.append(exec_ts[0] - t0)

                out = {
                    "tts_simulated_delay_ms": round(tts_delay_s * 1000, 1),
                    "isolation_tripwires": {
                        "attachments_screenshot_calls": screen_calls,
                        "attachments_ocr_calls": ocr_calls,
                        "pc_vision_observe_calls": vision_observe_calls,
                        "cloud_stream_calls": cloud_calls,
                    },
                    "builtin_local_action_with_250ms_tts": {
                        "to_first_driver_call": _stats_ns(ns_first_builtin, errors=err_builtin),
                        "full_turn_including_tts": _stats_ns(ns_total_builtin, errors=err_builtin),
                    },
                    "pc_voice_direct_scroll_with_250ms_tts": {
                        "to_first_send_input": _stats_ns(ns_first_pc_direct, errors=err_pc_direct),
                        "full_turn_including_tts": _stats_ns(ns_total_pc_direct, errors=err_pc_direct),
                    },
                    "pc_chat_exact_click_instant_approve": {
                        "pipeline_start_to_review_emit": _stats_ns(ns_to_review, errors=err_pc_chat),
                        "approve_to_first_send_input": _stats_ns(ns_post_approve_to_driver, errors=err_pc_chat),
                        "full_turn_no_tts_in_chat": _stats_ns(ns_total_pc_chat, errors=err_pc_chat),
                    },
                    "contrast_legacy_command_launch_waits_for_tts": {
                        "to_execute_call": _stats_ns(ns_launch_to_exec, errors=err_launch),
                    },
                }
            await services.aclose()
            return out

    pipeline_res = asyncio.run(_bench_pipeline_isolation())
    return {
        "direct_pc_commands_to_send_input": direct_results,
        "pipeline_end_to_end_and_isolation": pipeline_res,
    }


# ---------------------------------------------------------------------------
# Section 3: Frame preparation (1920x1080 & 3840x2160)
# ---------------------------------------------------------------------------

def bench_frame_preparation(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for label, base_img, runs in (("1920x1080", img_1080, 30), ("3840x2160", img_4k, 20)):
        w, h = base_img.size
        drv = FakeVisionDriver(w, h)
        cancel = threading.Event()

        # 3a. pc_vision.observe (vision mode, text_only=False)
        ns_observe: list[int] = []
        ns_resize: list[int] = []
        ns_jpeg: list[int] = []
        jpeg_bytes = 0
        out_size = (0, 0)
        errors = 0
        for _ in range(runs):
            drv.push_frame(base_img.copy())
            try:
                t0 = time.perf_counter_ns()
                frame = pc_vision.observe(drv, TARGET_HWND, cancel, text_only=False)
                ns_observe.append(time.perf_counter_ns() - t0)
                jpeg_bytes = len(frame.jpeg)
                out_size = frame.size
                frame.image.close()
            except Exception:
                errors += 1

        # Stage breakdown: thumbnail vs JPEG save
        for _ in range(runs):
            work = base_img.copy()
            t0 = time.perf_counter_ns()
            work.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
            t1 = time.perf_counter_ns()
            buf = io.BytesIO()
            work.save(buf, "JPEG", quality=82)
            t2 = time.perf_counter_ns()
            ns_resize.append(t1 - t0)
            ns_jpeg.append(t2 - t1)
            work.close()

        # 3b. pc_vision.recheck (identical, caret blink, changed near click)
        drv.push_frame(base_img.copy())
        ref_frame = pc_vision.observe(drv, TARGET_HWND, cancel, text_only=False)
        click_action = {"action": "click", "x": out_size[0] // 2, "y": out_size[1] // 2}

        # Caret blink (2x16 = 32 px far from click -> must PASS)
        caret_img = base_img.copy()
        ImageDraw.Draw(caret_img).rectangle((20, 20, 21, 35), fill=(255, 255, 255))

        # Changed near click (12x12 at click center in full-res coords -> must FAIL)
        changed_img = base_img.copy()
        cx, cy = w // 2, h // 2
        ImageDraw.Draw(changed_img).rectangle((cx - 12, cy - 12, cx + 12, cy + 12), fill=(255, 40, 40))

        ns_recheck_same: list[int] = []
        ns_recheck_caret: list[int] = []
        ns_recheck_changed: list[int] = []
        err_rc_same = err_rc_caret = err_rc_changed = 0

        for _ in range(runs):
            drv.push_frame(base_img.copy())
            try:
                t0 = time.perf_counter_ns()
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref_frame, click_action)
                ns_recheck_same.append(time.perf_counter_ns() - t0)
            except Exception:
                err_rc_same += 1

        for _ in range(runs):
            drv.push_frame(caret_img.copy())
            try:
                t0 = time.perf_counter_ns()
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref_frame, click_action)
                ns_recheck_caret.append(time.perf_counter_ns() - t0)
            except Exception:
                err_rc_caret += 1

        for _ in range(runs):
            drv.push_frame(changed_img.copy())
            try:
                t0 = time.perf_counter_ns()
                try:
                    pc_vision.recheck(drv, TARGET_HWND, cancel, ref_frame, click_action)
                    err_rc_changed += 1  # Should have raised ControlError!
                except pc_commands.ControlError:
                    ns_recheck_changed.append(time.perf_counter_ns() - t0)
            except Exception:
                err_rc_changed += 1

        # 3c. WindowsDesktop.capture() with mocked ImageGrab.grab
        win_env = FakeWin32Env(w, h)
        win_desk = build_fake_desktop(win_env)
        ns_win_capture: list[int] = []
        err_win_cap = 0
        pre_imgs = [base_img.copy() for _ in range(runs)]

        def fake_grab(*_a, **_kw):
            return pre_imgs.pop()

        with patch.object(ImageGrab, "grab", side_effect=fake_grab):
            for _ in range(runs):
                try:
                    t0 = time.perf_counter_ns()
                    cropped, _area = win_desk.capture(TARGET_HWND, cancel)
                    ns_win_capture.append(time.perf_counter_ns() - t0)
                    cropped.close()
                except Exception:
                    err_win_cap += 1

        # 3d. attachments._image() with mocked _ocr (LANCZOS 1920 + convert("RGB") + JPEG q87)
        async def noop_ocr(_img, *, positions=False):
            return [] if positions else ""

        ns_attach_img: list[int] = []
        attach_jpeg_bytes = 0
        err_attach = 0
        with patch.object(attachments, "_ocr", side_effect=noop_ocr):
            for _ in range(runs):
                work = base_img.copy()
                try:
                    t0 = time.perf_counter_ns()
                    att = attachments._image("screen.jpg", work)
                    ns_attach_img.append(time.perf_counter_ns() - t0)
                    attach_jpeg_bytes = len(att.jpeg)
                except Exception:
                    err_attach += 1
                finally:
                    work.close()

        ref_frame.image.close()
        caret_img.close()
        changed_img.close()

        results[label] = {
            "source_size": [w, h],
            "pc_vision_resized_size": list(out_size),
            "pc_vision_jpeg_kb": round(jpeg_bytes / 1024.0, 2),
            "pc_vision_base64_kb": round((jpeg_bytes * 4 / 3) / 1024.0, 2),
            "attachments_jpeg_kb": round(attach_jpeg_bytes / 1024.0, 2),
            "pc_vision_observe": _stats_ns(ns_observe, errors=errors),
            "stage_thumbnail_1440_bilinear": _stats_ns(ns_resize),
            "stage_jpeg_q82_save": _stats_ns(ns_jpeg),
            "pc_vision_recheck_identical": _stats_ns(ns_recheck_same, errors=err_rc_same),
            "pc_vision_recheck_caret_blink_pass": _stats_ns(ns_recheck_caret, errors=err_rc_caret),
            "pc_vision_recheck_changed_reject": _stats_ns(ns_recheck_changed, errors=err_rc_changed),
            "windows_desktop_capture_crop_mock_grab": _stats_ns(ns_win_capture, errors=err_win_cap),
            "attachments_image_no_ocr_lanczos1920_q87": _stats_ns(ns_attach_img, errors=err_attach),
        }
    return results


# ---------------------------------------------------------------------------
# Section 4: Model response processing (parse/validate/map + local mock propose)
# ---------------------------------------------------------------------------

def bench_model_processing(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    area = (0, 0, 1920, 1080)
    frame_size = (1440, 810)

    valid_payloads = [
        '{"action":"click","x":720,"y":405}',
        '{"action":"double_click","x":300,"y":200}',
        '{"action":"right_click","x":120,"y":90}',
        '{"action":"move","x":1000,"y":600}',
        '{"action":"scroll","x":720,"y":405,"amount":-5}',
        '{"action":"drag","x":100,"y":120,"to_x":600,"to_y":480}',
        '{"action":"key","keys":["ctrl","f"]}',
        '{"action":"type","text":"Привет, Astra! Проверка скорости валидации."}',
        '{"action":"type","text":"' + ("Абвгд 1234 " * 45).strip() + '"}',
        '{"action":"done","text":"Задача выполнена, кнопка нажата."}',
    ]
    invalid_payloads = [
        '{"action":"click","x":10,"x":20,"y":30}',  # duplicate key
        '{"action":"click","x":true,"y":30}',  # bool as int
        '{"action":"click","x":10,"y":30,"extra":1}',  # extra field
        '{"action":"key","keys":["alt","f4"]}',  # forbidden chord
        '{"action":"key","keys":["win","r"]}',  # forbidden chord
        '{"action":"type","text":"hello\\u202eworld"}',  # BiDi override
        '{"action":"type","text":"line1\\nline2"}',  # non-printable newline
        '{"action":"shell","cmd":"calc.exe"}',  # unknown action
        'not json at all',
    ]

    ns_valid: list[int] = []
    err_valid = 0
    for _ in range(200):
        for raw in valid_payloads:
            try:
                t0 = time.perf_counter_ns()
                act = pc_commands.parse_model(raw)
                if act["action"] != "done":
                    _phys = pc_commands.to_pixels(act, area, frame_size)
                    _desc = pc_commands.describe(act)
                ns_valid.append(time.perf_counter_ns() - t0)
            except Exception:
                err_valid += 1

    ns_invalid: list[int] = []
    err_invalid = 0  # counts unexpected accepts
    for _ in range(200):
        for raw in invalid_payloads:
            t0 = time.perf_counter_ns()
            try:
                pc_commands.parse_model(raw)
                err_invalid += 1
            except pc_commands.ControlError:
                ns_invalid.append(time.perf_counter_ns() - t0)

    # Local streaming simulator through real pc_vision.propose() (0 ms network delay)
    async def _bench_propose() -> dict[str, Any]:
        chunks = ['{"action":', '"click",', '"x":', '720,', '"y":405}']

        async def local_model_stream(_provider, _model, _key, _messages):
            for ch in chunks:
                yield ch

        with tempfile.TemporaryDirectory(prefix="astra_prop_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "openai"
            services.profile["model"] = "gpt-4.1"
            services.cloud = CloudSession(stream_fn=local_model_stream)
            drv = FakeVisionDriver(1920, 1080)
            drv.push_frame(img_1080.copy())
            frame = pc_vision.observe(drv, TARGET_HWND, threading.Event(), text_only=False)
            ns_prop: list[int] = []
            errors = 0
            try:
                with (
                    patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                    patch.object(services.keys, "require", return_value=TEST_KEY),
                ):
                    for _ in range(50):
                        cancel = threading.Event()
                        try:
                            t0 = time.perf_counter_ns()
                            act = await pc_vision.propose(
                                services, services.thread_id, "openai", "gpt-4.1",
                                "Нажми кнопку Сохранить", frame, [], cancel,
                            )
                            ns_prop.append(time.perf_counter_ns() - t0)
                            assert act == {"action": "click", "x": 720, "y": 405}
                        except Exception:
                            errors += 1
            finally:
                frame.image.close()
                await services.aclose()
            return _stats_ns(ns_prop, errors=errors)

    propose_stats = asyncio.run(_bench_propose())

    # cloud_ai._request() payload assembly (base64 + message validation) for 1080p & 4K JPEGs
    payload_pack: dict[str, Any] = {}
    for label, base_img in (("1920x1080", img_1080), ("3840x2160", img_4k)):
        drv = FakeVisionDriver(*base_img.size)
        drv.push_frame(base_img.copy())
        fr = pc_vision.observe(drv, TARGET_HWND, threading.Event(), text_only=False)
        msgs = [
            {"role": "system", "content": pc_vision._INSTRUCTION},
            {"role": "user", "content": '{"request":"кликни","width":1440,"height":810,"executed":[]}',
             "images": (fr.jpeg,)},
        ]
        per_provider: dict[str, Any] = {}
        for prov, model in (("openai", "gpt-4.1"), ("gemini", "gemini-2.5-flash"), ("anthropic", "claude-sonnet-4-5")):
            ns_req: list[int] = []
            for _ in range(50):
                t0 = time.perf_counter_ns()
                _url, _body = cloud_ai._request(prov, model, msgs)
                ns_req.append(time.perf_counter_ns() - t0)
            per_provider[prov] = _stats_ns(ns_req)
        fr.image.close()
        payload_pack[label] = per_provider

    return {
        "parse_validate_map_describe_valid": _stats_ns(ns_valid, errors=err_valid),
        "parse_validate_reject_invalid": _stats_ns(ns_invalid, errors=err_invalid),
        "pc_vision_propose_local_0ms_stream": propose_stats,
        "cloud_ai_request_image_pack": payload_pack,
    }


# ---------------------------------------------------------------------------
# Section 5: Inter-action gap (within single action & between sequential actions)
# ---------------------------------------------------------------------------

def bench_inter_action_gap(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    env = FakeWin32Env(1920, 1080)
    desk = build_fake_desktop(env)
    area = (0, 0, 1920, 1080)

    # 5a. Between characters in WinInput.perform(type) (50 chars, 20 runs)
    text_50 = "Астра печатает тестовую строку ровно из пятидесяти"[:50]
    ns_type_gaps: list[int] = []
    ns_type_total: list[int] = []
    for _ in range(20):
        env.reset_counters()
        t0 = time.perf_counter_ns()
        desk.perform({"action": "type", "text": text_50}, TARGET_HWND, area, threading.Event())
        ns_type_total.append(time.perf_counter_ns() - t0)
        # Each char sends 2 events (down+up) in one SendInput call with identical ts_ns
        send_times = [env.events[i]["ts_ns"] for i in range(0, len(env.events), 2)]
        for a, b in zip(send_times, send_times[1:]):
            ns_type_gaps.append(b - a)

    # 5b. Between 1st and 2nd click in double_click (100 runs)
    ns_dbl_gaps: list[int] = []
    for _ in range(100):
        env.reset_counters()
        desk.perform({"action": "double_click", "x": 400, "y": 300}, TARGET_HWND, area, threading.Event())
        # event[0]=move, event[1..2]=click1, event[3..4]=click2
        ns_dbl_gaps.append(env.events[3]["ts_ns"] - env.events[1]["ts_ns"])

    # 5c. Between steps in drag (12 steps with cancel.wait(0.004), 8 runs)
    ns_drag_gaps: list[int] = []
    ns_drag_total: list[int] = []
    for _ in range(8):
        env.reset_counters()
        t0 = time.perf_counter_ns()
        desk.perform({"action": "drag", "x": 100, "y": 100, "to_x": 700, "to_y": 500},
                     TARGET_HWND, area, threading.Event())
        ns_drag_total.append(time.perf_counter_ns() - t0)
        move_times = [e["ts_ns"] for e in env.events if e["flags"] & MOUSEEVENTF_ABSOLUTE]
        for a, b in zip(move_times, move_times[1:]):
            ns_drag_gaps.append(b - a)

    # 5d. Between sequential local actions in a 5-step batch
    batch = [
        {"action": "move", "x": 200, "y": 200},
        {"action": "click", "x": 200, "y": 200},
        {"action": "type", "text": "Привет"},
        {"action": "key", "keys": ["ctrl", "a"]},
        {"action": "scroll", "x": 200, "y": 200, "amount": -3},
    ]
    ns_batch_gaps: list[int] = []
    for _ in range(30):
        env.reset_counters()
        cancel = threading.Event()
        action_bounds: list[tuple[int, int]] = []
        for act in batch:
            before_len = len(env.events)
            desk.perform(act, TARGET_HWND, area, cancel)
            chunk = env.events[before_len:]
            action_bounds.append((chunk[0]["ts_ns"], chunk[-1]["ts_ns"]))
        for (_, prev_end), (next_start, _) in zip(action_bounds, action_bounds[1:]):
            ns_batch_gaps.append(next_start - prev_end)

    # 5e. Real PCControl._plan() 5-step vision loop with 0 ms model & instant auto-approve
    async def _bench_plan_loop(base_img: Image.Image, runs: int) -> dict[str, Any]:
        w, h = base_img.size
        plan_actions = [
            '{"action":"move","x":300,"y":240}',
            '{"action":"click","x":300,"y":240}',
            '{"action":"type","text":"тест"}',
            '{"action":"key","keys":["ctrl","s"]}',
            '{"action":"scroll","x":300,"y":240,"amount":-2}',
            '{"action":"done","text":"Готово"}',
        ]
        ns_inter_step: list[int] = []
        ns_plan_total: list[int] = []
        errors = 0

        with tempfile.TemporaryDirectory(prefix="astra_plan_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "openai"
            services.profile["model"] = "gpt-4.1"
            step_counter = [0]

            async def seq_model_stream(_p, _m, _k, _msgs):
                idx = min(step_counter[0], len(plan_actions) - 1)
                step_counter[0] += 1
                yield plan_actions[idx]

            services.cloud = CloudSession(stream_fn=seq_model_stream)
            p_env = FakeWin32Env(w, h)
            p_desk = build_fake_desktop(p_env)
            services.pc.driver_factory = lambda: p_desk

            def emit_auto(kind: str, **payload: Any) -> None:
                if kind == "pc.review":
                    services.pc.resolve(payload["token"], 0)

            pre_imgs: list[Image.Image] = []

            def grab_pre(*_a, **_kw):
                return pre_imgs.pop()

            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.object(services.keys, "require", return_value=TEST_KEY),
                patch.object(ImageGrab, "grab", side_effect=grab_pre),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
            ):
                for _ in range(runs):
                    # 5 actions = 6 observe + 5 recheck = 11 captures
                    pre_imgs[:] = [base_img.copy() for _ in range(12)]
                    p_env.reset_counters()
                    step_counter[0] = 0
                    # Track per-action SendInput timestamps via monkeypatched perform wrapper
                    action_times: list[tuple[int, int]] = []
                    orig_perf = p_desk.perform

                    def tracked_perf(act, hwnd, ar, canc):
                        b_len = len(p_env.events)
                        res = orig_perf(act, hwnd, ar, canc)
                        evs = p_env.events[b_len:]
                        if evs:
                            action_times.append((evs[0]["ts_ns"], evs[-1]["ts_ns"]))
                        return res

                    p_desk.perform = tracked_perf  # type: ignore[method-assign]
                    try:
                        t0 = time.perf_counter_ns()
                        reply = await services.pc.run(
                            "выполни тестовый сценарий", services, services.thread_id, emit_auto
                        )
                        t_end = time.perf_counter_ns()
                        if "Выполнено действий — 5." not in reply or len(action_times) != 5:
                            errors += 1
                        else:
                            ns_plan_total.append(t_end - t0)
                            for (_, end_i), (start_j, _) in zip(action_times, action_times[1:]):
                                ns_inter_step.append(start_j - end_i)
                    except Exception:
                        errors += 1
                    finally:
                        p_desk.perform = orig_perf  # type: ignore[method-assign]
                        for leftover in pre_imgs:
                            leftover.close()
                        pre_imgs.clear()
            await services.aclose()
        return {
            "inter_action_gap_in_vision_loop": _stats_ns(ns_inter_step, errors=errors),
            "full_5_action_vision_loop_0ms_model_0ms_human": _stats_ns(ns_plan_total, errors=errors),
        }

    plan_1080 = asyncio.run(_bench_plan_loop(img_1080, runs=6))
    plan_4k = asyncio.run(_bench_plan_loop(img_4k, runs=4))

    return {
        "within_type_50_chars_per_char_gap": _stats_ns(ns_type_gaps),
        "within_type_50_chars_total": _stats_ns(ns_type_total),
        "within_double_click_gap": _stats_ns(ns_dbl_gaps),
        "within_drag_12_steps_per_step_gap": _stats_ns(ns_drag_gaps),
        "within_drag_12_steps_total": _stats_ns(ns_drag_total),
        "between_sequential_local_actions": _stats_ns(ns_batch_gaps),
        "pc_control_vision_loop_1920x1080": plan_1080,
        "pc_control_vision_loop_3840x2160": plan_4k,
    }


# ---------------------------------------------------------------------------
# Section 6: Time from cancel signal to input stop
# ---------------------------------------------------------------------------

def bench_cancel_to_stop(img_1080: Image.Image) -> dict[str, Any]:
    env = FakeWin32Env(1920, 1080)
    desk = build_fake_desktop(env)
    area = (0, 0, 1920, 1080)

    # 6a. Synchronous mid-type cancel (triggered immediately after 25th char's SendInput)
    long_text = "Строка для проверки мгновенной остановки набора текста при сигнале отмены " * 3
    ns_type_sync: list[int] = []
    err_type_sync = 0
    total_after_cancel_6a = 0
    for _ in range(50):
        env.reset_counters()
        cancel = threading.Event()
        env.cancel_event = cancel

        def trip_on_25(e: FakeWin32Env, count: int, _rec: dict[str, Any]) -> None:
            # 25th character = 50th event (down + up per char)
            if count == 50 and not cancel.is_set():
                e.cancel_set_ns = time.perf_counter_ns()
                cancel.set()

        env.on_send_input = trip_on_25
        try:
            desk.perform({"action": "type", "text": long_text}, TARGET_HWND, area, cancel)
            err_type_sync += 1
        except InterruptedError:
            t_stop = time.perf_counter_ns()
            assert env.cancel_set_ns is not None
            ns_type_sync.append(t_stop - env.cancel_set_ns)
            total_after_cancel_6a += env.actions_after_cancel_non_cleanup
            if env.actions_after_cancel_non_cleanup > 0:
                err_type_sync += 1

    # 6b. Cross-thread cancel during drag (verifies wake from cancel.wait(0.004) + LEFTUP cleanup)
    ns_drag_cancel: list[int] = []
    err_drag_cancel = 0
    drag_after_cancel = 0
    drag_released_all = True
    for _ in range(25):
        env.reset_counters()
        cancel = threading.Event()
        env.cancel_event = cancel
        entered_drag = threading.Event()

        def on_ev(e: FakeWin32Env, _cnt: int, rec: dict[str, Any]) -> None:
            if rec["kind"] == "mouse" and rec["flags"] == MOUSEEVENTF_LEFTDOWN:
                entered_drag.set()

        env.on_send_input = on_ev

        def canceller() -> None:
            if entered_drag.wait(1.0):
                # Trigger while worker is sleeping inside cancel.wait(.004)
                time.sleep(0.002)
                env.cancel_set_ns = time.perf_counter_ns()
                cancel.set()

        th = threading.Thread(target=canceller, daemon=True)
        th.start()
        try:
            desk.perform({"action": "drag", "x": 100, "y": 100, "to_x": 900, "to_y": 700},
                         TARGET_HWND, area, cancel)
            err_drag_cancel += 1
        except InterruptedError:
            t_stop = time.perf_counter_ns()
            th.join(1.0)
            assert env.cancel_set_ns is not None
            ns_drag_cancel.append(t_stop - env.cancel_set_ns)
            drag_after_cancel += env.actions_after_cancel_non_cleanup
            # Verify final event is LEFTUP cleanup
            if not env.events or env.events[-1]["flags"] != MOUSEEVENTF_LEFTUP:
                drag_released_all = False
                err_drag_cancel += 1
            if env.actions_after_cancel_non_cleanup > 0:
                err_drag_cancel += 1

    # 6c. End-to-end hook callback in WinInput.watch() -> stops drag
    ns_hook_cancel: list[int] = []
    err_hook_cancel = 0
    hook_after_cancel = 0
    for _ in range(25):
        env.reset_counters()
        cancel = threading.Event()
        env.cancel_event = cancel
        entered_drag = threading.Event()
        hook_t0 = [0]

        def on_ev2(_e: FakeWin32Env, _cnt: int, rec: dict[str, Any]) -> None:
            if rec["kind"] == "mouse" and rec["flags"] == MOUSEEVENTF_LEFTDOWN:
                entered_drag.set()

        env.on_send_input = on_ev2

        def human_mouse_move() -> None:
            if entered_drag.wait(1.0):
                time.sleep(0.002)
                # External mouse event: injected flag=0, tag=0 -> hook must call cancel.set()
                hook_t0[0] = env.inject_external_hook_event(kind=14, flags=0, tag=0)

        th = threading.Thread(target=human_mouse_move, daemon=True)
        with desk.watch(cancel):
            th.start()
            try:
                desk.perform({"action": "drag", "x": 100, "y": 100, "to_x": 900, "to_y": 700},
                             TARGET_HWND, area, cancel)
                err_hook_cancel += 1
            except InterruptedError:
                t_stop = time.perf_counter_ns()
                th.join(1.0)
                ns_hook_cancel.append(t_stop - hook_t0[0])
                hook_after_cancel += env.actions_after_cancel_non_cleanup
                if env.actions_after_cancel_non_cleanup > 0 or env.events[-1]["flags"] != MOUSEEVENTF_LEFTUP:
                    err_hook_cancel += 1

    # 6c-bis. PCControl.stop() during real PCControl.run("перетащи ...") with _invoke()
    async def _bench_pc_control_drag_stop() -> dict[str, Any]:
        ns_ctrl_drag: list[int] = []
        err_ctrl_drag = 0
        after_cancel_cnt = 0
        released_all = True
        with tempfile.TemporaryDirectory(prefix="astra_drag_ctrl_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            d_env = FakeWin32Env(1920, 1080)
            d_desk = build_fake_desktop(d_env)
            services.pc.driver_factory = lambda: d_desk

            def emit_auto(kind: str, **payload: Any) -> None:
                if kind == "pc.review":
                    services.pc.resolve(payload["token"], 0)

            with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                for _ in range(15):
                    d_env.reset_counters()
                    entered_drag = threading.Event()

                    def on_ev(_e: FakeWin32Env, _cnt: int, rec: dict[str, Any]) -> None:
                        if rec["kind"] == "mouse" and rec["flags"] == MOUSEEVENTF_LEFTDOWN:
                            entered_drag.set()

                    d_env.on_send_input = on_ev
                    task = asyncio.create_task(
                        services.pc.run("перетащи 100 100 в 900 700", services, services.thread_id, emit_auto)
                    )
                    await asyncio.to_thread(entered_drag.wait, 2.0)
                    await asyncio.sleep(0.002)
                    d_env.cancel_event = services.pc._stop
                    t_sig = time.perf_counter_ns()
                    services.pc.stop()
                    reply = await task
                    # Also wait for _native cleanup future to settle
                    if services.pc._native is not None and not services.pc._native.done():
                        with suppress(Exception):
                            await services.pc._native
                    t_done = time.perf_counter_ns()
                    after_cancel_cnt += d_env.actions_after_cancel_non_cleanup
                    if (
                        reply != pc_control.STOPPED
                        or d_env.actions_after_cancel_non_cleanup > 0
                        or not d_env.events
                        or d_env.events[-1]["flags"] != MOUSEEVENTF_LEFTUP
                    ):
                        if not d_env.events or d_env.events[-1]["flags"] != MOUSEEVENTF_LEFTUP:
                            released_all = False
                        err_ctrl_drag += 1
                    else:
                        ns_ctrl_drag.append(t_done - t_sig)
            await services.aclose()
        return {
            **_stats_ns(ns_ctrl_drag, errors=err_ctrl_drag),
            "non_cleanup_actions_after_cancel": after_cancel_cnt,
            "left_button_always_released": released_all,
        }

    ctrl_drag_cancel = asyncio.run(_bench_pc_control_drag_stop())

    # 6d. Cancel while waiting for a hanging/slow model inside PCControl.run() (via _Stop)
    # vs direct pc_vision.propose() (exposes blocking until next token!)
    async def _bench_model_wait_cancel() -> dict[str, Any]:
        ns_pc_control_stop: list[int] = []
        err_pc_ctrl = 0
        ns_direct_propose_cancel: list[int] = []
        err_direct_prop = 0

        with tempfile.TemporaryDirectory(prefix="astra_canc_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "openai"
            services.profile["model"] = "gpt-4.1"
            in_stream = asyncio.Event()

            async def hanging_model(_p, _m, _k, _msgs):
                in_stream.set()
                await asyncio.sleep(0.12)  # simulated 120 ms silent model wait
                yield '{"action":"done","text":"Поздно"}'

            services.cloud = CloudSession(stream_fn=hanging_model)
            c_env = FakeWin32Env(1920, 1080)
            c_desk = build_fake_desktop(c_env)
            services.pc.driver_factory = lambda: c_desk

            def emit_auto(kind: str, **payload: Any) -> None:
                if kind == "pc.review":
                    services.pc.resolve(payload["token"], 0)

            pre_imgs: list[Image.Image] = []

            def grab_pre(*_a, **_kw):
                return pre_imgs.pop()

            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.object(services.keys, "require", return_value=TEST_KEY),
                patch.object(ImageGrab, "grab", side_effect=grab_pre),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
            ):
                # Through PCControl.run(): stop() wakes _Stop.wake -> cancels work immediately!
                for _ in range(20):
                    in_stream.clear()
                    pre_imgs[:] = [img_1080.copy()]
                    c_env.reset_counters()
                    task = asyncio.create_task(
                        services.pc.run("найди кнопку", services, services.thread_id, emit_auto)
                    )
                    await asyncio.wait_for(in_stream.wait(), timeout=2.0)
                    t_sig = time.perf_counter_ns()
                    services.pc.stop()
                    reply = await task
                    t_done = time.perf_counter_ns()
                    if reply != pc_control.STOPPED or len(c_env.events) != 0:
                        err_pc_ctrl += 1
                    else:
                        ns_pc_control_stop.append(t_done - t_sig)

                # Direct pc_vision.propose() with plain threading.Event cancel:
                # cancel.set() happens immediately after stream starts, but propose()
                # does NOT wake until the model yields a token (120 ms)!
                drv = FakeVisionDriver(1920, 1080)
                drv.push_frame(img_1080.copy())
                fr = pc_vision.observe(drv, TARGET_HWND, threading.Event(), text_only=False)
                try:
                    for _ in range(10):
                        in_stream.clear()
                        cancel = threading.Event()
                        task = asyncio.create_task(
                            pc_vision.propose(
                                services, services.thread_id, "openai", "gpt-4.1",
                                "найди кнопку", fr, [], cancel,
                            )
                        )
                        await asyncio.wait_for(in_stream.wait(), timeout=2.0)
                        t_sig = time.perf_counter_ns()
                        cancel.set()
                        try:
                            await task
                            err_direct_prop += 1
                        except InterruptedError:
                            ns_direct_propose_cancel.append(time.perf_counter_ns() - t_sig)
                finally:
                    fr.image.close()

            await services.aclose()

        return {
            "pc_control_stop_during_model_wait": _stats_ns(ns_pc_control_stop, errors=err_pc_ctrl),
            "direct_pc_vision_propose_cancel_waits_for_next_token_120ms": _stats_ns(
                ns_direct_propose_cancel, errors=err_direct_prop
            ),
        }

    model_cancel = asyncio.run(_bench_model_wait_cancel())

    # 6e. Runtime.cancel_dialogue() while PCControl.run() is active in Pipeline
    async def _bench_runtime_cancel() -> dict[str, Any]:
        ns_rt_cancel: list[int] = []
        err_rt = 0
        with tempfile.TemporaryDirectory(prefix="astra_rt_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            core = _FakeCore()
            pipe = Pipeline(core, _DummySTT(), _SlowTTS(0.05), services, _DummyMemory(),
                            fast_path=services.action, services=services)
            r_env = FakeWin32Env(1920, 1080)
            r_desk = build_fake_desktop(r_env)
            services.pc.driver_factory = lambda: r_desk

            with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                for i in range(25):
                    core.reset()
                    r_env.reset_counters()
                    review_seen = asyncio.Event()
                    orig_pub = core.publish

                    def on_pub(raw: str) -> None:
                        orig_pub(raw)
                        if json.loads(raw).get("type") == "pc.review":
                            review_seen.set()

                    core.publish = on_pub  # type: ignore[method-assign]
                    try:
                        task = asyncio.create_task(
                            pipe.run(f"rtc-{i}", i + 1, text="ПК, кликни 400 300", voice="xenia")
                        )
                        await asyncio.wait_for(review_seen.wait(), timeout=2.0)
                        t_sig = time.perf_counter_ns()
                        services.pc.stop()
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task
                        t_done = time.perf_counter_ns()
                        done_evs = [e for e in core.events if e.get("type") == "chat.done"]
                        if len(done_evs) != 1 or done_evs[0].get("cancelled") is not True or r_env.events:
                            err_rt += 1
                        else:
                            ns_rt_cancel.append(t_done - t_sig)
                    finally:
                        core.publish = orig_pub  # type: ignore[method-assign]
            await services.aclose()
        return _stats_ns(ns_rt_cancel, errors=err_rt)

    rt_cancel = asyncio.run(_bench_runtime_cancel())

    return {
        "mid_type_sync_cancel": {
            **_stats_ns(ns_type_sync, errors=err_type_sync),
            "non_cleanup_actions_after_cancel": total_after_cancel_6a,
        },
        "mid_drag_cross_thread_cancel": {
            **_stats_ns(ns_drag_cancel, errors=err_drag_cancel),
            "non_cleanup_actions_after_cancel": drag_after_cancel,
            "left_button_always_released": drag_released_all,
        },
        "hook_callback_external_mouse_to_drag_stop": {
            **_stats_ns(ns_hook_cancel, errors=err_hook_cancel),
            "non_cleanup_actions_after_cancel": hook_after_cancel,
        },
        "pc_control_stop_during_drag_with_invoke_shield": ctrl_drag_cancel,
        "model_wait_cancel": model_cancel,
        "pipeline_cancel_during_pc_review": rt_cancel,
    }


# ---------------------------------------------------------------------------
# Section 7: Before / After optimization experiments (NO edits to app/,
#            100% equivalent safety checks preserved)
# ---------------------------------------------------------------------------

def bench_before_after_experiments(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    results: dict[str, Any] = {}

    # -----------------------------------------------------------------------
    # Experiment O1: WindowsDesktop.perform + WinInput._pointer
    # Remove redundant SetThreadDpiAwarenessContext inside area() when already
    # inside _physical_pixels, and remove duplicate guard()/GetCursorPos()
    # between move() and first click iteration. Safety checks remain 100% intact.
    # -----------------------------------------------------------------------
    env = FakeWin32Env(1920, 1080)
    desk = build_fake_desktop(env)
    area = (0, 0, 1920, 1080)
    text_100 = "Проверка производительности локального ввода текста в выбранное окно Windows без ослабления защиты!"

    def _area_raw(d: pc_windows.WindowsDesktop, hwnd: int) -> tuple[int, int, int, int]:
        api = d.input.api
        monitor = api.GetMonitorInfo(api.MonitorFromWindow(hwnd, 2))["Monitor"]
        left, top = d.gui.ClientToScreen(hwnd, (0, 0))
        _, _, width, height = d.gui.GetClientRect(hwnd)
        x, y = max(left, monitor[0]), max(top, monitor[1])
        w, h = min(left + width, monitor[2]) - x, min(top + height, monitor[3]) - y
        if w <= 0 or h <= 0:
            raise pc_commands.ControlError(pc_windows._CHANGED)
        return x, y, w, h

    def _optimized_perform(d: pc_windows.WindowsDesktop, action: dict, hwnd: int, ar: tuple, cancel: threading.Event):
        with pc_windows._physical_pixels(d.user):
            keyboard = action["action"] in {"key", "type"}
            field = d.field(hwnd) if keyboard else None

            def guard(point=None):
                d.check(hwnd, cancel)
                if _area_raw(d, hwnd) != ar or (keyboard and d.field(hwnd) != field):
                    raise pc_commands.ControlError(pc_windows._CHANGED)
                if point is not None:
                    target = d.gui.WindowFromPoint(point)
                    if not target or d.gui.GetAncestor(target, 2) != hwnd:
                        raise pc_commands.ControlError("Точка перекрыта другим окном. Управление у вас.")
                pc_win_input._check(cancel)

            kind = action["action"]
            if kind == "click" or kind == "right_click" or kind == "double_click":
                left, top, width, height = (d.input.api.GetSystemMetrics(k) for k in (76, 77, 78, 79))
                x, y = action["x"], action["y"]
                ev_move = d.input._mouse(0xC001, pc_win_input._absolute(x, left, width),
                                         pc_win_input._absolute(y, top, height))
                guard((x, y))
                d.input._single(ev_move)
                down = 8 if kind == "right_click" else 2
                for _ in range(2 if kind == "double_click" else 1):
                    guard((x, y))
                    if d.input.api.GetCursorPos() != (x, y):
                        raise InterruptedError
                    d.input._press([(d.input._mouse(down), d.input._mouse(down * 2))])
            else:
                guard()
                d.input.perform(action, guard, cancel)
            pc_win_input._check(cancel)
            if d.foreground() == hwnd:
                d.targets[hwnd] = (*d.targets[hwnd][:3], d.gui.GetWindowText(hwnd).strip())

    # O1a: Click
    ns_o1a_before: list[int] = []
    ns_o1a_after: list[int] = []
    sys_o1a_before = {}
    sys_o1a_after = {}
    for _ in range(200):
        env.reset_counters()
        t0 = time.perf_counter_ns()
        desk.perform({"action": "click", "x": 400, "y": 300}, TARGET_HWND, area, threading.Event())
        ns_o1a_before.append(time.perf_counter_ns() - t0)
        sys_o1a_before = dict(env.syscalls)

        env.reset_counters()
        t0 = time.perf_counter_ns()
        _optimized_perform(desk, {"action": "click", "x": 400, "y": 300}, TARGET_HWND, area, threading.Event())
        ns_o1a_after.append(time.perf_counter_ns() - t0)
        sys_o1a_after = dict(env.syscalls)

    # O1b: Type 100 chars
    ns_o1b_before: list[int] = []
    ns_o1b_after: list[int] = []
    sys_o1b_before = {}
    sys_o1b_after = {}
    for _ in range(50):
        env.reset_counters()
        t0 = time.perf_counter_ns()
        desk.perform({"action": "type", "text": text_100}, TARGET_HWND, area, threading.Event())
        ns_o1b_before.append(time.perf_counter_ns() - t0)
        sys_o1b_before = dict(env.syscalls)

        env.reset_counters()
        t0 = time.perf_counter_ns()
        _optimized_perform(desk, {"action": "type", "text": text_100}, TARGET_HWND, area, threading.Event())
        ns_o1b_after.append(time.perf_counter_ns() - t0)
        sys_o1b_after = dict(env.syscalls)

    results["O1_win32_redundant_dpi_and_dup_checks"] = {
        "click_before": _stats_ns(ns_o1a_before),
        "click_after": _stats_ns(ns_o1a_after),
        "click_syscalls_before": {
            "total": sum(sys_o1a_before.values()),
            "SetThreadDpiAwarenessContext": sys_o1a_before.get("SetThreadDpiAwarenessContext", 0),
            "GetCursorPos": sys_o1a_before.get("GetCursorPos", 0),
            "WindowFromPoint": sys_o1a_before.get("WindowFromPoint", 0),
        },
        "click_syscalls_after": {
            "total": sum(sys_o1a_after.values()),
            "SetThreadDpiAwarenessContext": sys_o1a_after.get("SetThreadDpiAwarenessContext", 0),
            "GetCursorPos": sys_o1a_after.get("GetCursorPos", 0),
            "WindowFromPoint": sys_o1a_after.get("WindowFromPoint", 0),
        },
        "type_100chars_before": _stats_ns(ns_o1b_before),
        "type_100chars_after": _stats_ns(ns_o1b_after),
        "type_100chars_syscalls_before": {
            "total": sum(sys_o1b_before.values()),
            "SetThreadDpiAwarenessContext": sys_o1b_before.get("SetThreadDpiAwarenessContext", 0),
            "GetMonitorInfo": sys_o1b_before.get("GetMonitorInfo", 0),
        },
        "type_100chars_syscalls_after": {
            "total": sum(sys_o1b_after.values()),
            "SetThreadDpiAwarenessContext": sys_o1b_after.get("SetThreadDpiAwarenessContext", 0),
            "GetMonitorInfo": sys_o1b_after.get("GetMonitorInfo", 0),
        },
    }

    # -----------------------------------------------------------------------
    # Experiment O2: pc_vision.recheck — patch-first (33x33) + C-level
    # ImageChops.difference().getbbox() is None fast path (zero tobytes copy!),
    # plus WindowsDesktop.capture skipping redundant full-frame crop().
    # Mathematically identical accept/reject decisions across all 4 cases.
    # -----------------------------------------------------------------------
    def _optimized_recheck(driver, hwnd, cancel, frame, action):
        image, ar, field = pc_vision._read_window(driver, hwnd, cancel)
        image = pc_vision._preview(image)
        if ar != frame.area or field != frame.field or image.size != frame.size:
            raise pc_commands.ControlError("Содержимое окна изменилось после снимка. Действие отменено.")
        # Fast path 1: check 33x33 patch around pointer coordinates BEFORE full-frame diff
        for prefix in ("", "to_"):
            if prefix + "x" in action:
                x, y = action[prefix + "x"], action[prefix + "y"]
                box = (x - 16, y - 16, x + 17, y + 17)
                patch_diff = ImageChops.difference(frame.image.crop(box), image.crop(box)).convert("L")
                if patch_diff.getextrema()[1] >= 16:
                    raise pc_commands.ControlError("Содержимое окна изменилось после снимка. Действие отменено.")
        # Fast path 2: C-level difference + getbbox() skips convert("L") & histogram() when identical
        diff_rgb = ImageChops.difference(frame.image, image)
        if diff_rgb.getbbox() is None:
            return
        if sum(diff_rgb.convert("L").histogram()[16:]) > 64:
            raise pc_commands.ControlError("Содержимое окна изменилось после снимка. Действие отменено.")

    o2_out: dict[str, Any] = {}
    for label, base_img, runs in (("1920x1080", img_1080, 30), ("3840x2160", img_4k, 20)):
        w, h = base_img.size
        drv = FakeVisionDriver(w, h)
        cancel = threading.Event()
        drv.push_frame(base_img.copy())
        ref = pc_vision.observe(drv, TARGET_HWND, cancel, text_only=False)
        act = {"action": "click", "x": ref.size[0] // 2, "y": ref.size[1] // 2}

        changed_near = base_img.copy()
        ImageDraw.Draw(changed_near).rectangle((w // 2 - 12, h // 2 - 12, w // 2 + 12, h // 2 + 12), fill=(255, 40, 40))

        # Verify decision equivalence across identical, caret_blink, changed_near, changed_far
        caret = base_img.copy()
        ImageDraw.Draw(caret).rectangle((20, 20, 21, 35), fill=(255, 255, 255))
        changed_far = base_img.copy()
        ImageDraw.Draw(changed_far).rectangle((20, 20, 120, 120), fill=(240, 240, 240))
        equiv_ok = True
        for probe in (base_img, caret, changed_near, changed_far):
            drv.push_frame(probe.copy())
            try:
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref, act)
                v_before = True
            except pc_commands.ControlError:
                v_before = False
            drv.push_frame(probe.copy())
            try:
                _optimized_recheck(drv, TARGET_HWND, cancel, ref, act)
                v_after = True
            except pc_commands.ControlError:
                v_after = False
            if v_before != v_after:
                equiv_ok = False

        # Measure full recheck (including thumbnail)
        ns_same_before: list[int] = []
        ns_same_after: list[int] = []
        ns_chg_before: list[int] = []
        ns_chg_after: list[int] = []
        for _ in range(runs):
            drv.push_frame(base_img.copy())
            t0 = time.perf_counter_ns()
            pc_vision.recheck(drv, TARGET_HWND, cancel, ref, act)
            ns_same_before.append(time.perf_counter_ns() - t0)

            drv.push_frame(base_img.copy())
            t0 = time.perf_counter_ns()
            _optimized_recheck(drv, TARGET_HWND, cancel, ref, act)
            ns_same_after.append(time.perf_counter_ns() - t0)

            drv.push_frame(changed_near.copy())
            t0 = time.perf_counter_ns()
            with suppress(pc_commands.ControlError):
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref, act)
            ns_chg_before.append(time.perf_counter_ns() - t0)

            drv.push_frame(changed_near.copy())
            t0 = time.perf_counter_ns()
            with suppress(pc_commands.ControlError):
                _optimized_recheck(drv, TARGET_HWND, cancel, ref, act)
            ns_chg_after.append(time.perf_counter_ns() - t0)

        # Isolate the pure diff step (post-resize 1440x810 comparison)
        resized_same = ref.image.copy()
        resized_chg = changed_near.copy()
        resized_chg.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
        ns_diff_same_b: list[int] = []
        ns_diff_same_a: list[int] = []
        ns_diff_chg_b: list[int] = []
        ns_diff_chg_a: list[int] = []
        x, y = act["x"], act["y"]
        box = (x - 16, y - 16, x + 17, y + 17)
        for _ in range(runs):
            t0 = time.perf_counter_ns()
            d = ImageChops.difference(ref.image, resized_same).convert("L")
            _c = sum(d.histogram()[16:]) > 64 or d.crop(box).getextrema()[1] >= 16
            ns_diff_same_b.append(time.perf_counter_ns() - t0)

            t0 = time.perf_counter_ns()
            pd = ImageChops.difference(ref.image.crop(box), resized_same.crop(box)).convert("L")
            if pd.getextrema()[1] < 16:
                dr = ImageChops.difference(ref.image, resized_same)
                if dr.getbbox() is not None:
                    _ = sum(dr.convert("L").histogram()[16:]) > 64
            ns_diff_same_a.append(time.perf_counter_ns() - t0)

            t0 = time.perf_counter_ns()
            d = ImageChops.difference(ref.image, resized_chg).convert("L")
            _c = sum(d.histogram()[16:]) > 64 or d.crop(box).getextrema()[1] >= 16
            ns_diff_chg_b.append(time.perf_counter_ns() - t0)

            t0 = time.perf_counter_ns()
            pd = ImageChops.difference(ref.image.crop(box), resized_chg.crop(box)).convert("L")
            if pd.getextrema()[1] < 16:
                dr = ImageChops.difference(ref.image, resized_chg)
                if dr.getbbox() is not None:
                    _ = sum(dr.convert("L").histogram()[16:]) > 64
            ns_diff_chg_a.append(time.perf_counter_ns() - t0)

        # O2b: WindowsDesktop.capture skip redundant full-window crop() when area == frame bounds
        c_env = FakeWin32Env(w, h)
        c_desk = build_fake_desktop(c_env)
        pre_b = [base_img.copy() for _ in range(runs)]
        pre_a = [base_img.copy() for _ in range(runs)]
        ns_cap_b: list[int] = []
        ns_cap_a: list[int] = []
        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_b.pop()):
            for _ in range(runs):
                t0 = time.perf_counter_ns()
                im_out, _ar = c_desk.capture(TARGET_HWND, cancel)
                ns_cap_b.append(time.perf_counter_ns() - t0)
                im_out.close()
        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_a.pop()):
            for _ in range(runs):
                t0 = time.perf_counter_ns()
                with pc_windows._physical_pixels(c_desk.user):
                    c_desk.check(TARGET_HWND, cancel)
                    ar_c = _area_raw(c_desk, TARGET_HWND)
                    l0, t_0, r0, b0 = c_desk.gui.GetWindowRect(TARGET_HWND)
                    c_desk.check(TARGET_HWND, cancel)
                    fr_raw = ImageGrab.grab(window=TARGET_HWND)
                    try:
                        c_desk.check(TARGET_HWND, cancel)
                        if _area_raw(c_desk, TARGET_HWND) != ar_c:
                            raise pc_commands.ControlError(pc_windows._CHANGED)
                        cx0, cy0, cw0, ch0 = ar_c
                        if (cx0 - l0, cy0 - t_0, cw0, ch0) == (0, 0, fr_raw.width, fr_raw.height):
                            im_out = fr_raw
                        else:
                            im_out = fr_raw.crop((cx0 - l0, cy0 - t_0, cx0 - l0 + cw0, cy0 - t_0 + ch0))
                            fr_raw.close()
                    except BaseException:
                        fr_raw.close()
                        raise
                ns_cap_a.append(time.perf_counter_ns() - t0)
                im_out.close()

        ref.image.close()
        changed_near.close()
        caret.close()
        changed_far.close()
        resized_same.close()
        resized_chg.close()

        o2_out[label] = {
            "decision_equivalence_4_cases": equiv_ok,
            "full_recheck_identical_before": _stats_ns(ns_same_before),
            "full_recheck_identical_after": _stats_ns(ns_same_after),
            "full_recheck_changed_near_click_before": _stats_ns(ns_chg_before),
            "full_recheck_changed_near_click_after": _stats_ns(ns_chg_after),
            "pure_diff_step_identical_before": _stats_ns(ns_diff_same_b),
            "pure_diff_step_identical_after": _stats_ns(ns_diff_same_a),
            "pure_diff_step_changed_near_click_before": _stats_ns(ns_diff_chg_b),
            "pure_diff_step_changed_near_click_after": _stats_ns(ns_diff_chg_a),
            "windows_capture_redundant_crop_before": _stats_ns(ns_cap_b),
            "windows_capture_skip_noop_crop_after": _stats_ns(ns_cap_a),
        }
    results["O2_recheck_patch_first_getbbox_and_capture_crop"] = o2_out

    # -----------------------------------------------------------------------
    # Experiment O3: Direct pc_vision.propose() cancel responsiveness during
    # silent model wait (120 ms before first token)
    # -----------------------------------------------------------------------
    async def _exp_o3() -> dict[str, Any]:
        ns_before: list[int] = []
        ns_after: list[int] = []
        with tempfile.TemporaryDirectory(prefix="astra_o3_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "openai"
            services.profile["model"] = "gpt-4.1"
            in_stream = asyncio.Event()

            async def silent_wait(_p, _m, _k, _msgs):
                in_stream.set()
                await asyncio.sleep(0.12)
                yield '{"action":"done","text":"Поздно"}'

            services.cloud = CloudSession(stream_fn=silent_wait)
            drv = FakeVisionDriver(1920, 1080)
            drv.push_frame(img_1080.copy())
            fr = pc_vision.observe(drv, TARGET_HWND, threading.Event(), text_only=False)

            class _WakeEvent(threading.Event):
                def __init__(self, loop: asyncio.AbstractEventLoop):
                    super().__init__()
                    self.loop = loop
                    self.wake = asyncio.Event()

                def set(self) -> None:
                    super().set()
                    with suppress(RuntimeError):
                        self.loop.call_soon_threadsafe(self.wake.set)

            async def propose_interruptible(cancel_ev: _WakeEvent):
                work = asyncio.create_task(
                    pc_vision.propose(
                        services, services.thread_id, "openai", "gpt-4.1",
                        "найди кнопку", fr, [], cancel_ev,
                    )
                )
                stop_wait = asyncio.create_task(cancel_ev.wake.wait())
                try:
                    await asyncio.wait((work, stop_wait), return_when=asyncio.FIRST_COMPLETED)
                    if cancel_ev.is_set():
                        raise InterruptedError
                    return work.result()
                finally:
                    for t in (work, stop_wait):
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(work, stop_wait, return_exceptions=True)

            try:
                with (
                    patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                    patch.object(services.keys, "require", return_value=TEST_KEY),
                ):
                    for _ in range(10):
                        in_stream.clear()
                        cancel = threading.Event()
                        task = asyncio.create_task(
                            pc_vision.propose(
                                services, services.thread_id, "openai", "gpt-4.1",
                                "найди кнопку", fr, [], cancel,
                            )
                        )
                        await asyncio.wait_for(in_stream.wait(), timeout=2.0)
                        t_sig = time.perf_counter_ns()
                        cancel.set()
                        with suppress(InterruptedError):
                            await task
                        ns_before.append(time.perf_counter_ns() - t_sig)

                    loop = asyncio.get_running_loop()
                    for _ in range(20):
                        in_stream.clear()
                        cancel_w = _WakeEvent(loop)
                        task = asyncio.create_task(propose_interruptible(cancel_w))
                        await asyncio.wait_for(in_stream.wait(), timeout=2.0)
                        t_sig = time.perf_counter_ns()
                        cancel_w.set()
                        with suppress(InterruptedError):
                            await task
                        ns_after.append(time.perf_counter_ns() - t_sig)
            finally:
                fr.image.close()
                await services.aclose()
        return {
            "simulated_model_silence_ms": 120.0,
            "before_direct_propose_cancel": _stats_ns(ns_before),
            "after_event_wake_propose_cancel": _stats_ns(ns_after),
        }

    results["O3_propose_cancel_during_model_silence"] = asyncio.run(_exp_o3())

    # -----------------------------------------------------------------------
    # Experiment O4: Text-only observe (skip unused JPEG encode) & 4K frame
    # preparation (attachments LANCZOS 1920 + convert("RGB") + q87 vs
    # BILINEAR 1440 + conditional convert + q82)
    # -----------------------------------------------------------------------
    async def fake_ocr_words(_img, *, positions=False):
        return [["Сохранить", 200, 120], ["Отмена", 320, 120]] if positions else "Сохранить Отмена"

    drv_1080 = FakeVisionDriver(1920, 1080)
    ns_o4a_before: list[int] = []
    ns_o4a_after: list[int] = []
    with patch.object(attachments, "_ocr", side_effect=fake_ocr_words):
        for _ in range(30):
            drv_1080.push_frame(img_1080.copy())
            t0 = time.perf_counter_ns()
            fr = pc_vision.observe(drv_1080, TARGET_HWND, threading.Event(), text_only=True)
            ns_o4a_before.append(time.perf_counter_ns() - t0)
            fr.image.close()

            drv_1080.push_frame(img_1080.copy())
            t0 = time.perf_counter_ns()
            image, ar, fld = pc_vision._read_window(drv_1080, TARGET_HWND, threading.Event())
            image = pc_vision._preview(image)
            words = asyncio.run(attachments._ocr(image, positions=True))
            fr2 = pc_vision.Frame(image, ar, fld, b"", words)
            ns_o4a_after.append(time.perf_counter_ns() - t0)
            fr2.image.close()

    # O4b: 4K frame preparation (attachments._image vs conditional RGB + BILINEAR 1440 + q82)
    ns_o4b_before: list[int] = []
    ns_o4b_after: list[int] = []
    with patch.object(attachments, "_ocr", side_effect=fake_ocr_words):
        for _ in range(20):
            w_img = img_4k.copy()
            t0 = time.perf_counter_ns()
            att = attachments._image("shot.jpg", w_img)
            ns_o4b_before.append(time.perf_counter_ns() - t0)
            w_img.close()
            kb_before = round(len(att.jpeg) / 1024.0, 2)

            w_img = img_4k.copy()
            t0 = time.perf_counter_ns()
            w_img.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
            if w_img.mode != "RGB":
                w_img = w_img.convert("RGB")
            buf = io.BytesIO()
            w_img.save(buf, "JPEG", quality=82)
            ns_o4b_after.append(time.perf_counter_ns() - t0)
            kb_after = round(len(buf.getvalue()) / 1024.0, 2)
            w_img.close()

    results["O4_frame_encoding_and_resize"] = {
        "text_only_observe_1080p_before_with_unused_jpeg": _stats_ns(ns_o4a_before),
        "text_only_observe_1080p_after_lazy_jpeg": _stats_ns(ns_o4a_after),
        "frame_4k_before_attachments_lanczos1920_convert_q87": _stats_ns(ns_o4b_before),
        "frame_4k_after_bilinear1440_cond_rgb_q82": _stats_ns(ns_o4b_after),
        "frame_4k_jpeg_kb_before": kb_before,
        "frame_4k_jpeg_kb_after": kb_after,
    }

    # -----------------------------------------------------------------------
    # Experiment O5: Drag duration under Windows 15.6 ms timer granularity
    # Before: 12 fixed cancel.wait(0.004) steps (~187 ms on 15.6 ms tick)
    # After: time-paced 48 ms target using perf_counter() + interruptible wait
    #        (every point checked, instant cancel wakeup, guaranteed LEFTUP)
    # -----------------------------------------------------------------------
    def _drag_time_paced(d: pc_windows.WindowsDesktop, action: dict, hwnd: int, ar: tuple, cancel: threading.Event):
        with pc_windows._physical_pixels(d.user):
            def guard(point=None):
                d.check(hwnd, cancel)
                if _area_raw(d, hwnd) != ar:
                    raise pc_commands.ControlError(pc_windows._CHANGED)
                if point is not None:
                    target = d.gui.WindowFromPoint(point)
                    if not target or d.gui.GetAncestor(target, 2) != hwnd:
                        raise pc_commands.ControlError("Точка перекрыта другим окном. Управление у вас.")
                pc_win_input._check(cancel)

            wi = d.input
            left, top, width, height = (wi.api.GetSystemMetrics(k) for k in (76, 77, 78, 79))

            def move(px: int, py: int) -> None:
                ev = wi._mouse(0xC001, pc_win_input._absolute(px, left, width),
                               pc_win_input._absolute(py, top, height))
                guard((px, py))
                wi._single(ev)
                if wi.api.GetCursorPos() != (px, py):
                    raise pc_commands.ControlError("Положение курсора изменилось. Управление у вас.")

            x, y, tx, ty = action["x"], action["y"], action["to_x"], action["to_y"]
            guard((tx, ty))
            move(x, y)
            wi._single(wi._mouse(MOUSEEVENTF_LEFTDOWN))
            try:
                duration_s = 0.048
                t_start = time.perf_counter()
                step = 1
                while step <= 12:
                    if cancel.wait(0.004):
                        raise InterruptedError
                    elapsed_s = time.perf_counter() - t_start
                    next_step = min(12, max(step, int(math.ceil((elapsed_s / duration_s) * 12))))
                    mx = x + round((tx - x) * next_step / 12)
                    my = y + round((ty - y) * next_step / 12)
                    move(mx, my)
                    if next_step >= 12:
                        break
                    step = next_step + 1
            finally:
                wi._single(wi._mouse(MOUSEEVENTF_LEFTUP))

    ns_o5_before: list[int] = []
    ns_o5_after: list[int] = []
    for _ in range(10):
        env.reset_counters()
        t0 = time.perf_counter_ns()
        desk.perform({"action": "drag", "x": 100, "y": 100, "to_x": 700, "to_y": 500},
                     TARGET_HWND, area, threading.Event())
        ns_o5_before.append(time.perf_counter_ns() - t0)

        env.reset_counters()
        t0 = time.perf_counter_ns()
        _drag_time_paced(desk, {"action": "drag", "x": 100, "y": 100, "to_x": 700, "to_y": 500},
                         TARGET_HWND, area, threading.Event())
        ns_o5_after.append(time.perf_counter_ns() - t0)

    results["O5_drag_timer_granularity_windows"] = {
        "before_12x_wait_4ms": _stats_ns(ns_o5_before),
        "after_48ms_time_paced_interruptible": _stats_ns(ns_o5_after),
    }

    # -----------------------------------------------------------------------
    # Experiment O6: Direct voice scroll — EnumWindows+psutil for 25 windows
    # vs direct single-HWND check on foreground window (no full EnumWindows)
    # -----------------------------------------------------------------------
    env_w = FakeWin32Env(1920, 1080, extra_windows=30)
    desk_w = build_fake_desktop(env_w, pre_register_target=False)
    ns_o6_before: list[int] = []
    ns_o6_after: list[int] = []
    with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
        for _ in range(100):
            env_w.reset_counters()
            t0 = time.perf_counter_ns()
            rows = desk_w.windows()
            fg = desk_w.foreground()
            active = next((r for r in rows if r["id"] == fg), None)
            ns_o6_before.append(time.perf_counter_ns() - t0)
            assert active is not None and active["id"] == TARGET_HWND

            env_w.reset_counters()
            t0 = time.perf_counter_ns()
            fg = desk_w.foreground()
            tid, pid = desk_w.process.GetWindowThreadProcessId(fg)
            proc = psutil.Process(pid)
            exe = proc.name()
            assert exe.casefold() not in pc_windows._EXCLUDED
            title = desk_w.gui.GetWindowText(fg).strip()
            desk_w.targets[fg] = (tid, pid, proc.create_time(), title)
            active2 = dict(id=fg, title=title[:200], app=exe)
            ns_o6_after.append(time.perf_counter_ns() - t0)
            assert active2["id"] == TARGET_HWND

    results["O6_direct_scroll_single_hwnd_vs_enum_31_windows"] = {
        "before_full_enum_windows_31": _stats_ns(ns_o6_before),
        "after_direct_foreground_hwnd_only": _stats_ns(ns_o6_after),
    }

    return results


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    sys.addaudithook(_safety_audit_hook)
    proc = psutil.Process()
    rss_start_mib = round(proc.memory_info().rss / (1024 * 1024), 2)
    t_all = time.perf_counter_ns()

    machine = collect_machine_info()

    # Build deterministic synthetic 1920x1080 & 3840x2160 frames once
    t_gen0 = time.perf_counter_ns()
    img_1080 = make_synthetic_frame(1920, 1080)
    t_gen1 = time.perf_counter_ns()
    img_4k = make_synthetic_frame(3840, 2160)
    t_gen2 = time.perf_counter_ns()

    try:
        harness_overhead = bench_harness_overhead(img_1080, img_4k)
        cold_start = bench_cold_start()
        local_commands = bench_local_commands()
        frame_prep = bench_frame_preparation(img_1080, img_4k)
        model_proc = bench_model_processing(img_1080, img_4k)
        inter_gap = bench_inter_action_gap(img_1080, img_4k)
        cancel_stop = bench_cancel_to_stop(img_1080)
        before_after = bench_before_after_experiments(img_1080, img_4k)
    finally:
        img_1080.close()
        img_4k.close()

    gc.collect()
    rss_end_mib = round(proc.memory_info().rss / (1024 * 1024), 2)
    total_wall_s = round((time.perf_counter_ns() - t_all) / 1_000_000_000.0, 3)

    unverified_on_real_windows = [
        "Реальный Win32 SendInput / SetWindowsHookExW(WH_KEYBOARD_LL, WH_MOUSE_LL) на живых окнах Windows (заменены поддельным драйвером по правилам безопасности).",
        "Реальный PIL.ImageGrab.grab(window=hwnd) / PrintWindow / DWM захват реального экрана (заменён синтетическими кадрами 1920x1080 и 3840x2160).",
        "Реальный WinRT OcrEngine на живых снимках экрана в режиме text_only=True (DeepSeek).",
        "Реальный WAN RTT / TLS / инференс облачных vision-моделей (исключён по условиям бенчмарка).",
        "Реальное время реакции человека на карточку подтверждения pc.review в WebView2 Dashboard (исключено из локального пути).",
    ]

    report = {
        "benchmark": "astra_google_pc_neon2",
        "scope": "local_only_synthetic_frames_fake_driver_fake_model_zero_network_zero_real_input",
        "total_wall_s": total_wall_s,
        "process_rss_mib": {"start": rss_start_mib, "end": rss_end_mib},
        "synthetic_frame_generation_ms": {
            "1920x1080": round((t_gen1 - t_gen0) / 1_000_000.0, 3),
            "3840x2160": round((t_gen2 - t_gen1) / 1_000_000.0, 3),
        },
        "machine": machine,
        "0_harness_overhead": harness_overhead,
        "1_cold_start": cold_start,
        "2_local_command_to_first_driver_call": local_commands,
        "3_frame_preparation": frame_prep,
        "4_model_response_processing": model_proc,
        "5_inter_action_gap": inter_gap,
        "6_cancel_to_stop": cancel_stop,
        "7_before_after_experiments": before_after,
        "unverified_on_real_windows": unverified_on_real_windows,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
