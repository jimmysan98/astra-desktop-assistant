"""Exercise the actual desktop command route without input on the user's desktop."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from .test_pc_control import case, enable_cloud
from astra_assistant.app import attachments, pc_live, pc_control, overlay
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.command_bar import CommandBar
from astra_assistant.app.pc_commands import ControlError


@pytest.fixture
def live(case):
    bar = CommandBar(SimpleNamespace(overlay=SimpleNamespace(last_external=None)), SimpleNamespace())
    bar._bind(SimpleNamespace(services=case.svc, pipeline=case.pipe))
    case.driver.begin_task = lambda ids, cancel: case.driver.focus(ids[0], cancel)
    case.driver.switch = lambda src, dest, cancel: case.driver.focus(dest, cancel)
    case.driver.point = Mock()
    case.decide = Mock(return_value=None)
    case.bar = bar
    return case


@pytest.mark.parametrize("query,spoken,expected", [
    ("Нажми Enter", False, {"action": "key", "keys": ["enter"]}),
    ("Астра нажми контрол эф", True, {"action": "key", "keys": ["ctrl", "f"]}),
    ("Задача", False, None),
    ("ПК, задача: напечатай «Без диалога»", False, {"action": "type", "text": "Без диалога"}),
    ("Напечатай в Блокноте «Браузер и Word»", False, {"action": "type", "text": "Браузер и Word"}),
    ("Астра в блокноте напиши тест", True, {"action": "type", "text": "тест"}),
    ("Астра напиши здесь План", True, {"action": "type", "text": "План"}),
    ("Напиши в это поле «Версия 1.0».", False, {"action": "type", "text": "Версия 1.0"}),
    ("ПК, напиши «Готово.».", False, {"action": "type", "text": "Готово."}),
    ("В окне Блокнот напиши «План и нажми Enter».", False, {"action": "type", "text": "План и нажми Enter"}),
    ("Напиши рассказ", False, None),
    ("ПК, кликни по центру окна", False, {"action": "click", "x": -600, "y": 325}),
    ("Прокрути вниз", False, {"action": "scroll", "x": -600, "y": 325, "amount": -3}),
])
def test_direct_default_uses_foreground_not_first_enumerated(live, query, spoken, expected):
    if expected is None:
        assert live.svc.pc_query(query) is None
        return
    answer = asyncio.run(live.send(query, spoken=spoken))
    assert answer == "Готово."
    assert live.driver.events == [("focus", 20), (20, expected)]
    assert not live.calls and not live.driver.captures
    live.decide.assert_not_called()


def test_quick_help_follows_current_mode(live):
    answer = asyncio.run(live.send("Ты умеешь управлять компьютером?"))
    assert "активном приложении" in answer and "Esc" in answer
    assert "выберите" not in asyncio.run(live.send("Ты видишь моё окно?")).lower()
    live.svc.pc_mode = "review"
    assert "выбранных окнах" in asyncio.run(live.send("Ты умеешь управлять компьютером?"))
    assert not live.driver.events


def test_only_last_external_target_is_used_behind_astra(live):
    live.driver.active = 111
    live.pc.live.foreground = lambda: (20, 42, 72)
    live.driver.prepare_live = lambda last, cancel: last[0]
    assert asyncio.run(live.send("Напечатай Привет")) == "Готово."
    assert live.driver.events[-1][0] == 20


def test_no_fallback_to_other_window_or_title_impersonation(live):
    live.driver.active = 111
    assert "активного" in asyncio.run(live.send("Введи пароль"))
    live.driver.rows[0].update(title="Блокнот", app="chrome.exe")
    live.driver.rows.append(dict(id=23, app="notepad.exe", title="Другой"))
    assert "несколько" in asyncio.run(live.send("Напиши в Блокноте Привет"))
    assert not live.driver.events and not live.calls
    live.driver.active = 20
    assert asyncio.run(live.send("В Блокноте напиши план")) == "Готово."
    assert live.driver.events[-1] == (20, {"action": "type", "text": "план"})


@pytest.mark.parametrize("text", ["Нажми Enter", "В блокноте напиши тест", "Открой Блокнот и напиши план",
                                   "посмотри", "покажи где кнопка поиск", "Перенеси текст из браузера в Word"])
def test_voice_still_needs_selected_name(live, text):
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(live.send(text, spoken=True))
    assert not live.driver.events and not live.calls


@pytest.mark.parametrize("query", ["Открой Блокнот и напиши «План»", "Напиши в Блокноте План",
                                    "ПК, задача: Открой Блокнот, затем напечатай там План"])
def test_open_and_type_binds_new_window(live, query):
    live.driver.rows.pop()
    live.driver.active = 90

    def launch(row):
        assert row["action"] == "desktop" and row["target"] == "блокнот"
        live.driver.rows.append(dict(id=42, app="notepad.exe", title="Без имени"))
        live.driver.active = 42
        return "Готово."

    live.svc.execute = Mock(side_effect=launch)
    assert asyncio.run(live.send(query)) == "Готово."
    assert live.driver.events[-1] == (42, dict(action="type", text="План"))
    live.svc.execute.assert_called_once()
    live.decide.assert_not_called()


def test_disabled_app_and_launch_interruption_never_type(live):
    live.svc.commands["открой блокнот"] = {"enabled": False}
    assert "отключена" in asyncio.run(live.send("Открой Блокнот и напиши секрет"))
    live.svc.commands.clear()
    live.svc.execute = lambda _: live.pc.stop() and "Готово."
    assert asyncio.run(live.send("Открой Блокнот и напиши секрет")) == pc_control.STOPPED
    assert not live.driver.events


def test_series_runs_without_picker_but_checks_all_points(live):
    assert "пределами" in asyncio.run(live.send("Серия: напечатай «Привет»; ЛКМ 900 15"))
    assert live.driver.events == [("focus", 20)]
    result = asyncio.run(live.send("Серия: напечатай «План»; нажми Enter; напечатай «Готово»"))
    assert "3" in result
    live.decide.assert_not_called()
    assert [event[1]["action"] for event in live.driver.events[-3:]] == ["type", "key", "type"]


@pytest.mark.parametrize("query,expected", [
    ("В Блокноте напиши „План“, затем нажми Enter", ["План", ["enter"]]),
    ("Астра напечатай Привет и нажми ввод", ["Привет", ["enter"]]),
    ("Напечатай «План и нажми Enter»", ["План и нажми Enter"]),
    ("Напечатай «один, затем нажми Enter», а потом нажми Enter и напиши «два».",
     ["один, затем нажми Enter", ["enter"], "два"]),
    ("Нажми Ctrl+F и введи «Поиск»", [["ctrl", "f"], "Поиск"]),
    ("Прокрути вниз и затем нажми Home", [-3, ["home"]]),
])
def test_local_sequences_keep_quoted_actions_literal(live, query, expected):
    result = asyncio.run(live.send(query, spoken=query.startswith("Астра")))
    actual = [event.get("text", event.get("keys", event.get("amount")))
              for target, event in live.driver.events if target == 20]
    assert actual == expected, result
    assert not live.calls and not live.driver.captures
    live.decide.assert_not_called()


def test_active_window_is_the_only_enumerated_surface(live):
    live.driver.windows = Mock(wraps=live.driver.windows)
    assert asyncio.run(live.send("Нажми Ctrl+F")) == "Готово."
    live.driver.windows.assert_called_once_with(only=20)


def test_no_partial_input_for_invalid_chain_or_ambiguous_launch(live):
    live.svc.execute = Mock()
    assert "кавычки" in asyncio.run(live.send("Введи «План и нажми Enter"))
    assert "знака" in asyncio.run(live.send("Открой Блокнот и напиши план?"))
    assert "недоступно" in asyncio.run(live.send("Введи План и нажми Ctrl+Alt+Delete"))
    live.svc.execute.assert_not_called()
    assert not live.driver.events


def test_show_then_click_uses_new_frame_and_no_coordinates_in_memory(live, monkeypatch):
    points = [(10, 20), (30, 40)]

    async def ocr(image, *, label):
        assert label == "Поиск"
        return [points.pop(0)]

    monkeypatch.setattr(attachments, "_ocr", ocr)
    assert "Показала" in asyncio.run(live.send("Покажи, где кнопка Поиск"))
    assert live.driver.point.call_args.args[:2] == (20, (-990, 45))
    assert live.driver.events == [("focus", 20)]
    assert asyncio.run(live.send("Нажми на неё")) == "Готово."
    assert live.driver.events[-1] == (20, dict(action="click", x=-970, y=65))
    assert "Уточните" in asyncio.run(live.send("Нажми на неё"))
    assert live.driver.captures == 4 and not live.calls
    live.decide.assert_not_called()


def test_hint_rejects_window_change_and_expired_reference(live):
    live.pc.live.remember_hint(live.svc.thread_id, live.driver.rows[0], "Поиск")
    assert "изменилось" in asyncio.run(live.send("нажми на неё"))
    live.pc.live.remember_hint("other", live.driver.rows[1], "Поиск")
    assert "Уточните" in asyncio.run(live.send("нажми на неё"))
    assert not live.driver.events


def test_current_selection_is_local_and_read_only(live):
    live.driver.selected_text = lambda *args: "Нажми Enter"
    assert "Выделено в окне — Нажми Enter" in asyncio.run(live.send("Астра посмотри", spoken=True))
    assert not live.calls and live.driver.events == [("focus", 20)]
    live.decide.assert_not_called()


def test_one_permission_binds_only_named_apps_and_persists_per_model(live, monkeypatch):
    enable_cloud(live, monkeypatch)
    live.driver.rows[0]["app"] = "msedge.exe"
    live.driver.rows.append(dict(id=33, app="private.exe", title="Личное"))

    def approve(msg):
        if msg.get("automation"):
            assert live.svc.pc_cloud and not live.driver.events and not live.calls
            assert len(msg["automation"]["additional"]) == 1
            assert "notepad" in msg["automation"]["additional"][0].lower()
            assert "Личное" not in str(msg)
            assert live.api.start_pc_task(msg["token"], [0, 1])
            return "wait"
        assert msg["fixedTarget"] and msg["rememberModel"] and len(msg["windows"]) == 1
        assert not live.api.start_pc_task(msg["token"], [0, 1])
        assert "Личное" not in str(msg) and "msedge.exe" in msg["description"]
        assert not live.api.allow_pc_model("invalid")
        assert live.api.allow_pc_model(msg["token"])
        assert not live.api.allow_pc_model(msg["token"])
        return "wait"

    live.decide.side_effect = approve
    live.replies = [[json.dumps(action)] for action in (
        dict(action="switch", window=2, note="План"),
        dict(action="type", text="План"),
        dict(action="done", text="Проверила"),
        dict(action="done", text="Читаю"),
    )]
    assert "Проверила" in asyncio.run(live.send("Перенеси заголовок из браузера в Блокнот"))
    assert live.driver.events[-1] == (20, dict(action="type", text="План"))
    for messages in live.calls:
        args = json.loads(messages[1]["content"])
        assert "Личное" not in str(args)
        assert [w["app"] for w in args["windows"]] == ["msedge.exe", "notepad.exe"]
    assert asyncio.run(live.send("Что видишь в окне?")) == "Читаю"
    assert live.decide.call_count == 2
    restored = AssistantServices(live.svc.root)
    assert restored.pc_cloud and restored.pc_mode == "direct"
    restored.save(profile=dict(restored.profile, model="other"))
    assert not restored.pc_cloud and not AssistantServices(live.svc.root).pc_cloud
    assert live.api.forget_pc_model()
    assert not live.svc.pc_cloud


@pytest.mark.parametrize("choice", ["deny", "once", "remember", "interrupt"])
def test_compact_permission_without_dashboard_or_capture_until_decision(live, monkeypatch, choice):
    enable_cloud(live, monkeypatch)
    bar = live.bar
    bar._bridge = live.api
    live.api._runtime.core = SimpleNamespace(capture_running=lambda: False)
    bar._can_prompt = lambda: bool(bar._id)
    bar._manager.is_window_visible = lambda _: False
    bar._manager.overlay._schedule = Mock()
    live.pc.show_review = Mock()
    live.replies = [['{"action":"done","text":"Читаю"}']]

    async def exercise():
        task = asyncio.create_task(live.send("Что видишь в окне?"))
        async with asyncio.timeout(1):
            while not bar._permission and not task.done():
                await asyncio.sleep(.003)
        assert not live.calls and not live.driver.captures
        state = bar.state()
        assert bar._expanded and state["permission"]
        assert bar._review_token not in str(state)
        assert "test-model" in state["permission"]["notice"] and "notepad" in state["permission"]["details"]
        revision = state["permission"]["revision"]
        assert not bar.resolve_permission(revision - 1, "once")
        assert not bar.resolve_permission(revision, "anything")
        if choice == "interrupt":
            assert live.pc.stop()
        else:
            assert bar.resolve_permission(revision, choice)
        assert not bar.resolve_permission(revision, "remember")
        result = await task
        assert not bar._expanded and not bar.state()["permission"] and bar._review_token is None
        assert not bar.resolve_permission(revision, "once")
        return result

    result = asyncio.run(exercise())
    assert live.svc.pc_cloud is (choice == "remember")
    assert result == (pc_control.STOPPED if choice in ("deny", "interrupt") else "Читаю")
    if choice in ("deny", "interrupt"):
        assert not live.driver.captures and not live.calls
    live.pc.show_review.assert_not_called()
    live.decide.assert_not_called()


def test_one_time_cloud_decline_and_read_only(live, monkeypatch):
    enable_cloud(live, monkeypatch)
    assert asyncio.run(live.send("Что видишь в окне?")) == pc_control.STOPPED
    assert not live.calls and not live.driver.captures
    live.decide.return_value = 0
    live.replies = [['{"action":"click","x":2,"y":5}']]
    assert "отклонено" in asyncio.run(live.send("ПК, как изменить размер шрифта?"))
    assert live.driver.events == [("focus", 20)] and not live.svc.pc_cloud


def test_sensitive_action_has_fixed_review_no_persistent_grant(live):
    live.driver.active = 90
    assert asyncio.run(live.send("Нажми Enter")) == pc_control.STOPPED
    review = live.decide.call_args.args[0]
    assert review["fixedTarget"] and len(review["windows"]) == 1
    assert not live.api.allow_pc_model(review["token"]) and not live.driver.events


def test_manual_mode_and_background_choice_are_sticky(live):
    assert live.api.set_pc_mode("review")
    assert asyncio.run(live.send("Напечатай тест")) == pc_control.STOPPED
    assert len(live.decide.call_args.args[0]["windows"]) == 2
    assert live.api.set_pc_mode("background")
    live.driver.use_independent_input = Mock()
    live.driver.active = 90
    assert asyncio.run(live.send("Напиши в блокноте тест")) == "Готово."
    live.driver.use_independent_input.assert_called_once_with((20,))
    assert "системный ввод" in asyncio.run(live.send("Нажми Ctrl+F"))
    assert not live.api.set_pc_mode("other")
    assert AssistantServices(live.svc.root).pc_mode == "background"


def test_desktop_bar_preserves_label_and_does_not_forward_raw_observation(live):
    api = Mock()
    api._runtime.services = live.svc
    api._runtime.core.capture_running.return_value = False
    api.dashboard_win.evaluate_js.return_value = True
    bar = CommandBar(None, api)
    line = 'Перекрась диаграмму «");test()»'
    assert bar.submit(line)["queued"]
    script = api.dashboard_win.evaluate_js.call_args.args[0]
    tid, original = json.loads(script.removeprefix("window.astraPCStart?.(...").removesuffix(")"))
    assert original == line
    api._runtime.submit.assert_called_once_with("ПК, " + line, turn_id=tid)
    bar._event("pc.review", dict(id=tid, token="secret", windows=["личное"], description="secret"))
    assert "secret" not in str(bar.state()) and "личное" not in str(bar.state())
    bar._event("chat.done", dict(id=tid, text="ok"))
    assert not bar.state()["active"] and bar.state()["message"] == "ok"
    bar.stop()
    api._runtime.cancel_dialogue.assert_not_called()


def test_stop_while_chat_is_registering_does_not_queue_input(live):
    api = Mock()
    api._runtime.services = live.svc
    bar = CommandBar(None, api)
    api.dashboard_win.evaluate_js.side_effect = lambda script: bar.stop()
    assert bar.submit("Введи текст")["queued"]
    api._runtime.cancel_dialogue.assert_called_once()
    api._runtime.submit.assert_not_called()
    assert api._runtime.pipeline.emit.call_args.kwargs["cancelled"]
    assert not bar.state()["active"]


@pytest.mark.parametrize("scale", [1, 1.25, 1.5, 2])
@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("work", [(0, 0, 1920, 1032), (-1280, -150, 0, 530), (0, 40, 780, 600)])
def test_panel_follows_head_without_clipping_on_small_or_secondary_displays(scale, expanded, work):
    left, top, right, bottom = work
    for cx in (.04, .5, .96):
        width = right - left
        height = bottom - top
        host = (left, top, width, height)
        x, y, w, h = overlay.command_bar_rect(host, (0, 0, 1, 1), work, scale, (cx, .6), expanded)
        assert left <= x <= x + w <= right and top <= y <= y + h <= bottom
        assert x <= round(left + cx * width) <= x + w
        if not expanded:
            assert y + h == round(top + .6 * height)


def test_bar_anchor_never_accepts_an_external_desktop_point(live):
    wm = live.api.window_manager = Mock()
    for point in [(True, .5), (.3, float("nan")), (1.1, 0), (22, 53), (-1, 0)]:
        assert not live.api.position_pc_bar(*point)
    wm.overlay.position_bar.assert_not_called()
    assert live.api.position_pc_bar(.5, .22)
    wm.overlay.position_bar.assert_called_once_with(.5, .22)


def test_avatar_and_bar_make_room_together_and_cancel_restores_position():
    from astra_assistant.app.pc_windows import WindowsDesktop
    host = (1432, 185, 488, 847)
    panel = (1366, 305, 548, 94)
    monitor = (0, 0, 1920, 1080)
    points = ((1498, 355), (1610, 690))
    h, p = overlay.clear_pointer_path(host, panel, monitor, points)
    assert h[0] - p[0] == host[0] - panel[0] and h[1] - p[1] == host[1] - panel[1]
    assert p[0] >= 0 and h[0] + h[2] < points[0][0] and p[0] + p[2] < points[0][0]
    assert overlay.clear_pointer_path(host, panel, monitor, ((0, 0), (1919, 1079))) == (host, panel)
    room = Mock()
    cancel = SimpleNamespace(live=pc_live.LiveDesktop(make_room=room), is_set=lambda: False)
    desktop = WindowsDesktop.__new__(WindowsDesktop)
    with pytest.raises(InterruptedError):
        with desktop._uncover(cancel, dict(x=1498, y=355, to_x=1610, to_y=690)):
            raise InterruptedError
    assert [call.args[0] for call in room.call_args_list] == [points, ()]
    room.reset_mock()
    with desktop._uncover(cancel, dict(action="type", text="план")):
        pass
    room.assert_not_called()
