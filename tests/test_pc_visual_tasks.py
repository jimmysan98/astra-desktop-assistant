"""A synthetic window, real routing and no external model, input or screen access."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

from .test_pc_control import case, enable_cloud
from astra_assistant.app import attachments, pc_control
from astra_assistant.app.pc_commands import ControlError, pc_request, to_pixels


def reviews(case):
    return [event for event in case.turns if event["type"] == "pc.review"]


@pytest.mark.parametrize("line,spoken", [
    ("В окне Блокнот найди слово Привет и выдели его", False),
    ("Астра в окне Блокнот найди слово Привет и выдели его", True),
    ("ПК, задача: в окне Блокнот найди слово Привет и выдели его", False),
])
def test_named_goal_uses_fresh_window_for_each_step(case, monkeypatch, line, spoken):
    enable_cloud(case, monkeypatch, "gemini")
    case.replies = [[json.dumps(action)] for action in [
        dict(action="click", x=200, y=100),
        dict(action="type", text="Привет"),
        dict(action="key", keys=["enter"]),
        dict(action="done", text="Совпадение выделено."),
    ]]
    async def run():
        loop = asyncio.get_running_loop()
        perform = case.driver.perform

        def edit(action, hwnd, area, cancel):
            perform(action, hwnd, area, cancel)
            # Repaint after input has returned, as a native application would.
            loop.call_soon_threadsafe(loop.call_later, .02, case.driver.image.paste,
                                      "black", (0, 0, 80 * len(case.calls), 50))

        case.driver.perform = edit
        return await case.send(line, spoken=spoken)

    assert "Совпадение выделено" in asyncio.run(run())
    assert [m["step"] for m in reviews(case)] == [None, 1, 2, 3]
    assert all(m["windows"] == ["notepad.exe — Отчёт"] for m in reviews(case))
    assert len({m["token"] for m in reviews(case)}) == 4
    assert [action["action"] for hwnd, action in case.driver.events if hwnd == 20] == ["click", "type", "key"]
    assert len({messages[-1]["images"][0] for messages in case.calls}) == 4
    for n, messages in enumerate(case.calls):
        payload = json.loads(messages[-1]["content"])
        assert payload["request"] == "найди слово Привет и выдели его"
        assert len(payload["executed"]) == n
        assert payload["remaining_actions"] == 5 - n


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 input structures")
@pytest.mark.parametrize("takeover", [False, True])
def test_visual_task_through_win32_input_with_fake_user32(case, monkeypatch, takeover):
    from .test_google_pc_safety import FakeWin32Env, _FakeWindowState, _extract_input_events

    enable_cloud(case, monkeypatch, "gemini")
    env = FakeWin32Env()
    env.install_patches(monkeypatch)
    env.add_window(_FakeWindowState(1001, "Заметки", "notepad.exe"), foreground=True)
    case.pc.driver_factory = env.make_desktop
    case.replies = [['{"action":"click","x":120,"y":80}'], ['{"action":"type","text":"Ёж"}'],
                    ['{"action":"key","keys":["enter"]}'], ['{"action":"done","text":"Текст введён."}']]
    if takeover:
        def intervene(seq, *_):
            if seq == 1:  # The click was accepted. No further input should follow.
                env.inject_hook_event("mouse", injected=False, tag=0)
        env.on_send_input = intervene

    reply = asyncio.run(case.send("ПК, задача: в окне Блокнот кликни в поле, введи Ёж и нажми Enter"))
    assert not env.hooks and not case.pc.active and case.pc._pending is None
    events = _extract_input_events(env.call_log)
    assert [e.split("(")[0] for e in events[:3]] == [
        "send_input:MOUSE_MOVE", "send_input:MOUSE_LEFT_DOWN", "send_input:MOUSE_LEFT_UP"]
    assert "MOUSE_MOVE(220,210," in events[0]
    if takeover:
        assert reply == pc_control.STOPPED and len(case.calls) == 1 and len(events) == 3
    else:
        assert "Текст введён." in reply and len(case.calls) == 4 and len(events) == 9
        assert "'Ё'" in events[3] and "'ж'" in events[5] and "vk=13" in events[7]
        assert all("KEY_UP" in events[i] for i in (4, 6, 8))


@pytest.mark.parametrize("line", ["ПК, задача: напечатай Привет", "Введи «Астра» и нажми Enter",
                                  "в окне Блокнот: введи Астра, затем нажми Enter"])
def test_compound_goal_cannot_be_typed_verbatim_or_shared_on_denial(case, monkeypatch, line):
    enable_cloud(case, monkeypatch)
    case.decide = lambda _: None
    assert asyncio.run(case.send(line)) == pc_control.STOPPED
    assert len(reviews(case)) == 1 and reviews(case)[0]["cloud"]
    assert not case.driver.captures and not case.driver.events and not case.calls


def test_quoted_literal_remains_local(case):
    assert asyncio.run(case.send("Напечатай «Сначала выбери цвет и нажми Enter»")) == "Готово."
    assert case.driver.events[-1][1] == dict(action="type", text="Сначала выбери цвет и нажми Enter")
    assert not case.driver.captures and not case.calls


def test_comma_in_literal_does_not_request_cloud(case, monkeypatch):
    enable_cloud(case, monkeypatch)
    reply = asyncio.run(case.send('В окне "Блокнот" напечатай Привет, найди меня позже'))
    assert reply == "Готово."
    assert case.driver.events[-1] == (20, dict(action="type", text="Привет, найди меня позже"))
    assert not case.calls


def test_single_visible_word_can_be_double_clicked_without_cloud(case, monkeypatch):
    async def ocr(image, *, label):
        assert label == "Привет"
        return [(110, 80)]
    monkeypatch.setattr(attachments, "_ocr", ocr)
    assert asyncio.run(case.send("В окне Блокнота найди слово Привет и выдели его")) == "Готово."
    assert case.driver.events[-1] == (20, dict(action="double_click", x=-890, y=105))
    assert not case.calls and len(reviews(case)) == 2


@pytest.fixture
def win32_fixture(case, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Win32 input structures")
    from .test_google_pc_safety import FakeWin32Env, _FakeWindowState

    env = FakeWin32Env()
    env.install_patches(monkeypatch)
    window = env.add_window(_FakeWindowState(1001, "Заметки", "notepad.exe"), foreground=True)
    case.pc.driver_factory = env.make_desktop
    return env, window


@pytest.mark.parametrize("popup", [False, True])
def test_delayed_find_dialog_cannot_redirect_text_into_document(case, win32_fixture, monkeypatch, popup):
    from .test_google_pc_safety import _FakeWindowState, _extract_input_events
    env, window = win32_fixture
    enable_cloud(case, monkeypatch)
    case.replies = [['{"action":"key","keys":["ctrl","f"]}'], ['{"action":"type","text":"Привет"}']]

    def decide(msg):
        if msg["step"] == 2:
            env.add_window(_FakeWindowState(1099, "Найти", "notepad.exe", cls="#32770"), foreground=not popup)
            if popup:
                window.popup = 1099
        return 0

    case.decide = decide
    reply = asyncio.run(case.send("В окне Блокнот найди слово Привет и выдели его"))
    assert ("отдельный диалог" if popup else "Фокус перешёл") in reply
    assert len(_extract_input_events(env.call_log)) == 4  # Ctrl+F only
    assert "gui.SetForegroundWindow(1001)" not in env.call_log


def test_delayed_unsaved_marker_tolerated_but_not_a_tab_change(win32_fixture):
    env, window = win32_fixture
    desktop = env.make_desktop()
    desktop.windows()
    cancel = threading.Event()
    _, area = desktop.capture(1001, cancel)
    desktop.perform(dict(action="type", text="x"), 1001, area, cancel)
    window.title = "*Заметки"
    desktop.capture(1001, cancel)
    desktop.focus(1001, cancel)
    window.title = "Другой документ"
    with pytest.raises(ControlError):
        desktop.focus(1001, cancel)


def test_scaled_client_maps_both_corners_and_rejects_logical_frame(win32_fixture):
    env, window = win32_fixture
    desktop = env.make_desktop()
    desktop.windows()
    env.gui.ClientToScreen = lambda hwnd, point: (150 + round(1.5 * point[0]), 195 + round(1.5 * point[1]))
    window.rect = (150, 150, 1350, 1050)
    cancel = threading.Event()
    assert desktop.area(1001) == (150, 195, 1200, 855)
    with pytest.raises(ControlError, match="сопоставить"):
        desktop.capture(1001, cancel)
    env.frame_images[1001] = Image.new("RGB", (1200, 855), "white")
    image, area = desktop.capture(1001, cancel)
    point = to_pixels(dict(action="click", x=600, y=450), area, image.size)
    assert point == dict(action="click", x=750, y=645)


def test_hidden_border_with_ambiguous_frame_origin_cancels_capture(win32_fixture):
    env, window = win32_fixture
    window.rect = (92, 130, 892, 700)
    env.monitor_rect = (0, 0, 850, 1080)
    desktop = env.make_desktop()
    desktop.windows()
    with pytest.raises(ControlError, match="границы"):
        desktop.capture(1001, threading.Event())


def test_centre_computed_after_restore(case, win32_fixture):
    env, window = win32_fixture
    window.iconic = True
    window.client_origin = (-32000, -32000)
    def restore(*args):
        window.iconic = False
        window.client_origin = (100, 130)
    env.user.ShowWindowAsync = restore
    assert asyncio.run(case.send("Кликни по центру окна")) == "Готово."
    assert env.cursor_pos == (500, 415)


@pytest.mark.parametrize("line", ["Что видишь в окне?", "Опиши окно", "В окне Блокнот прочитай заголовок"])
def test_read_only_has_no_action_path_even_for_valid_model_input(case, monkeypatch, line):
    enable_cloud(case, monkeypatch)
    case.replies = [['{"action":"key","keys":["enter"]}']]
    assert "отклонено" in asyncio.run(case.send(line))
    assert len(reviews(case)) == 1 and "Только просмотр" in reviews(case)[0]["cloud"]
    assert "Только наблюдение" in case.calls[0][0]["content"]
    assert len(case.calls) == case.driver.captures == 1
    assert all(kind == "focus" for kind, _ in case.driver.events)


def test_named_inspection_voice_requires_name_and_never_sends_title(case, monkeypatch):
    enable_cloud(case, monkeypatch)
    case.replies = [['{"action":"done","text":"Вижу таблицу."}']]
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(case.send("Что видно в окне Блокнот?", spoken=True))
    assert not case.calls
    assert asyncio.run(case.send("Астра, что видно в окне Блокнот?", spoken=True)) == "Вижу таблицу."
    assert case.driver.events == [("focus", 20)]
    assert "Блокнот" not in case.calls[0][-1]["content"]


def test_drag_review_has_both_scaled_points(case, monkeypatch):
    enable_cloud(case, monkeypatch)
    case.driver.image = Image.new("RGB", (2880, 1440), "white")
    case.replies = [['{"action":"drag","x":0,"y":40,"to_x":1439,"to_y":719}'],
                    ['{"action":"done","text":"Готово."}']]
    assert "Готово." in asyncio.run(case.send("ПК, задача: перетащи круг в квадрат"))
    action = reviews(case)[1]
    assert action["point"] == [.5 / 1440, 40.5 / 720]
    assert action["destination"] == [1439.5 / 1440, 719.5 / 720]
    assert case.driver.events[-1][1] == dict(action="drag", x=-999, y=106, to_x=1879, to_y=1464)


@pytest.mark.parametrize("outcome", ["ok", "ambiguous", "missing", "stale", "denied", "cancel", "invalid"])
def test_explicit_label_local_even_with_cloud_enabled(case, monkeypatch, outcome):
    enable_cloud(case, monkeypatch)
    points = {"ambiguous": [(120, 80), (10, 20)], "missing": [], "invalid": [(800, 600)]}

    async def ocr(image, *, label):
        assert label == "Новый чат"
        return points.get(outcome, [(120, 80)])

    def approve(msg):
        assert not msg["cloud"]
        if not msg["preview"]:
            assert not case.driver.captures
            return None if outcome == "denied" else 0
        assert msg["point"] == [120.5 / 800, 80.5 / 600]
        assert case.api.pc_preview(msg["token"])
        if outcome == "stale":
            case.driver.image.putpixel((120, 80), (0, 0, 0))
        return None if outcome == "cancel" else 0

    case.decide = approve
    monkeypatch.setattr(attachments, "_ocr", ocr)
    reply = asyncio.run(case.send("В окне Блокнот кликни по надписи «Новый чат»"))
    assert not case.calls
    case.svc.keys.require.assert_not_called()
    assert not any(m["type"] == "chat.screen" for m in case.turns)
    if outcome == "ok":
        assert reply == "Готово." and case.driver.captures == 2
        assert case.driver.events[-1] == (20, dict(action="click", x=-880, y=105))
    else:
        assert reply != "Готово." and all(kind == "focus" for kind, _ in case.driver.events)
        if outcome == "denied":
            assert not case.driver.captures
        if outcome in points:
            assert len(reviews(case)) == 1


def test_ocr_local_exact_words_no_cross_line_or_wide_gaps():
    def row(*entries):
        return SimpleNamespace(words=[
            SimpleNamespace(text=text, bounding_rect=SimpleNamespace(x=x, y=5, width=40, height=20))
            for text, x in entries])
    lines = [row(("Нет", 0), ("сети", 48)), row(("нет", 50)), row(("сети", 10)),
             row(("нет", 0), ("сети", 95)), row(("нет", 0), ("сетей", 45))]
    assert attachments._label_centres(lines, "нет сети") == [(20, 15)]
    assert attachments._label_centres(lines, "сет") == []
    assert len(attachments._label_centres(lines, "нет")) == 2
    assert attachments._label_centres([row(("Ещё…", 0))], "еще") == [(20, 15)]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows OCR")
def test_real_ocr_to_simulated_pointer_offline(case):
    ImageDraw.Draw(case.driver.image).text((40, 80), "Astra 123", fill="black",
                                           font=ImageFont.truetype("arial.ttf", 50))
    assert asyncio.run(case.send("Нажми кнопку 123")) == "Готово."
    action = case.driver.events[-1][1]
    assert action["action"] == "click" and -870 < action["x"] < -700 and 105 < action["y"] < 185
    assert not case.calls


@pytest.mark.skipif(sys.platform != "win32", reason="Windows OCR and voice runtime")
def test_first_ocr_before_microphone_keeps_vad_available():
    # DLL initialisation order must be exercised in a fresh process. No audio I/O.
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", """
import asyncio
from PIL import Image
from app.attachments import _ocr
asyncio.run(_ocr(Image.new('RGB', (240, 160), 'white')))
import onnxruntime
vad = onnxruntime.InferenceSession('resources/silero/silero_vad.onnx', providers=['CPUExecutionProvider'])
assert vad.get_inputs()
"""], cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")


@pytest.mark.parametrize("line", ["В окне дома горит свет", "Что видишь на картине?", "Найди рецепт",
                                  "Расскажи, что видно в окне", "Не нажимай на надпись Начать"])
def test_ordinary_chat_remains_chat(line):
    assert pc_request(line) is None
