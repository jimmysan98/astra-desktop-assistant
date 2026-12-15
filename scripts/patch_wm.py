from pathlib import Path

path = Path("app/window_manager.py")
content = path.read_text(encoding="utf-8")

target1 = """            SetWindowLong(hwnd, GWL_EXSTYLE, new_style)
            logger.debug(f"Win32 click-through set to {enable} on HWND {hwnd:#x}")
            return enable
        except Exception as e:
            logger.warning(f"Error applying Win32 click-through on HWND {hwnd:#x}: {e}")
            return enable"""

replacement1 = """            SetWindowLong(hwnd, GWL_EXSTYLE, new_style)
            logger.debug(f"Win32 click-through set to {enable} on HWND {hwnd:#x}")
            return enable
        except Exception as e:
            logger.warning(f"Error applying Win32 click-through on HWND {hwnd:#x}: {e}")
            return enable

    @classmethod
    def set_window_icon(cls, window: Any, icon_path: str) -> bool:
        \"\"\"Set native window 32x32 and 16x16 icon from .ico file.\"\"\"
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
            hicon_big = user32.LoadImageW(0, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            hicon_small = user32.LoadImageW(0, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
            return True
        except Exception as e:
            logger.debug(f"Failed to set window icon: {e}")
            return False"""

target2 = """        # Apply initial click-through state if requested
        if config.click_through_on_start:
            self.set_click_through(True)"""

replacement2 = """        # Apply custom application window icon
        icon_path = Path(__file__).resolve().parent.parent / "resources" / "icons" / "astra.ico"
        if icon_path.exists():
            for w in (self.avatar_win, self.dashboard_win):
                if w is not None:
                    Win32Utils.set_window_icon(w, str(icon_path))

        # Apply initial click-through state if requested
        if config.click_through_on_start:
            self.set_click_through(True)"""

content = content.replace(target1.replace("\r\n", "\n"), replacement1.replace("\r\n", "\n"))
content = content.replace(target2.replace("\r\n", "\n"), replacement2.replace("\r\n", "\n"))
path.write_text(content, encoding="utf-8")
print("Successfully patched window_manager.py with set_window_icon")
