from contextlib import nullcontext
import os
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from astra_assistant.app import displays
from astra_assistant.app.attachments import FileError


class DisplayTests(unittest.TestCase):
    def setUp(self):
        self.info = {
            1: dict(Device="left", Flags=0, Monitor=(-2, -1, 0, 1)),
            2: dict(Device="main", Flags=1, Monitor=(0, 0, 3, 2)),
        }
        api = Mock()
        api.EnumDisplayMonitors.return_value = [(1, None, None), (2, None, None)]
        api.GetMonitorInfo.side_effect = self.info.__getitem__
        self.enterContext(patch.object(displays, "_physical_pixels", return_value=nullcontext(api)))
        self.capture = self.enterContext(patch.object(displays, "_capture"))
        self.primary, self.left = displays.list_displays()
        self.capture.assert_not_called()

    def test_selection(self):
        self.assertTrue(self.primary["primary"])
        self.assertFalse(self.left["primary"])
        self.assertEqual(self.left["label"], "Экран 2 · 2 × 2")
        self.assertEqual(set(self.left), {"id", "label", "primary"})
        self.capture.return_value = Image.new("RGB", (2, 2))
        with displays.grab(self.left["id"]) as image:
            self.assertIs(image, self.capture.return_value)
        self.capture.assert_called_once_with((-2, -1, 0, 1))

    def test_invalid_or_stale_choice(self):
        self.info[2]["Monitor"] = (0, 0, 4, 2)
        for token in (None, [], "main", self.left["id"]):
            with self.assertRaises(FileError):
                displays.grab(token)
        self.capture.assert_not_called()

    def test_change_during_capture_discards_pixels(self):
        frame = Image.new("RGB", (2, 2))

        def change(bounds):
            self.info[1]["Device"] = "replacement"
            return frame

        self.capture.side_effect = change
        with self.assertRaises(FileError):
            displays.grab(self.left["id"])
        with self.assertRaises(ValueError):
            frame.getpixel((0, 0))


@unittest.skipUnless(os.name == "nt", "Windows GDI")
class NativeTests(unittest.TestCase):
    def test_native_copy_from_memory_only(self):
        import win32gui as gui

        source = gui.CreateCompatibleDC(0)
        self.addCleanup(gui.DeleteDC, source)
        bitmap = gui.CreateCompatibleBitmap(source, 6, 4)
        self.addCleanup(gui.DeleteObject, bitmap)
        previous = gui.SelectObject(source, bitmap)
        self.addCleanup(gui.SelectObject, source, previous)
        gui.PatBlt(source, 0, 0, 6, 4, 0x00000042)  # BLACKNESS
        gui.PatBlt(source, 3, 1, 1, 1, 0x00FF0062)  # WHITENESS
        with patch.object(gui, "GetDC", return_value=source), patch.object(gui, "ReleaseDC"):
            with displays._capture((2, 1, 4, 3)) as image:
                self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))
                self.assertEqual(image.getpixel((1, 0)), (255, 255, 255))
                self.assertEqual(image.getpixel((1, 1)), (0, 0, 0))

    def test_synthetic_dib(self):
        import win32gui as gui

        source = gui.CreateCompatibleDC(0)
        self.addCleanup(gui.DeleteDC, source)
        self.enterContext(patch.object(gui, "GetDC", return_value=source))
        self.enterContext(patch.object(gui, "ReleaseDC"))

        def paint(dest, x, y, width, height, src, left, top, op):
            self.assertEqual((width, height, src, left, top), (1, 2, source, -1, -2))
            gui.SetPixel(dest, 0, 0, 0x0000FF)
            gui.SetPixel(dest, 0, 1, 0xFF0000)

        with patch.object(gui, "BitBlt", side_effect=paint):
            with displays._capture((-1, -2, 0, 0)) as image:
                self.assertEqual(image.mode, "RGB")
                self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
                self.assertEqual(image.getpixel((0, 1)), (0, 0, 255))
