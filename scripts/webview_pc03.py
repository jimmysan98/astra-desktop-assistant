"""Hidden isolated WebView2 verification for DeepSeek PC review (Order #3).

Never shows windows over the desktop, steals real focus, captures the real
screen, opens audio devices, uses real keys/APIs, or dispatches OS input.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
os.environ.update(
    ASTRA_OFFLINE="1",
    ASTRA_ALLOW_CLOUD="0",
    ASTRA_PRELOAD_VOICE="0",
    ASTRA_PRELOAD_CHAT="0",
    ASTRA_LLM="local",
    ASTRA_TTS="silero",
)

try:
    import webview
    HAS_WEBVIEW = True
except Exception as exc:
    webview = None
    HAS_WEBVIEW = False
    WEBVIEW_IMPORT_ERROR = repr(exc)

from astra_assistant.app import attachments, bridge, config as settings, pc_control, pc_vision
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.ui_server import AstraUIServer
from astra_assistant.app.voice_access import VoiceAccess
from astra_assistant.app.window_manager import WindowManager


def make_synthetic_window_image(width: int = 640, height: int = 360) -> Image.Image:
    """Create a deterministic synthetic window image (never a real screenshot)."""
    img = Image.new("RGB", (width, height), (31, 35, 48))
    draw = ImageDraw.Draw(img)
    draw.rectangle((12, 12, width - 12, height - 12), outline=(59, 66, 89), width=2)
    draw.rectangle((350, 110, 490, 170), fill=(45, 52, 72), outline=(120, 150, 200), width=2)
    draw.text((390, 134), "Print", fill=(235, 240, 248))
    draw.text((28, height - 36), "SYNTHETIC WINDOW MOCK (NOT SCREEN)", fill=(156, 163, 175))
    return img


class FakeDesktop:
    """In-memory desktop driver recording every call without touching Windows."""

    def __init__(self, rows, img: Image.Image):
        self._rows = list(rows)
        self._img = img
        self.performed = []
        self.focused = []
        self.captures = 0

    def windows(self, only=None):
        if only is not None:
            return [r for r in self._rows if r["id"] == only]
        return list(self._rows)

    def foreground(self):
        return self._rows[0]["id"] if self._rows else None

    def field(self, hwnd):
        return 1

    def area(self, hwnd):
        return (100, 100, self._img.width, self._img.height)

    def check(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError

    def focus(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.focused.append(hwnd)

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.captures += 1
        return self._img.copy(), self.area(hwnd)

    @contextmanager
    def watch(self, cancel):
        yield

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.performed.append({"action": action, "hwnd": hwnd, "area": area})


def wait_for(window, expression: str, label: str, timeout: float = 18.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if window.evaluate_js(expression):
            return
        time.sleep(0.12)
    raise AssertionError(f"Timeout waiting for: {label}")


def main(folder: Path) -> None:
    if not HAS_WEBVIEW:
        print(f"WEBVIEW2_UNAVAILABLE: {WEBVIEW_IMPORT_ERROR}", flush=True)
        raise SystemExit(2)

    original_create = webview.create_window

    def hidden_window(**kwargs):
        kwargs.update(hidden=True, focus=False, on_top=False)
        return original_create(**kwargs)

    settings.config.click_through_on_start = False
    settings.config.voice_id = "xenia"
    settings.USER_CONFIG_FILE = folder / "config.json"
    os.environ["ASTRA_MEMORY_DB"] = str(folder / "memory.db")

    manager = WindowManager()
    api = bridge.AstraBridge(window_manager=manager)
    with patch.object(webview, "create_window", hidden_window):
        avatar, dash = manager.create_windows(js_api=api)
    api.attach_windows(avatar, dash)

    rt = Runtime(None, lambda *_: None)
    api._runtime = rt
    api._voices = rt.access = VoiceAccess(folder)
    rt.pipeline.tts.access = rt.access
    # Never load Silero/torch or open any audio playback device during this UI verification.
    async def silent_tts_stream(*args, **kwargs):
        if False:
            yield None
    rt.pipeline.tts.synthesize_stream = silent_tts_stream
    rt.core.write_pcm = lambda *args, **kwargs: True
    rt.core.drain_playback = lambda *args, **kwargs: True
    # Mark capture_running True only inside this mock runtime so handle(type="speech")
    # follows the real Pipeline speech path without opening any audio device.
    rt.core.capture_running = lambda: True

    synth_img = make_synthetic_window_image(640, 360)
    synth_buf = io.BytesIO()
    synth_img.save(synth_buf, "JPEG", quality=82)
    synth_jpeg_b64 = base64.b64encode(synth_buf.getvalue()).decode("ascii")

    initial_driver = FakeDesktop(
        [{"id": 101, "app": "chrome.exe", "title": "Страница печати"}],
        synth_img,
    )
    state = {
        "driver": initial_driver,
        "drivers": [initial_driver],
        "emitted": [],
        "reviews": [],
        "propose_calls": [],
        "observe_modes": [],
        "ocr_calls": 0,
        "seen_tokens": [],
        "bridge_approve_once": None,
        "bridge_approve_calls": 0,
        "resolve_calls": [],
        "lock": threading.Lock(),
    }

    # Тестовый мост ТОЛЬКО для перехода с 1-го на 2-й этап с поддельным драйвером и моделью:
    # не подделывает isTrusted и не меняет production-код. Перехватывает rt.services.pc.resolve
    # (его каждый раз вызывает desktop_api.resolve_pc_review), перенаправляя (token, None) -> 0
    # только для заранее помеченного одноразового токена этапа 1 (при закрытии через штатный decide(null)).
    orig_pc_resolve = rt.services.pc.resolve

    def bridged_pc_resolve(token, index, independent=False):
        with state["lock"]:
            state["resolve_calls"].append({"token": token, "index": index})
            if state["bridge_approve_once"] == token and index is None:
                state["bridge_approve_once"] = None
                state["bridge_approve_calls"] += 1
                index = 0
        return orig_pc_resolve(token, index, independent)

    rt.services.pc.resolve = bridged_pc_resolve

    def bridge_stage1_to_stage2(token: str) -> None:
        with state["lock"]:
            state["bridge_approve_once"] = token
        dash.evaluate_js("document.getElementById('pc-deny').click(); true")

    rt.services.pc.driver_factory = lambda: state["driver"]
    rt.services.profile.update(provider="deepseek", model="deepseek-flash", memory=False, web=False, wake_name="Астра", wake_only=False)
    rt.start()

    orig_emit = rt.pipeline.emit

    def tracking_emit(kind, **payload):
        with state["lock"]:
            state["emitted"].append((kind, dict(payload)))
            if kind == "pc.review":
                state["reviews"].append(dict(payload))
                if payload.get("token"):
                    state["seen_tokens"].append(payload["token"])
        return orig_emit(kind, **payload)

    rt.pipeline.emit = tracking_emit

    orig_observe = pc_vision.observe

    def tracking_observe(driver, hwnd, cancel, *, text_only=False):
        with state["lock"]:
            state["observe_modes"].append(bool(text_only))
        return orig_observe(driver, hwnd, cancel, text_only=text_only)

    async def fake_ocr(image, positions=False):
        with state["lock"]:
            state["ocr_calls"] += 1
        return [("Печать", 420, 140)] if positions else "Печать"

    async def fake_propose(services, thread_id, provider, model, query, frame, previous, cancel):
        with state["lock"]:
            state["propose_calls"].append({
                "provider": provider,
                "model": model,
                "query": query,
                "has_jpeg": bool(frame.jpeg),
                "has_words": bool(frame.words),
                "step": len(previous),
            })
        if previous:
            return {"action": "done", "text": "Готово (имитация)."}
        return {"action": "click", "x": 420, "y": 140}

    def last_review(after_index: int) -> dict:
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            with state["lock"]:
                if len(state["reviews"]) > after_index:
                    return state["reviews"][after_index]
            time.sleep(0.08)
        raise AssertionError(f"Timeout waiting for pc.review #{after_index + 1}")

    def wait_done(after_emit: int) -> dict:
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            with state["lock"]:
                for kind, payload in state["emitted"][after_emit:]:
                    if kind == "chat.done":
                        return payload
            time.sleep(0.08)
        raise AssertionError("Timeout waiting for chat.done")

    def send_pc_chat(text: str) -> None:
        wait_for(
            dash,
            "document.getElementById('btn-stop-chat').hidden && !document.getElementById('btn-send-chat').disabled",
            "composer ready for next PC turn",
        )
        dash.evaluate_js(f"""(() => {{
            const input = document.getElementById('chat-input-text');
            input.value = {json.dumps(text, ensure_ascii=False)};
            input.dispatchEvent(new Event('input', {{bubbles: true}}));
            document.getElementById('btn-send-chat').click();
            return true;
        }})()""")

    results = []
    report = {"engine": {}, "checks": [], "diagnostics": []}

    def record(name: str, detail: str = ""):
        report["checks"].append({"name": name, "status": "PASS", "detail": detail})
        print(f"PASS | {name}" + (f" | {detail}" if detail else ""), flush=True)

    def verify():
        try:
            with (
                patch.object(pc_control, "offline", lambda: False),
                patch.object(pc_vision, "offline", lambda: False),
                patch.object(pc_vision, "observe", tracking_observe),
                patch.object(pc_vision, "propose", fake_propose),
                patch.object(attachments, "_ocr", fake_ocr),
            ):
                # 0) Wait for dashboard ready + local WS connected.
                deadline = time.monotonic() + 24
                while time.monotonic() < deadline:
                    info = dash.evaluate_js("""({
                        protocol: location.protocol,
                        readyState: document.readyState,
                        agentState: document.querySelector('#agent-status')?.dataset.state,
                        apiStop: typeof window.pywebview?.api?.stop_pc_control,
                        apiResolve: typeof window.pywebview?.api?.resolve_pc_review,
                        apiPreview: typeof window.pywebview?.api?.pc_preview,
                        ua: navigator.userAgent,
                        dpr: window.devicePixelRatio,
                        inner: [window.innerWidth, window.innerHeight],
                        screen: [screen.width, screen.height],
                        visibility: document.visibilityState,
                    })""")
                    if info and info["agentState"] == "ready" and info["apiResolve"] == "function":
                        break
                    time.sleep(0.2)
                assert info["protocol"] == "http:" and info["agentState"] == "ready", info
                report["engine"] = {
                    "ua": info["ua"],
                    "devicePixelRatio": info["dpr"],
                    "innerViewport": info["inner"],
                    "screen": info["screen"],
                    "visibilityState": info["visibility"],
                    "note": "Скрытое окно WebView2; devicePixelRatio отражает текущий масштаб, системный DPI не изменялся.",
                }
                print("ENGINE |", json.dumps(report["engine"], ensure_ascii=False), flush=True)
                record("WebView2 старт (скрытый, loopback WS и pywebview API)")

                # 1) Путь чата «Плюс → Управление ПК» с deepseek-flash (два отдельных этапа).
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                dash.evaluate_js("""
                    document.querySelector('[data-tab=home]').click();
                    document.getElementById('composer-tools-toggle').click();
                    document.getElementById('chat-control-pc').click();
                    document.getElementById('chat-input-text').value += 'найди кнопку Печать TEST_PRIVATE_PC_CHAT';
                    document.getElementById('chat-input-text').dispatchEvent(new Event('input', {bubbles: true}));
                    document.getElementById('btn-send-chat').click();
                    true
                """)
                r1 = last_review(rev_base)
                wait_for(dash, "document.getElementById('pc-review').open", "chat stage 1 open")
                s1 = dash.evaluate_js("""({
                    title: document.getElementById('pc-title').textContent,
                    cloudHidden: document.getElementById('pc-cloud').hidden,
                    cloud: document.getElementById('pc-cloud').textContent,
                    allowText: document.getElementById('pc-allow').textContent,
                    picHidden: document.getElementById('pc-picture').hidden,
                    winText: document.getElementById('pc-window').selectedOptions[0]?.textContent || '',
                })""")
                assert s1["title"] == "Разрешить анализ окна?", s1
                assert not s1["cloudHidden"] and "deepseek-flash" in s1["cloud"] and "снимки выбранного окна" in s1["cloud"], s1
                assert s1["allowText"] == "Разрешить для задачи" and s1["picHidden"], s1
                assert "chrome.exe" in s1["winText"], s1

                # Синтетический клик НЕ должен разрешить и НЕ должен вызывать resolve_pc_review.
                calls_before = len(state["resolve_calls"])
                dash.evaluate_js("document.getElementById('pc-allow').click(); true")
                time.sleep(0.15)
                assert dash.evaluate_js("document.getElementById('pc-review').open") is True
                assert len(state["resolve_calls"]) == calls_before, state["resolve_calls"]
                assert not state["propose_calls"] and not state["driver"].performed

                # Переход на 2-й этап ТОЛЬКО тестовым мостом с поддельным драйвером и моделью.
                bridge_stage1_to_stage2(r1["token"])
                r2 = last_review(rev_base + 1)
                assert r2["preview"] is True and not r2["cloud"]
                wait_for(
                    dash,
                    "document.getElementById('pc-review').open && !document.getElementById('pc-picture').hidden && document.querySelector('#pc-picture img').naturalWidth === 640",
                    "chat stage 2 preview decoded",
                )
                s2 = dash.evaluate_js("""({
                    title: document.getElementById('pc-title').textContent,
                    cloudHidden: document.getElementById('pc-cloud').hidden,
                    allowText: document.getElementById('pc-allow').textContent,
                    markerHidden: document.querySelector('#pc-picture span').hidden,
                    markerLeft: document.querySelector('#pc-picture span').style.left,
                    markerTop: document.querySelector('#pc-picture span').style.top,
                    note: document.getElementById('pc-note').textContent,
                })""")
                assert s2["title"] == "Проверить действие ИИ" and s2["cloudHidden"], s2
                assert s2["allowText"] == "Выполнить один раз" and not s2["markerHidden"], s2
                expected_l = round((420.5 / 640) * 100, 1)
                expected_t = round((140.5 / 360) * 100, 1)
                assert abs(float(s2["markerLeft"].rstrip("%")) - expected_l) < 0.2, s2
                assert abs(float(s2["markerTop"].rstrip("%")) - expected_t) < 0.2, s2
                assert state["observe_modes"][-1] is False and state["propose_calls"][-1]["has_jpeg"] is True

                # Отказ на этапе 2 -> ни одного вызова ввода!
                dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                done1 = wait_done(emit_base)
                assert "Управление у вас" in done1["text"] or "Остановлено" in done1["text"], done1
                assert not state["driver"].performed
                wait_for(dash, "!document.getElementById('pc-review').open", "chat stage 2 closed")
                record("Чат «Плюс → Управление ПК» (deepseek-flash): 2 этапа, синтетический клик отклонён, отказ без ввода", f"marker=({s2['markerLeft']}, {s2['markerTop']})")

                # 1b) Проверка рассинхронизации UI/сервера: прямой серверный resolve(token, 0) при открытом UI-диалоге
                # оставляет pending в pc_control.mjs -> на 2-м pc.review срабатывает fail-closed stop().
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                send_pc_chat("ПК, найди кнопку Печать")
                rd1 = last_review(rev_base)
                wait_for(dash, "document.getElementById('pc-review').open", "desync stage 1 open")
                assert orig_pc_resolve(rd1["token"], 0) is True
                last_review(rev_base + 1)
                done_desync = wait_done(emit_base)
                wait_for(dash, "!document.getElementById('pc-review').open", "desync closed fail-closed")
                assert "Остановлено" in done_desync["text"], done_desync
                assert not state["driver"].performed
                record("Серверный resolve без закрытия UI завершается fail-closed остановкой (pc_control.mjs:98)")

                # 2) Имитация распознанной фразы «Астра, на компьютере найди кнопку Печать» (deepseek-flash).
                wait_for(dash, "document.getElementById('btn-stop-chat').hidden", "composer idle before voice")
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                voice_id = "voice-pc03-print"
                rt.loop.call_soon_threadsafe(
                    rt.handle,
                    {
                        "type": "speech",
                        "id": voice_id,
                        "text": "Астра, на компьютере найди кнопку Печать",
                        "thread_id": rt.services.thread_id,
                    },
                    b"",
                )
                rv1 = last_review(rev_base)
                wait_for(dash, "document.getElementById('pc-review').open", "voice stage 1 open")
                with state["lock"]:
                    voice_events = [p for k, p in state["emitted"][emit_base:] if k == "chat.user"]
                assert voice_events and voice_events[0].get("local_preview") is True, voice_events
                assert "deepseek-flash" in rv1["cloud"] and "снимки выбранного окна" in rv1["cloud"]
                calls_before = len(state["resolve_calls"])
                dash.evaluate_js("document.getElementById('pc-allow').click(); true")
                time.sleep(0.12)
                assert dash.evaluate_js("document.getElementById('pc-review').open") is True
                assert len(state["resolve_calls"]) == calls_before, state["resolve_calls"]
                bridge_stage1_to_stage2(rv1["token"])
                rv2 = last_review(rev_base + 1)
                assert rv2["preview"] is True
                wait_for(dash, "document.getElementById('pc-review').open && !document.getElementById('pc-picture').hidden", "voice stage 2 preview")
                dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                done2 = wait_done(emit_base)
                assert "Остановлено" in done2["text"], done2
                assert not state["driver"].performed
                record("Голос chat.user «Астра, на компьютере найди кнопку Печать» (deepseek-flash): 2 этапа, отказ без ввода")

                # 3) Текстовый DeepSeek (deepseek-chat): OCR и координаты без JPEG при запросе к модели; ленивый JPEG для предпросмотра.
                rt.services.profile.update(provider="deepseek", model="deepseek-chat")
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                send_pc_chat("ПК, найди кнопку Печать")
                rt1 = last_review(rev_base)
                wait_for(dash, "document.getElementById('pc-review').open", "text mode stage 1 open")
                t1_dom = dash.evaluate_js("""({
                    cloud: document.getElementById('pc-cloud').textContent,
                    cloudHidden: document.getElementById('pc-cloud').hidden,
                    picHidden: document.getElementById('pc-picture').hidden,
                    allowText: document.getElementById('pc-allow').textContent,
                })""")
                assert not t1_dom["cloudHidden"] and "deepseek-chat" in t1_dom["cloud"], t1_dom
                assert "распознанный текст окна с координатами без изображений" in t1_dom["cloud"], t1_dom
                assert t1_dom["picHidden"] is True and t1_dom["allowText"] == "Разрешить для задачи", t1_dom
                assert "deepseek-chat" in rt1["cloud"] and "распознанный текст окна с координатами без изображений" in rt1["cloud"], rt1
                bridge_stage1_to_stage2(rt1["token"])
                rt2 = last_review(rev_base + 1)
                assert rt2["preview"] is True
                assert state["observe_modes"][-1] is True
                assert state["propose_calls"][-1]["has_jpeg"] is False and state["propose_calls"][-1]["has_words"] is True
                wait_for(dash, "document.getElementById('pc-review').open && !document.getElementById('pc-picture').hidden", "text mode local preview")
                dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                wait_done(emit_base)
                assert not state["driver"].performed
                record("DeepSeek текстовый (deepseek-chat): OCR без JPEG в модели + локальный JPEG предпросмотра")

                # 4) Просроченный/неверный токен через pywebview API (Promise) не разрешает ввод.
                dash.evaluate_js("""
                    window.__pc03_tok = 'pending';
                    window.pywebview.api.resolve_pc_review('deadbeef' + '0'.repeat(24), 0)
                        .then(v => { window.__pc03_tok = v; }, e => { window.__pc03_tok = 'err:' + e; });
                    true;
                """)
                wait_for(dash, "window.__pc03_tok !== 'pending'", "resolve_pc_review promise settled")
                tok_res = dash.evaluate_js("window.__pc03_tok")
                assert tok_res is False, tok_res
                assert not state["driver"].performed
                record("Неверный/просроченный токен отклонён resolve_pc_review -> false")

                # 5a) Точная команда «напечатай» с \u202E и >1000 символов отклоняется валидатором pc_commands.py.
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                long_xss_body = 'SECRET_XSS_CMD <img src=x onerror="window.__xss=1">\u202E ' + ("Длинная строка 1234567890 " * 40)
                send_pc_chat(f"ПК, напечатай {long_xss_body}")
                done_blocked = wait_done(emit_base)
                assert "Не удалось проверить действие" in done_blocked["text"], done_blocked
                assert len(state["reviews"]) == rev_base and not state["driver"].performed
                record("Точная команда «напечатай» с [U+202E] и длиной >1000 отклонена pc_commands.validate без ввода")

                # 5b) Свободная длинная команда с дублями заголовков, \u202E, XSS и проверкой скролла / DS-4.
                dup_driver = FakeDesktop(
                    [
                        {"id": 201, "app": "notepad.exe", "title": "Безымянный"},
                        {"id": 202, "app": "notepad.exe", "title": "Безымянный"},
                    ],
                    synth_img,
                )
                state["driver"] = dup_driver
                state["drivers"].append(dup_driver)
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                send_pc_chat(f"ПК, найди кнопку {long_xss_body}")
                last_review(rev_base)
                wait_for(dash, "document.getElementById('pc-review').open", "dup+long open")
                dup_info = dash.evaluate_js("""(() => {
                    const body = document.querySelector('#pc-review .pc-body');
                    const sel = document.getElementById('pc-window');
                    const opts = [...sel.options].map(o => o.textContent);
                    const br = document.getElementById('pc-review').getBoundingClientRect();
                    const sr = sel.getBoundingClientRect();
                    return {
                        xss: window.__xss ?? null,
                        imgs: document.querySelectorAll('#pc-description img').length,
                        hasRloMarker: document.getElementById('pc-description').textContent.includes('[U+202E]'),
                        opts,
                        allowDisabled: document.getElementById('pc-allow').disabled,
                        rule: document.getElementById('pc-rule').textContent,
                        overflows: body.scrollHeight > body.clientHeight + 2,
                        windowVisibleBeforeScroll: sr.top >= br.top - 1 && sr.bottom <= br.bottom + 1,
                    };
                })()""")
                assert dup_info["xss"] is None and dup_info["imgs"] == 0, dup_info
                assert dup_info["hasRloMarker"] is True, dup_info
                assert dup_info["opts"] == [
                    "Выберите окно…",
                    "№1 · окно 201 · notepad.exe — Безымянный",
                    "№2 · окно 202 · notepad.exe — Безымянный",
                ], dup_info
                assert dup_info["allowDisabled"] is True, dup_info
                if dup_info["overflows"]:
                    assert "Прокрутите до конца" in dup_info["rule"], dup_info
                assert dup_info["windowVisibleBeforeScroll"], dup_info
                dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                wait_done(emit_base)
                assert not state["driver"].performed
                record("Дубли заголовков (№1/№2), длинная команда, XSS, [U+202E] и блокировка до выбора/прокрутки")

                # 6) Смена чата при открытом #pc-review закрывает диалог и останавливает PCControl.
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                send_pc_chat("ПК, нажми Tab")
                last_review(rev_base)
                wait_for(dash, "document.getElementById('pc-review').open", "review open before chat switch")
                dash.evaluate_js("document.getElementById('btn-new-chat').click(); true")
                wait_for(dash, "!document.getElementById('pc-review').open", "chat switch closes pc-review")
                wait_done(emit_base)
                assert not state["driver"].performed
                record("Смена чата закрывает #pc-review и останавливает PCControl без ввода")

                # 7) Поздний ответ (pc.review, chat.delta, chat.done) с неизвестным/старым id не попадает в новый чат.
                dash.evaluate_js("window.__lateSeen = document.querySelectorAll('.chat-msg-astra').length; true")
                orig_emit("pc.review", id="pc03-switch-chat", token="f" * 32,
                          windows=["fake — stale"], preview=False, description="Поздний review")
                orig_emit("chat.delta", id="pc03-ghost-delta", text="GHOST_DELTA_TEXT")
                orig_emit("chat.done", id="pc03-ghost-done", text="GHOST_DONE_TEXT")
                time.sleep(0.25)
                assert dash.evaluate_js("!document.getElementById('pc-review').open") is True
                assert dash.evaluate_js("document.querySelectorAll('.chat-msg-astra').length === window.__lateSeen") is True
                record("Поздние pc.review, chat.delta и chat.done отклоняются")

                # 8) Чистая проверка DS-2 (point вне [0, 1]) через реальный pc_control.py -> WebView2 (fake to_pixels).
                rt.services.profile.update(provider="deepseek", model="deepseek-flash")
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                with patch.object(pc_control, "to_pixels", lambda action, area, size=None: dict(action="click", x=10, y=10)):
                    async def oob_propose(*args, **kwargs):
                        return {"action": "click", "x": 1600, "y": -144}
                    with patch.object(pc_vision, "propose", oob_propose):
                        send_pc_chat("ПК, найди кнопку Печать")
                        rr1 = last_review(rev_base)
                        wait_for(dash, "document.getElementById('pc-review').open", "DS-2 stage 1 open")
                        bridge_stage1_to_stage2(rr1["token"])
                        rr2 = last_review(rev_base + 1)
                        assert rr2["point"][0] > 1 and rr2["point"][1] < 0, rr2
                        wait_for(
                            dash,
                            "document.getElementById('pc-review').open && !document.getElementById('pc-picture').hidden && document.getElementById('pc-note').textContent.includes('Координаты вне снимка')",
                            "DS-2 note shown in WebView2",
                        )
                        oob_state = dash.evaluate_js("""({
                            markerHidden: document.querySelector('#pc-picture span').hidden,
                            allowDisabled: document.getElementById('pc-allow').disabled,
                            note: document.getElementById('pc-note').textContent,
                        })""")
                        assert oob_state["markerHidden"] is True and oob_state["allowDisabled"] is True, oob_state
                        dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                        wait_done(emit_base)
                all_performed = [entry for d in state["drivers"] for entry in d.performed]
                assert not all_performed, all_performed
                record("Регрессия DS-2 в WebView2: point вне [0, 1] скрывает маркер и блокирует #pc-allow", oob_state["note"])

                # 9) Недоступный снимок (pc_preview -> None) в реальном WebView2.
                rev_base = len(state["reviews"])
                emit_base = len(state["emitted"])
                with patch.object(rt.services.pc, "preview", lambda tok: None):
                    send_pc_chat("ПК, найди кнопку Печать")
                    rp1 = last_review(rev_base)
                    wait_for(dash, "document.getElementById('pc-review').open", "no-preview stage 1 open")
                    bridge_stage1_to_stage2(rp1["token"])
                    last_review(rev_base + 1)
                    wait_for(
                        dash,
                        "document.getElementById('pc-review').open && document.getElementById('pc-note').textContent.includes('Снимок недоступен')",
                        "preview unavailable shown",
                    )
                    np_state = dash.evaluate_js("""({
                        allowDisabled: document.getElementById('pc-allow').disabled,
                        picHidden: document.getElementById('pc-picture').hidden,
                        note: document.getElementById('pc-note').textContent,
                    })""")
                    assert np_state["allowDisabled"] is True and np_state["picHidden"] is True, np_state
                    dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                    wait_done(emit_base)
                assert not state["driver"].performed
                record("Недоступный снимок (pc_preview -> None) оставляет #pc-allow заблокированной")

                # 10) Финальный аудит localStorage и sessionStorage на отсутствие приватного текста, токенов и кадров.
                time.sleep(0.15)
                storage_dump = dash.evaluate_js("""({
                    ls: JSON.stringify(Object.fromEntries(Object.entries(localStorage))),
                    ss: JSON.stringify(Object.fromEntries(Object.entries(sessionStorage))),
                    historyText: document.getElementById('chat-history-box')?.textContent || '',
                })""")
                ls, ss, history_text = storage_dump["ls"], storage_dump["ss"], storage_dump["historyText"]
                forbidden = [
                    "TEST_PRIVATE_PC_CHAT",
                    "кнопку Печать",
                    "на компьютере",
                    "SECRET_XSS_CMD",
                    "GHOST_DELTA_TEXT",
                    "GHOST_DONE_TEXT",
                    synth_jpeg_b64[:48],
                    *state["seen_tokens"],
                ]
                for item in forbidden:
                    assert item not in ls, f"Приватные данные попали в localStorage: {item[:24]}"
                    assert item not in ss, f"Приватные данные попали в sessionStorage: {item[:24]}"
                    assert item not in history_text, f"Приватные данные попали в историю UI: {item[:24]}"
                assert state["bridge_approve_once"] is None, "Неиспользованный флаг тестового моста"
                all_performed = [entry for d in state["drivers"] for entry in d.performed]
                assert not all_performed, f"Обнаружен нежелательный ввод: {all_performed}"
                record("Аудит localStorage/sessionStorage/истории чист, 0 выполненных действий ввода")

                results.append(True)
        except Exception as exc:
            report["error"] = repr(exc)
            print(f"FAIL | {exc!r}", flush=True)
            raise
        finally:
            try:
                avatar.destroy()
            except Exception:
                pass
            try:
                dash.destroy()
            except Exception:
                pass

    try:
        webview.start(
            verify,
            http_server=True,
            server=AstraUIServer,
            private_mode=True,
            storage_path=str(folder / "browser"),
        )
    finally:
        rt.close()

    assert results == [True]
    if report["diagnostics"]:
        for d in report["diagnostics"]:
            print(f"DIAG | {d}", flush=True)
    total_performed = sum(len(d.performed) for d in state["drivers"])
    print(f"SUMMARY | engine=WebView2 | checks={len(report['checks'])} | bridge_stage_transitions={state['bridge_approve_calls']} | driver_performed={total_performed} | drivers={len(state['drivers'])}", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        main(Path(tmp))
