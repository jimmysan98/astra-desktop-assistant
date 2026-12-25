"""Minimal regression test for C3 (PC08): HiDPI blinking caret aborts recheck()."""
import asyncio

from PIL import Image, ImageDraw

from astra_assistant.app import attachments
from .test_google_pc_safety import (
    FakeWin32Env,
    _FakeWindowState,
    _enforce_loopback_only,  # noqa: F401
    _extract_input_events,
)
from .test_pc_control import case  # noqa: F401


def test_hidpi_blinking_caret_outside_target_does_not_abort_recheck(case, monkeypatch):
    env = FakeWin32Env()
    env.install_patches(monkeypatch)
    env.add_window(
        _FakeWindowState(
            1001,
            "Заметки — Блокнот",
            "notepad.exe",
            rect=(150, 150, 1350, 1050),
            client_origin=(150, 195),
            client_size=(1200, 855),
        ),
        foreground=True,
    )
    base = Image.new("RGB", (1200, 855), "white")
    with_caret = base.copy()
    # A 2x36 px (72 px) HiDPI blinking caret far away (>550 px) from target (600, 420).
    ImageDraw.Draw(with_caret).rectangle((40, 40, 41, 75), fill="black")
    env.frame_images[1001] = base
    case.pc.driver_factory = env.make_desktop

    async def ocr(image, *, label):
        assert label == "Привет"
        return [(600, 420)]

    def decide(msg):
        if msg["preview"]:
            env.frame_images[1001] = with_caret
        return 0

    case.decide = decide
    monkeypatch.setattr(attachments, "_ocr", ocr)

    reply = asyncio.run(case.send("В окне Блокнот найди слово Привет и выдели его"))
    assert not case.calls
    assert reply == "Готово."
    events = _extract_input_events(env.call_log)
    assert [e.split("(")[0] for e in events] == [
        "send_input:MOUSE_MOVE",
        "send_input:MOUSE_LEFT_DOWN",
        "send_input:MOUSE_LEFT_UP",
        "send_input:MOUSE_LEFT_DOWN",
        "send_input:MOUSE_LEFT_UP",
    ]
    assert "MOUSE_MOVE(750,615," in events[0]
