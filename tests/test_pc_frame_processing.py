"""Offline image processing regressions. No display, mic, external API or input."""
import ctypes
from io import BytesIO
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image, ImageDraw, ImageGrab
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import attachments, pc_vision as vision
from astra_assistant.app.pc_commands import ControlError


class Capture:
    def __init__(self, size=(1920, 1080), mode="RGB"):
        self.image = Image.new(mode, size, "white")
        self.focus = 11
        self.origin = (-100, 50)
        self.shots = 0

    def field(self, hwnd):
        return self.focus

    def capture(self, hwnd, cancel):
        assert hwnd == 13
        self.shots += 1
        return self.image.copy(), (*self.origin, *self.image.size)


CLICK = dict(action="click", x=120, y=60)


def test_fresh_pixels_before_fast_recheck_and_release(monkeypatch):
    driver = Capture()
    cancel = threading.Event()
    frame = vision.observe(driver, 13, cancel)
    assert frame.size == (1440, 810)
    with Image.open(BytesIO(frame.jpeg)) as decoded:
        assert decoded.size == frame.size
    assert frame._reference is not None
    preview = Mock(wraps=vision._preview)
    monkeypatch.setattr(vision, "_preview", preview)
    vision.recheck(driver, 13, cancel, frame, CLICK)
    assert driver.shots == 2 and frame._reference is None
    preview.assert_not_called()
    # No cached success, even on a second call for the same frame.
    ImageDraw.Draw(driver.image).rectangle((159, 79, 161, 81), fill="black")
    with pytest.raises(ControlError, match="изменилось"):
        vision.recheck(driver, 13, cancel, frame, CLICK)
    assert driver.shots == 3


@pytest.mark.parametrize("size, expected", [
    ((1600, 900), (1440, 810)), ((1080, 1920), (810, 1440)),
    ((3840, 1), (1440, 1)), ((1, 3840), (1, 1440)), ((240, 350), (240, 350)),
])
def test_preview_does_not_mutate_native_pixels(size, expected):
    image = Image.new("RGB", size, "white")
    assert vision._preview(image).size == expected
    assert image.size == size


def test_reused_capture_buffer_cannot_bypass_target_check():
    driver, cancel = Capture(), threading.Event()
    driver.capture = lambda *_: (driver.image, (*driver.origin, *driver.image.size))
    frame = vision.observe(driver, 13, cancel)
    ImageDraw.Draw(driver.image).rectangle((159, 79, 161, 81), fill="black")
    with pytest.raises(ControlError, match="изменилось"):
        vision.recheck(driver, 13, cancel, frame, CLICK)


@pytest.mark.parametrize("change", ["focus", "position", "click", "drag_end", "background", "blank"])
def test_recheck_still_rejects_changed_window(change):
    driver, cancel = Capture(), threading.Event()
    frame = vision.observe(driver, 13, cancel)
    action = dict(action="drag", x=120, y=60, to_x=300, to_y=240)
    if change == "focus":
        driver.focus += 1
    elif change == "position":
        driver.origin = (-99, 50)
    else:
        box = {"click": (159, 79, 161, 81), "drag_end": (398, 318, 402, 322),
               "background": (0, 0, 100, 50), "blank": (0, 0, 1919, 1079)}[change]
        ImageDraw.Draw(driver.image).rectangle(box, fill="black")
    with pytest.raises(ControlError):
        vision.recheck(driver, 13, cancel, frame, action)
    assert frame._reference is None


@pytest.mark.parametrize("size, mode", [((3840, 2160), "RGB"), ((1920, 1080), "RGBA"), ((400, 260), "RGB")])
def test_no_extra_source_for_small_non_rgb_or_oversize_windows(size, mode):
    driver, cancel = Capture(size, mode), threading.Event()
    frame = vision.observe(driver, 13, cancel)
    assert frame._reference is None and max(frame.size) <= 1440
    vision.recheck(driver, 13, cancel, frame, CLICK)
    assert driver.shots == 2


@pytest.mark.parametrize("count", [1, 64, 65])
def test_changed_pixels_outside_target_preserve_caret_threshold(count):
    driver, cancel = Capture((400, 250)), threading.Event()
    frame = vision.observe(driver, 13, cancel)
    ImageDraw.Draw(driver.image).line((3, 4, 2+count, 4), fill="black")
    if count > 64:
        with pytest.raises(ControlError):
            vision.recheck(driver, 13, cancel, frame, CLICK)
    else:
        vision.recheck(driver, 13, cancel, frame, CLICK)


def test_cancel_while_resizing_skips_ocr_and_jpeg(monkeypatch):
    driver, cancel = Capture(), threading.Event()
    original = vision._preview

    def resize(image):
        result = original(image)
        cancel.set()
        return result

    monkeypatch.setattr(vision, "_preview", resize)
    monkeypatch.setattr(vision, "encode_frame", Mock())
    monkeypatch.setattr(attachments, "_ocr", Mock())
    for text_only in (False, True):
        cancel.clear()
        with pytest.raises(InterruptedError):
            vision.observe(driver, 13, cancel, text_only=text_only)
    vision.encode_frame.assert_not_called()
    attachments._ocr.assert_not_called()


def test_ocr_word_limit_stops_winrt_iteration():
    def words():
        bounds = SimpleNamespace(x=1, y=2, width=8, height=10)
        for i in range(500):
            yield SimpleNamespace(text=str(i), bounding_rect=bounds)
        raise AssertionError("Read unused OCR output")

    items = attachments._word_centres([SimpleNamespace(words=words())])
    assert len(items) == 500 and items[-1] == ["499", 5, 7]


def test_attachment_expiry_releases_old_images_on_get_and_put(monkeypatch):
    clock = Mock(return_value=1.0)
    monkeypatch.setattr(attachments, "time", SimpleNamespace(monotonic=clock))
    store = attachments.Attachments()
    shot = attachments.Attachment("frame.jpg", "", b"test")
    first = store.put("a", shot)
    clock.return_value = 1801
    assert store.get("a", first) is shot
    second = store.put("b", shot)
    clock.return_value = 1802
    assert store.get("b", second) is shot and first not in store.items
    with pytest.raises(attachments.FileError):
        store.get("a", second)
    clock.return_value = 4000
    third = store.put("a", shot)
    assert list(store.items) == [third]
    for _ in range(12):
        store.put("a", shot)
    assert len(store.items) == 12 and third not in store.items


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L"])
def test_jpeg_preserves_orientation_and_transparency(mode, monkeypatch):
    async def no_text(_):
        return ""

    monkeypatch.setattr(attachments, "_ocr", no_text)
    image = Image.new(mode, (64, 32), 0 if mode == "RGBA" else "white")
    image.getexif()[274] = 6  # rotate 90 degrees
    attachment = attachments._image("frame.jpg", image)
    with Image.open(BytesIO(attachment.jpeg)) as jpg:
        assert jpg.size == (32, 64)
        assert jpg.getpixel((1, 2)) == (255, 255, 255)


@pytest.mark.skipif(sys.platform != "win32", reason="WinForms")
@pytest.mark.parametrize("visible, flush, blocked, delay", [
    ([False], 0, False, False),
    ([False, False], 1, False, True),
    ([True, False], 0, False, True),
    ([True, True], 0, True, True),
])
def test_screen_capture_waits_for_compositor_and_restores_window(
        visible, flush, blocked, delay, monkeypatch):
    import win32gui
    from astra_assistant.app.window_manager import Win32Utils

    window = Mock()
    wait = Mock()
    present = Mock(return_value=flush)
    grab = Mock(return_value=Image.new("RGB", (10, 10), "white"))
    monkeypatch.setattr(Win32Utils, "get_hwnd", lambda win: 77)
    monkeypatch.setattr(win32gui, "IsWindow", lambda _: True)
    monkeypatch.setattr(win32gui, "IsWindowVisible", Mock(side_effect=visible))
    monkeypatch.setattr(ctypes.windll.dwmapi, "DwmFlush", present)
    monkeypatch.setattr(attachments, "time", SimpleNamespace(sleep=wait))
    monkeypatch.setattr(ImageGrab, "grab", grab)
    monkeypatch.setattr(attachments, "_image", lambda name, img: "rendered")
    if blocked:
        with pytest.raises(attachments.FileError):
            attachments.screenshot(window)
        grab.assert_not_called()
    else:
        assert attachments.screenshot(window) == "rendered"
        grab.assert_called_once()
    assert wait.called == delay
    assert present.called == (not visible[0])
    window.hide.assert_called_once()
    window.show.assert_called_once()
