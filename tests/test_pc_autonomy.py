"""One grant covers the chosen HWNDs only. All input, frames and provider replies are synthetic."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image, ImageDraw
import pytest

from .test_pc_control import case, enable_cloud
from .test_google_pc_safety import FakeWin32Env, _FakeWindowState, _extract_input_events
from .test_google_deepseek_pc import (_configure_provider, _enforce_loopback_only, _run_ws_pc_turn,
                                      runtime_harness)
from astra_assistant.app import attachments, cloud_ai, pc_control, pc_vision
from astra_assistant.app.pc_commands import ControlError, label_target, parse_model, pc_request
from astra_assistant.app.runtime import Runtime


def _desktop(monkeypatch):
    env = FakeWin32Env()
    env.install_patches(monkeypatch)
    for i, (app, title) in enumerate([("browser", "Заметка"), ("private", "Личное"), ("notepad", "Черновик")], 1):
        env.add_window(_FakeWindowState(1000+i, title, app + ".exe", tid=700+i, pid=900+i,
                                        focus_hwnd=300+i), foreground=i == 1)
        env.frame_images[1000+i] = Image.new("RGB", (800, 570), ("white", "green", "pink")[i-1])
    return env


@pytest.fixture
def desk(case, monkeypatch):
    enable_cloud(case, monkeypatch)
    env = _desktop(monkeypatch)
    case.pc.driver_factory = env.make_desktop
    case.decide = lambda msg: grant(case, msg, [0, 2])
    return env


def grant(case, msg, indices):
    assert case.api.start_pc_task(msg["token"], indices)
    assert not case.api.start_pc_task(msg["token"], indices)
    assert not case.api.resolve_pc_review(msg["token"], 0)
    return "wait"


def replies(case, *actions):
    case.replies = [[json.dumps(a, ensure_ascii=False)] for a in actions]


def reviews(case):
    return [m for m in case.turns if m["type"] == "pc.review"]


def send(case, text="ПК, задача: перенеси заголовок из браузера в Блокнот"):
    return asyncio.run(case.send(text))


SWITCH = dict(action="switch", window=2, note="План")
CLICK = dict(action="click", x=50, y=80)
DONE = dict(action="done", text="План перенесён.")


@pytest.mark.parametrize("provider,model", [
    ("deepseek", "deepseek-flash"), ("deepseek", "deepseek-chat"), ("openai", "test-model"),
    ("gemini", "gemini-2.5-flash"), ("anthropic", "test-model"), ("qwen", "test-model"),
])
def test_automatic_task_via_websocket_and_local_sse(runtime_harness, monkeypatch, provider, model):
    h = runtime_harness
    _configure_provider(h, provider, model)
    actions = iter([SWITCH, dict(action="type", text="План"), DONE])
    h.sse.mode_fn = lambda *_: dict(kind="ok", provider=provider, text=json.dumps(next(actions)))
    async def ocr(image, positions):
        return [["План", 15, 15]]
    def approve(ev, ws):
        if ev["type"] == "pc.review":
            assert not ev["preview"] and not h.sse.requests
            assert h.api.start_pc_task(ev["token"], [0, 2])
    with monkeypatch.context() as fixture:
        env = _desktop(fixture)
        h.rt.services.pc.driver_factory = env.make_desktop
        fixture.setattr(attachments, "_ocr", ocr)
        events, done = _run_ws_pc_turn(h, "ПК, задача: перенеси слово в Блокнот",
                                       turn_id="pc-auto", on_event=approve)
    assert done["type"] == "chat.done" and "План перенесён" in done["text"]
    assert sum(m["type"] == "pc.review" for m in events) == 1
    assert len(h.sse.requests) == 3 and len(_extract_input_events(env.call_log)) == 8
    assert not env.hooks and not h.rt.services.recent
    for req in h.sse.requests:
        body = req.body
        raw = json.dumps(body, ensure_ascii=False)
        assert "Личное" not in raw and "private.exe" not in raw
        assert "Черновик" in raw and "current_window" in raw
        assert ("image/jpeg" in raw) != (model == "deepseek-chat")
        if provider == "gemini":
            assert body["generationConfig"]["responseMimeType"] == "application/json"
        elif provider == "anthropic":
            assert body["output_config"]["format"]["type"] == "json_schema"
        else:
            assert body["response_format"]["type"] == "json_object"


def test_multi_window_single_consent_and_fresh_inspection(case, desk):
    replies(case, SWITCH, CLICK, dict(action="type", text="План"), dict(action="switch", window=1),
            dict(action="scroll", x=100, y=200, amount=-1), dict(action="switch", window=2), DONE)
    assert "6. План перенесён." in send(case)
    assert len(reviews(case)) == 1 and len(case.calls) == 7
    assert desk.foreground_hwnd == 1003
    assert [e for e in desk.call_log if e.startswith("gui.SetForegroundWindow")] == [
        "gui.SetForegroundWindow(1003)", "gui.SetForegroundWindow(1001)", "gui.SetForegroundWindow(1003)"]
    assert desk.call_log.count("hook.install(13)") == desk.call_log.count("hook.install(14)") == 1
    assert not desk.hooks and not case.pc.active and not case.pc._pending
    assert "grab(hwnd=1002)" not in desk.call_log and "Личное" not in str(case.calls)
    assert any("'П'" in event for event in _extract_input_events(desk.call_log))
    for i, (messages, slot) in enumerate(zip(case.calls, [1, 2, 2, 2, 1, 1, 2], strict=True)):
        data = json.loads(messages[1]["content"])
        assert data["windows"] == [{"window": 1, "app": "browser.exe", "title": "Заметка"},
                                    {"window": 2, "app": "notepad.exe", "title": "Черновик"}]
        assert data["current_window"] == slot and len(data["executed"]) == i
        assert data["remaining_actions"] == pc_vision.AUTO_STEPS - i
        assert messages[1]["images"] == (pc_vision.encode_frame(desk.frame_images[1001 if slot == 1 else 1003]),)
        if i:
            assert data["executed"][0] == dict(SWITCH, from_window=1)


def test_named_first_window_and_grant_cannot_be_forged(case, desk):
    def choose(msg):
        token = msg["token"]
        assert msg["windows"] == ["notepad.exe — Черновик"]
        assert msg["automation"]["additional"] == ["browser.exe — Заметка", "private.exe — Личное"]
        for invalid in [None, "0", 0, [], [0, 0], [1], [True], [-1], [0, 3], [0, 1.0], [0, {}],
                        [0, "1"], [0, 1003], [0, False], [0, [1]], list(range(9))]:
            assert not case.api.start_pc_task(token, invalid)
        assert not case.api.start_pc_task("wrong", [0])
        assert not case.api.resolve_pc_review(token, 1)
        return grant(case, msg, [0, 1])
    case.decide = choose
    replies(case, SWITCH, DONE)
    assert "План перенесён" in send(case, "ПК, задача: в окне Блокнот перенеси заголовок в браузер")
    assert desk.foreground_hwnd == 1001 and "Личное" not in str(case.calls)


@pytest.mark.parametrize("text", ["Что видишь в окне?", "Нажми Enter", "ПК, снимок окна"])
def test_cannot_turn_local_action_or_read_only_review_into_task(case, desk, text):
    def deny(msg):
        assert "automation" not in msg
        assert not case.api.start_pc_task(msg["token"], [0, 1])
        return None
    case.decide = deny
    assert send(case, text) == pc_control.STOPPED
    assert not case.calls and not _extract_input_events(desk.call_log)


@pytest.mark.parametrize("bad", [
    dict(action="switch", window=3), dict(action="switch", window=1003), dict(action="switch", window=True),
    dict(action="switch", window="2"), dict(action="switch", window=2, hwnd=1002),
    dict(action="switch", window=2, note="bad\nline"), dict(action="wait", seconds=1000),
    dict(action="key", keys=["ctrl", "v"]), dict(action="key", keys=["alt", "tab"]),
    dict(action="key", keys=["delete"]), dict(action="launch", text="cmd"),
])
def test_bad_auto_actions_never_switch_or_send_input(case, desk, bad):
    replies(case, bad)
    assert "План перенесён" not in send(case)
    assert len(case.calls) == 1 and desk.foreground_hwnd == 1001
    assert not _extract_input_events(desk.call_log) and not desk.hooks


@pytest.mark.parametrize("action", [SWITCH, dict(action="wait"), dict(action="blocked", text="Нет окна")])
def test_new_actions_cannot_be_used_in_guided_mode(action):
    with pytest.raises(ControlError):
        parse_model(json.dumps(action))


@pytest.mark.parametrize("hazard", ["redirect", "other", "renamed", "pid", "closed", "popup", "refuse",
                                    "cloaked", "blank", "no-focus"])
def test_never_fallback_to_unapproved_or_stale_window(case, desk, hazard):
    target = desk.windows[1003]
    async def cloud(**kwargs):
        case.calls.append(kwargs)
        if hazard == "redirect":
            desk.foreground_hwnd = 1002
        elif hazard == "other":
            desk.foreground_hwnd = 1003  # even a granted window must be switched to explicitly
        elif hazard == "renamed":
            target.title = "Другой документ"
        elif hazard == "pid":
            target.born += 1
        elif hazard == "closed":
            target.alive = False
        elif hazard == "popup":
            target.popup = 1002
        elif hazard == "refuse":
            desk.refuse_foreground = True
        elif hazard == "cloaked":
            case.desktop._dwm = lambda hwnd, *_: 1 if hwnd == 1003 else 0
        elif hazard == "blank":
            desk.frame_images[1003] = Image.new("RGB", (800, 570), "black")
        elif hazard == "no-focus":
            target.focus_hwnd = 0
        yield json.dumps(SWITCH if len(case.calls) == 1 else CLICK)
    case.desktop = desk.make_desktop()
    case.pc.driver_factory = lambda: case.desktop
    case.svc.cloud.stream = cloud
    assert "Выполнено" not in send(case)
    assert len(case.calls) == 1 and not _extract_input_events(desk.call_log)
    assert "grab(hwnd=1002)" not in desk.call_log and not desk.hooks


@pytest.mark.parametrize("cause", ["key", "mouse", "button", "model", "offline"])
def test_stop_during_stalled_cloud_call(case, desk, monkeypatch, cause):
    closed = threading.Event()
    async def cloud(**kwargs):
        try:
            if cause == "button":
                assert case.api.stop_pc_control()
            elif cause in {"key", "mouse"}:
                desk.inject_hook_event(cause, injected=False, tag=0)
            elif cause == "model":
                case.svc.profile["model"] = "changed"
            elif cause == "offline":
                monkeypatch.setenv("ASTRA_OFFLINE", "1")
            if cause not in {"model", "offline"}:
                await asyncio.Event().wait()
            yield json.dumps(CLICK)
        finally:
            closed.set()
    case.svc.cloud.stream = cloud
    assert send(case) == pc_control.STOPPED
    assert closed.is_set() and not desk.hooks and not _extract_input_events(desk.call_log)


def test_stop_in_middle_of_typing_prevents_next_char_and_switch(case, desk):
    desk.on_send_input = lambda *_: desk.inject_hook_event("key", injected=False, tag=0)
    replies(case, dict(action="type", text="Текст"), SWITCH, DONE)
    assert send(case) == pc_control.STOPPED
    events = _extract_input_events(desk.call_log)
    assert len(events) == 2 and "KEY_UP" in events[1]
    assert desk.foreground_hwnd == 1001 and len(case.calls) == 1


def test_unicode_surrogates_are_sent_in_one_call_and_partial_key_is_released(desk):
    wi = desk.make_win_input()
    cancel = threading.Event()
    sent = []
    def send_packets(events):
        sent.append([(e.event.key.scan, e.event.key.flags) for e in events])
        return 3 if len(events) == 4 else len(events)
    wi._send = send_packets
    with pytest.raises(ControlError, match="отклонила ввод"):
        wi.perform({"action": "type", "text": "🐾!"}, lambda: None, cancel)
    assert sent == [[(0xd83d, 4), (0xd83d, 6), (0xdc3e, 4), (0xdc3e, 6)], [(0xdc3e, 6)]]


def test_escape_timer_when_a_hook_is_silently_removed(case, desk):
    # Deliver two Win32 timer ticks without calling any keyboard hook.
    ticks = 0
    pump = desk.user.GetMessageW
    def get_message(ptr, *args):
        nonlocal ticks
        result = pump(ptr, *args)
        if result:
            ticks += 1
            ptr._obj.message, ptr._obj.wParam = 0x0113, 7
        return result
    desk.user.GetMessageW = get_message
    desk.user.SetTimer = lambda *_: 7
    desk.user.KillTimer = Mock()
    async def stall(**kwargs):
        desk.held_vks.add(27)
        desk._msg_queue.put(1)
        desk._msg_queue.put(1)
        await asyncio.Event().wait()
        yield "late"
    case.svc.cloud.stream = stall
    assert send(case) == pc_control.STOPPED
    assert ticks == 2 and not desk.hooks and not _extract_input_events(desk.call_log)
    desk.user.KillTimer.assert_called_once_with(None, 7)


def test_time_limit_signals_native_worker_before_hook_cleanup(case, desk, monkeypatch):
    monkeypatch.setattr(pc_control, "_TASK_SECONDS", .2)
    desktop = desk.make_desktop()
    case.pc.driver_factory = lambda: desktop
    signalled = threading.Event()
    def slow_input(action, hwnd, area, cancel):
        if cancel.wait(1):
            signalled.set()
    desktop.perform = slow_input
    replies(case, CLICK, DONE)
    assert "истекло" in send(case)
    assert signalled.wait(1) and not desk.hooks and len(case.calls) == 1


def test_held_keys_at_grant_and_stop_during_switch(case, desk):
    desk.held_vks.add(17)
    assert "Отпустите" in send(case)
    assert not case.calls and not desk.hooks
    desk.held_vks.clear()
    replies(case, SWITCH, CLICK)
    desk.gui.SetForegroundWindow = lambda hwnd: desk.inject_hook_event("mouse", injected=False, tag=0)
    assert send(case) == pc_control.STOPPED
    assert len(case.calls) == 1 and not _extract_input_events(desk.call_log)
    assert "grab(hwnd=1003)" not in desk.call_log


def test_window_left_minimized_or_activation_ignored(case, desk):
    desk.ignore_set_foreground = True
    replies(case, SWITCH, CLICK)
    assert "Управление у вас" in send(case)
    assert len(case.calls) == 1 and not _extract_input_events(desk.call_log)
    assert "grab(hwnd=1003)" not in desk.call_log


def test_task_wait_is_interruptible(case, desk):
    replies(case, dict(action="wait"), SWITCH)
    async def run():
        task = asyncio.create_task(case.send("ПК, задача: дождись загрузки"))
        while not case.calls:
            await asyncio.sleep(.001)
        assert case.api.stop_pc_control()
        return await task
    assert asyncio.run(run()) == pc_control.STOPPED
    assert len(case.calls) == 1 and not desk.hooks


def test_focus_settles_after_switch_and_cursor_move_is_not_repeated(case, desk):
    get_info = desk.user.GetGUIThreadInfo
    info_calls = 0
    def delayed_focus(tid, info):
        nonlocal info_calls
        ok = get_info(tid, info)
        if tid == 703:
            info_calls += 1
            if info_calls <= 2:
                info._obj.focus = 0
        return ok
    desk.user.GetGUIThreadInfo = delayed_focus
    get_pos = desk.api.GetCursorPos
    calls = 0
    def delayed_cursor():
        nonlocal calls
        calls += 1
        return (0, 0) if calls == 1 else get_pos()
    desk.api.GetCursorPos = delayed_cursor
    replies(case, SWITCH, CLICK, DONE)
    assert "План перенесён" in send(case)
    assert info_calls > 2 and calls >= 2
    assert len(_extract_input_events(desk.call_log)) == 3


@pytest.mark.parametrize("query", ["ПК, задача: запусти cmd.exe", "ПК, задача: открой powershell.exe"])
def test_explicit_goal_cannot_bypass_launch_registry(case, desk, query):
    assert "Запуск доступен" in send(case, query)
    assert not reviews(case) and not case.calls


@pytest.mark.parametrize("query", ["ПК, задача: опиши окно с надписью Введи текст",
                                  "ПК, задача: прочитай «нажми Tab и напечатай слово»"])
def test_describing_an_instruction_stays_read_only(case, desk, query):
    case.decide = lambda msg: 0
    replies(case, CLICK)
    assert "только просмотр" in send(case, query)
    assert "automation" not in reviews(case)[0] and not _extract_input_events(desk.call_log)


def test_explicit_read_and_transfer_in_browser(case, desk):
    replies(case, SWITCH, DONE)
    def choose(msg):
        assert msg["windows"] == ["browser.exe — Заметка"]
        return grant(case, msg, [0, 2])
    case.decide = choose
    assert "План перенесён" in send(case, "ПК, задача: в окне браузера прочитай дату и перенеси её в Блокнот")
    assert desk.foreground_hwnd == 1003


def test_high_dpi_caret_before_resize(case):
    cancel = threading.Event()
    driver = case.driver
    driver.image = Image.new("RGB", (2048, 1440), "white")
    with driver.watch(cancel):
        frame = pc_vision.observe(driver, 20, cancel)
        ImageDraw.Draw(driver.image).rectangle((80, 106, 81, 141), fill="black")
        pc_vision.recheck(driver, 20, cancel, frame, CLICK)


def test_guided_repeat_scroll_allowed_but_no_grant_at_step(case, desk):
    def decide(msg):
        if msg["preview"]:
            assert "automation" not in msg
            assert not case.api.start_pc_task(msg["token"], [0])
        return 0
    case.decide = decide
    scroll = dict(action="scroll", x=130, y=110, amount=-3)
    replies(case, scroll, scroll, DONE)
    assert "План перенесён" in send(case)
    assert len(reviews(case)) == 3
    assert sum("MOUSE_WHEEL" in event for event in _extract_input_events(desk.call_log)) == 2


def test_repaint_discards_stale_proposal_and_replans(case, desk):
    async def cloud(**kwargs):
        case.calls.append(kwargs["messages"])
        if len(case.calls) == 1:
            desk.frame_images[1001].paste("black", (20, 20, 80, 90))
            yield json.dumps(CLICK)
        else:
            yield json.dumps(dict(action="blocked", text="Кнопка исчезла."))
    case.svc.cloud.stream = cloud
    assert "Кнопка исчезла" in send(case)
    assert len(case.calls) == 2 and not _extract_input_events(desk.call_log)
    assert json.loads(case.calls[1][-1]["content"])["executed"] == []


def test_repeat_navigation_then_stop_loop_without_more_approvals(case, desk):
    action = dict(action="key", keys=["shift", "right"])
    replies(case, action, action, action, DONE)
    assert "без видимого прогресса" in send(case)
    assert len(case.calls) == 3 and len(reviews(case)) == 1
    assert len(_extract_input_events(desk.call_log)) == 8


def test_final_observation_at_step_limit(case, desk, monkeypatch):
    monkeypatch.setattr(pc_vision, "AUTO_STEPS", 1)
    replies(case, SWITCH, CLICK)
    assert "не завершена" in send(case)
    assert len(case.calls) == 2 and not _extract_input_events(desk.call_log)


def test_wake_only_noise_does_not_interrupt_task():
    rt = Runtime.__new__(Runtime)
    rt.exit = threading.Event()
    rt._closing = threading.Event()
    rt.services = SimpleNamespace(profile={"wake_only": True})
    rt.stop_pc = Mock()
    rt._prime_mic = Mock()
    rt.handle({"type": "speech.start"}, b"")
    rt.stop_pc.assert_not_called()
    rt.services.profile["wake_only"] = False
    rt.handle({"type": "speech.start"}, b"")
    rt.stop_pc.assert_called_once()


@pytest.mark.parametrize("punctuation", ["Привет!", "«Привет»", "(Привет)", "Привет?", "“Привет”"])
def test_word_punctuation(punctuation):
    w = SimpleNamespace(text=punctuation, bounding_rect=SimpleNamespace(x=30, y=35, width=90, height=20))
    assert attachments._label_centres([SimpleNamespace(words=[w])], "Привет") == [(75, 45)]
    assert label_target("найди слово «Привет» и выдели его", offline=True) == ("double_click", "Привет")


@pytest.mark.parametrize("offset,allowed", [(10, True), (0, False)])
def test_caret_near_but_not_under_click(case, offset, allowed):
    cancel = threading.Event()
    driver = case.driver
    with driver.watch(cancel):
        frame = pc_vision.observe(driver, 20, cancel)
        ImageDraw.Draw(driver.image).line((50+offset, 73, 50+offset, 88), fill="black")
        if allowed:
            pc_vision.recheck(driver, 20, cancel, frame, CLICK)
        else:
            with pytest.raises(ControlError):
                pc_vision.recheck(driver, 20, cancel, frame, CLICK)


@pytest.mark.parametrize("provider", ["openai", "qwen", "xai", "openrouter", "gemini", "anthropic"])
def test_provider_specific_json_only_for_pc_tasks(provider):
    messages = [{"role": "user", "content": "JSON"}]
    _, task = cloud_ai._request(provider, "test", messages, pc_mode=True)
    _, chat = cloud_ai._request(provider, "test", messages)
    if provider == "anthropic":
        assert task["output_config"]["format"]["type"] == "json_schema"
    elif provider == "gemini":
        assert task["generationConfig"]["responseMimeType"] == "application/json"
    else:
        assert task["response_format"] == {"type": "json_object"}
    assert not {"generationConfig", "response_format", "output_config"}.intersection(chat)


@pytest.mark.parametrize("plain", ["на компьютере пропал звук", "введи меня в курс дела",
                                    "В окне дома найди кота", "В окне Блокнот: не найди слово Привет"])
def test_no_pc_commands_from_ordinary_speech(plain):
    assert pc_request(plain) is None
