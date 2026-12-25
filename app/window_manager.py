"""Astra Desktop Assistant — Window Manager & Win32 Orchestration.

Module: astra_assistant.app.window_manager
Reference Specification: ORIGINAL_REQUEST.md (R2), PROJECT.md (Feature 7, Feature 8)
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

try:
    import webview  # pywebview
    from webview.window import Window
    HAS_WEBVIEW = True
except ImportError:
    webview = None  # type: ignore
    Window = Any  # type: ignore
    HAS_WEBVIEW = False

from astra_assistant.app.config import (
    AVATAR_HTML,
    DASHBOARD_HTML,
    DEFAULT_AVATAR_WINDOW,
    DEFAULT_DASHBOARD_WINDOW,
    WindowSettings,
    config,
)

logger = logging.getLogger("astra_assistant.window_manager")

# ---------------------------------------------------------------------------
# Win32 Extended Window Style Constants
# ---------------------------------------------------------------------------
GWL_EXSTYLE: int = -20
WS_EX_TRANSPARENT: int = 0x00000020
WS_EX_LAYERED: int = 0x00080000
WS_EX_NOACTIVATE: int = 0x08000000
WS_EX_TOOLWINDOW: int = 0x00000080

SM_CXSCREEN: int = 0
SM_CYSCREEN: int = 1

# Win32 user32 handle (64-bit safe argtypes/restype)
LONG_PTR = ctypes.c_ssize_t
user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None


def _configure_user32(dll: Any) -> None:
    """Configure explicit 64-bit-safe ctypes signatures on user32."""
    if dll is None:
        return
    dll.GetSystemMetrics.argtypes = (ctypes.c_int,)
    dll.GetSystemMetrics.restype = ctypes.c_int

    get_long = getattr(dll, "GetWindowLongPtrW", getattr(dll, "GetWindowLongW", None))
    set_long = getattr(dll, "SetWindowLongPtrW", getattr(dll, "SetWindowLongW", None))
    if get_long is not None:
        get_long.argtypes = (wintypes.HWND, ctypes.c_int)
        get_long.restype = LONG_PTR
    if set_long is not None:
        set_long.argtypes = (wintypes.HWND, ctypes.c_int, LONG_PTR)
        set_long.restype = LONG_PTR

    dll.LoadImageW.argtypes = (
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    dll.LoadImageW.restype = wintypes.HANDLE

    dll.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, ctypes.c_size_t, LONG_PTR)
    dll.SendMessageW.restype = LONG_PTR


_configure_user32(user32)


# ---------------------------------------------------------------------------
# Win32 Helper Utilities
# ---------------------------------------------------------------------------
class Win32Utils:
    """Low-level Windows user32 helper routines for HWND and window styles."""

    @staticmethod
    def get_screen_resolution() -> Tuple[int, int]:
        """Return desktop (width, height) in screen pixels."""
        if user32:
            try:
                w = user32.GetSystemMetrics(SM_CXSCREEN)
                h = user32.GetSystemMetrics(SM_CYSCREEN)
                if w > 0 and h > 0:
                    return w, h
            except Exception as e:
                logger.debug(f"Failed to query Win32 screen metrics: {e}")
        return 1920, 1080

    @staticmethod
    def get_hwnd(window: Any) -> int:
        """Extract native Win32 HWND from pywebview window instance."""
        if not window:
            return 0
        if hasattr(window, "native") and window.native:
            handle = getattr(window.native, "Handle", None)
            if handle is not None:
                # WinForms IntPtr support
                if hasattr(handle, "ToInt64"):
                    return int(handle.ToInt64())
                if hasattr(handle, "ToInt32"):
                    return int(handle.ToInt32())
                try:
                    return int(handle)
                except (ValueError, TypeError):
                    pass
        return 0

    @classmethod
    def set_click_through(cls, window: Any, enable: bool) -> bool:
        """Toggle WS_EX_TRANSPARENT | WS_EX_LAYERED on window HWND.

        When enabled, mouse clicks pass directly through the transparent regions
        to applications underneath. When disabled, the window receives user input.
        """
        if not user32:
            logger.debug("Win32 user32 not available; skipping click-through")
            return enable

        hwnd = cls.get_hwnd(window)
        if not hwnd:
            logger.debug("Native HWND not found for window; skipping Win32 click-through")
            return enable

        try:
            # Prefer 64-bit safe pointers on x64 Windows
            GetWindowLong = getattr(user32, "GetWindowLongPtrW", getattr(user32, "GetWindowLongW", None))
            SetWindowLong = getattr(user32, "SetWindowLongPtrW", getattr(user32, "SetWindowLongW", None))

            if not GetWindowLong or not SetWindowLong:
                return enable

            hwnd_arg = wintypes.HWND(hwnd)
            style = int(GetWindowLong(hwnd_arg, GWL_EXSTYLE)) | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            if enable:
                new_style = style | WS_EX_TRANSPARENT | WS_EX_LAYERED
            else:
                new_style = (style & ~WS_EX_TRANSPARENT) | WS_EX_LAYERED

            SetWindowLong(hwnd_arg, GWL_EXSTYLE, LONG_PTR(new_style))
            logger.debug(f"Win32 click-through set to {enable} on HWND {hwnd:#x}")
            return enable
        except Exception as e:
            logger.warning(f"Error applying Win32 click-through on HWND {hwnd:#x}: {e}")
            return enable

    @classmethod
    def set_window_icon(cls, window: Any, icon_path: str) -> bool:
        """Set native window 32x32 and 16x16 icon from .ico file."""
        if not user32 or not Path(icon_path).exists():
            return False
        hwnd = cls.get_hwnd(window)
        if not hwnd:
            return False
        try:
            LR_LOADFROMFILE = 0x00000010
            IMAGE_ICON = 1
            WM_SETICON = 0x0080
            ICON_SMALL = 0
            ICON_BIG = 1
            hicon_big = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            hicon_small = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if hicon_big:
                user32.SendMessageW(wintypes.HWND(hwnd), WM_SETICON, ICON_BIG, LONG_PTR(hicon_big))
            if hicon_small:
                user32.SendMessageW(wintypes.HWND(hwnd), WM_SETICON, ICON_SMALL, LONG_PTR(hicon_small))
            return True
        except Exception as e:
            logger.debug(f"Failed to set window icon: {e}")
            return False


# ---------------------------------------------------------------------------
# Window Manager Class
# ---------------------------------------------------------------------------
class WindowManager:
    """Orchestrates pywebview dual-window lifecycle and native Win32 properties."""

    def __init__(
        self,
        avatar_window: Optional[Any] = None,
        dashboard_window: Optional[Any] = None,
    ) -> None:
        self.avatar_win = avatar_window
        self.dashboard_win = dashboard_window
        self.command_bar = None
        self.click_through_enabled: bool = False

        from .overlay import DesktopOverlay
        self.overlay = DesktopOverlay(self)
        self._avatar_visible: bool = True
        self._dashboard_visible: bool = True

    # -----------------------------------------------------------------------
    # Window Creation
    # -----------------------------------------------------------------------
    def create_windows(
        self,
        js_api: Optional[Any] = None,
        avatar_settings: Optional[WindowSettings] = None,
        dashboard_settings: Optional[WindowSettings] = None,
        *,
        compact: bool = False,
    ) -> Tuple[Any, Any]:
        """Instantiate pywebview windows for Avatar Overlay and Dashboard."""
        if not HAS_WEBVIEW or webview is None:
            raise RuntimeError("pywebview module is not installed or available.")

        screen_w, screen_h = Win32Utils.get_screen_resolution()
        if compact:
            self.overlay.remember_foreground()

        av_cfg = avatar_settings or config.avatar_window
        dash_cfg = dashboard_settings or config.dashboard_window

        # Calculate initial positions
        # Avatar: bottom right corner with margin
        avatar_x = max(0, screen_w - av_cfg.width - 30)
        avatar_y = max(0, screen_h - av_cfg.height - 50)

        # Dashboard: centered on desktop
        dash_x = max(0, (screen_w - dash_cfg.width) // 2)
        dash_y = max(0, (screen_h - dash_cfg.height) // 2)

        # 1. Create Avatar Overlay Window
        # pywebview excludes file:// URLs from the loopback HTTP server.
        # Both pages need the same HTTP origin for modules, VRM assets and the WS handshake.
        import mimetypes
        mimetypes.add_type("text/javascript", ".mjs")
        avatar_url = str(AVATAR_HTML.resolve())
        self.avatar_win = webview.create_window(
            title=av_cfg.title,
            url=avatar_url,
            html=None,
            js_api=js_api,
            width=av_cfg.width,
            height=av_cfg.height,
            x=avatar_x,
            y=avatar_y,
            resizable=av_cfg.resizable,
            fullscreen=False,
            min_size=av_cfg.min_size,
            hidden=False,
            frameless=av_cfg.frameless,
            easy_drag=False,  # The avatar distinguishes touches, dragging and the action menu.
            shadow=False,
            focus=False,
            on_top=True,
            transparent=True,
            background_color="#010203",
        )

        # 2. Create Dashboard Window
        # Only marked title bar surfaces can move the window, never their buttons or inputs.
        webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True
        dash_url = str(DASHBOARD_HTML.resolve())
        self.dashboard_win = webview.create_window(
            title=dash_cfg.title,
            url=dash_url,
            html=None,
            js_api=js_api,
            width=dash_cfg.width,
            height=dash_cfg.height,
            x=dash_x,
            y=dash_y,
            resizable=dash_cfg.resizable,
            fullscreen=False,
            min_size=dash_cfg.min_size,
            hidden=compact,
            frameless=dash_cfg.frameless,
            easy_drag=False,  # Older profiles enable dragging from anywhere, including the canvas.
            shadow=True,
            focus=True,
            on_top=dash_cfg.on_top,
            transparent=dash_cfg.transparent,
        )

        for win in (self.avatar_win, self.dashboard_win):
            if win is not None:
                try:
                    setattr(win, "_serializable", False)
                except Exception:
                    pass

        from .overlay import configure_webview_composition, prepare_form
        configure_webview_composition()
        if compact:
            from .command_bar import CommandBar
            from .overlay import BAR_WIDTH, BAR_HEIGHT
            self._dashboard_visible = False
            bar = self.command_bar = CommandBar(self, js_api)
            bar._width = min(BAR_WIDTH, max(320, screen_w - 24))
            bar_x = min(screen_w - bar._width - 6, avatar_x + (av_cfg.width - bar._width) // 2)
            surface = webview.create_window(
                title="Астра · Команды", url=str((DASHBOARD_HTML.parent / "bar.html").resolve()),
                js_api=bar, width=bar._width, height=BAR_HEIGHT, min_size=(300, 76),
                x=max(0, bar_x), y=max(6, avatar_y - BAR_HEIGHT), resizable=False,
                frameless=True, easy_drag=False, shadow=False, focus=True, on_top=True,
                transparent=True, background_color="#010203")
            surface.events.before_show += prepare_form
            bar._attach(surface)
        if hasattr(self.avatar_win, "events"):
            self.avatar_win.events.before_show += prepare_form
            self.avatar_win.events.loaded += self.overlay.start
            self.avatar_win.events.closed += self.overlay.stop

        # Apply custom application window icon
        icon_path = Path(__file__).resolve().parent.parent / "resources" / "icons" / "astra-v2.ico"
        if icon_path.exists():
            for w in (self.avatar_win, self.dashboard_win):
                if w is not None and hasattr(w, "events"):
                    def set_icon(window=w):
                        Win32Utils.set_window_icon(window, str(icon_path))
                    w.events.shown += set_icon

        # Apply initial click-through state if requested
        if config.click_through_on_start:
            self.set_click_through(True)

        return self.avatar_win, self.dashboard_win

    # -----------------------------------------------------------------------
    # Native Click-Through Management
    # -----------------------------------------------------------------------
    def set_click_through(self, enabled: bool) -> bool:
        """Toggle mouse click pass-through on the avatar overlay window."""
        self.click_through_enabled = bool(enabled)
        if self.avatar_win:
            # Sync attribute on mock objects if present
            if hasattr(self.avatar_win, "click_through"):
                self.avatar_win.click_through = self.click_through_enabled
            Win32Utils.set_click_through(self.avatar_win, self.click_through_enabled)
        return self.click_through_enabled

    def toggle_click_through(self, enabled: Optional[bool] = None) -> bool:
        """Toggle or set click-through on the avatar overlay."""
        target_state = not self.click_through_enabled if enabled is None else bool(enabled)
        return self.set_click_through(target_state)

    def set_avatar_anchor(self, anchor: str, feet: Optional[float] = None) -> Dict[str, Any]:
        """Select a desktop motion or rest mode and optional feet ratio."""
        state = self.overlay.place(anchor, feet=feet)
        state["click_through"] = self.click_through_enabled
        return state

    def get_overlay_state(self) -> Dict[str, Any]:
        """Return current overlay anchor, pose, hotkey, and click-through state."""
        state = self.overlay.get_state()
        state["click_through"] = self.click_through_enabled
        return state

    # -----------------------------------------------------------------------
    # Window Visibility & State Control
    # -----------------------------------------------------------------------
    def show_window(self, window_name: str) -> None:
        """Show specified window ('avatar' or 'dashboard')."""
        if window_name == "avatar" and self.overlay.running:
            self.overlay.show(True)
            return
        target = self._get_target_window(window_name)
        if target:
            if hasattr(target, "show"):
                target.show()
            if hasattr(target, "restore"):
                target.restore()
            self._set_visibility_state(window_name, True)

    def hide_window(self, window_name: str) -> None:
        """Hide specified window ('avatar' or 'dashboard')."""
        if window_name == "avatar" and self.overlay.running:
            self.overlay.show(False)
            return
        target = self._get_target_window(window_name)
        if target:
            if hasattr(target, "hide"):
                target.hide()
            self._set_visibility_state(window_name, False)

    def toggle_window(self, window_name: str) -> None:
        """Toggle visibility of specified window."""
        target = self._get_target_window(window_name)
        if not target:
            logger.debug(f"toggle_window called for unknown window: {window_name}")
            return

        is_visible = self.is_window_visible(window_name)
        if is_visible:
            self.hide_window(window_name)
        else:
            self.show_window(window_name)

    def toggle_all(self) -> None:
        """Global toggle: if both are hidden, show both; otherwise hide both."""
        av_vis = self.is_window_visible("avatar")
        dash_vis = self.is_window_visible("dashboard")

        if not av_vis and not dash_vis:
            self.show_window("avatar")
            self.show_window("dashboard")
        else:
            self.hide_window("avatar")
            self.hide_window("dashboard")

    def minimize_window(self, window_name: str) -> None:
        """Minimize specified window."""
        target = self._get_target_window(window_name)
        if target and hasattr(target, "minimize"):
            target.minimize()
            self._set_visibility_state(window_name, False)

    def maximize_window(self, window_name: str) -> None:
        """Maximize specified window (or restore if already maximized)."""
        target = self._get_target_window(window_name)
        if target:
            if hasattr(target, "maximize"):
                target.maximize()
            elif hasattr(target, "restore"):
                target.restore()

    def restore_window(self, window_name: str) -> None:
        """Restore specified window from minimized or maximized state."""
        target = self._get_target_window(window_name)
        if target and hasattr(target, "restore"):
            target.restore()
            self._set_visibility_state(window_name, True)

    def is_window_visible(self, window_name: str) -> bool:
        """Determine whether specified window is currently visible."""
        target = self._get_target_window(window_name)
        if not target:
            return False

        if hasattr(target, "visible"):
            return bool(target.visible)

        if window_name == "avatar":
            return self._avatar_visible
        if window_name == "dashboard":
            return self._dashboard_visible
        return False

    def close_all(self) -> None:
        """Destroy and close all pywebview windows."""
        self.overlay.stop()
        if self.command_bar:
            self.command_bar._shutdown()
        for win in (self.command_bar and self.command_bar._window, self.dashboard_win, self.avatar_win):
            if win and hasattr(win, "destroy"):
                try:
                    win.destroy()
                except Exception as e:
                    logger.debug(f"Error destroying window: {e}")

    # -----------------------------------------------------------------------
    # Internal Helpers
    # -----------------------------------------------------------------------
    def _get_target_window(self, window_name: str) -> Optional[Any]:
        if window_name == "avatar":
            return self.avatar_win
        if window_name == "dashboard":
            return self.dashboard_win
        return None

    def _set_visibility_state(self, window_name: str, visible: bool) -> None:
        target = self._get_target_window(window_name)
        if target and hasattr(target, "visible"):
            target.visible = visible

        if window_name == "avatar":
            self._avatar_visible = visible
        elif window_name == "dashboard":
            self._dashboard_visible = visible
