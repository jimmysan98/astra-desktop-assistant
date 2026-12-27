"""Opt-in Windows test. Uses only a newly created blank Notepad window.

--input exercises typed commands and pre-transcribed dialogue. --voice also opens the microphone for
a bounded test. No recordings, cloud requests, clipboard, or personal profile.
"""
import argparse
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))


def start_panel(voice):
    """Run from a foreground app, as in normal use. Never force Windows focus."""
    import tkinter as tk
    panel = tk.Tk()
    panel.title("Astra 6.3 — проверка Блокнота")
    panel.resizable(False, False)
    panel.configure(padx=26, pady=18)
    tk.Label(panel, text="Проверка в новом окне Блокнота", font=("Segoe UI", 13, "bold")).pack()
    tk.Label(panel, text=("Голосом после сигнала · до 100 секунд" if voice else "Без микрофона"),
             font=("Segoe UI", 11)).pack(pady=8)
    started = False
    def begin():
        nonlocal started
        started = True
        button.configure(state="disabled", text="Оставьте мышь на месте")
        # Wait for the initiating click to settle before installing the normal
        # intervention hook. Any later movement still aborts the test.
        panel.after(2200, panel.quit)
    button = tk.Button(panel, text="Начать проверку", command=begin, font=("Segoe UI", 12),
                       padx=18, pady=4)
    button.pack(pady=6)
    panel.protocol("WM_DELETE_WINDOW", panel.quit)
    panel.after(90000, panel.quit)
    print("PANEL ready", flush=True)
    panel.mainloop()
    if not started:
        panel.destroy()
        raise RuntimeError("Test was not started")
    return panel


def interior_pause_ms(pcm):
    """Approximate the longest quiet interval inside a phrase, retaining no audio."""
    import numpy as np
    size = len(pcm) // 1024
    if size < 8:
        return 0
    frames = np.frombuffer(pcm, "<i2", size * 512).reshape(-1, 512).astype(np.float32)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    voiced = np.flatnonzero(rms > max(80., .12 * np.percentile(rms, 90)))
    if len(voiced) < 6:
        return 0
    return 32 * max(0, int(np.max(np.diff(voiced[2:-2]))) - 1)


def run(home, voice, bundle=None, microphone=None, cue=False, review=False, panel=False,
        full=False, switch=False):
    from builtins import print as log
    started = time.monotonic()

    def print(*values, **kwargs):
        log(f"t=+{time.monotonic() - started:.3f}s", *values, **kwargs)

    user_profile = os.environ["USERPROFILE"]
    os.environ.update(USERPROFILE=str(home), ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0",
                      ASTRA_MEMORY_DB=str(home / "test.db"), ASTRA_TTS="silero", ASTRA_STT="vosk",
                      ASTRA_PRELOAD_VOICE="0")
    if bundle:
        from check_pc_bundle import check_bundle, BundledApp
        assets, files = check_bundle(bundle.resolve())
        sys.meta_path.insert(0, BundledApp(assets, files))
        sys._MEIPASS = str(assets)
        sys.path.insert(0, str(assets))
    else:
        sys.path.insert(0, str(ROOT / "core" / "target" / "release"))
    import astra_core
    import win32gui as gui
    from importlib import import_module
    config = import_module("astra_assistant.app.config")
    if bundle:
        config.RESOURCES_DIR = assets / "resources"
        config.VOSK_DIR = config.RESOURCES_DIR / "vosk" / "vosk-model-small-ru-0.22"
    from astra_assistant.app.pc_live import LiveDesktop
    from astra_assistant.app.pc_windows import WindowsDesktop
    from astra_assistant.app.pc_commands import ControlError
    from astra_assistant.app.runtime import Runtime
    from astra_assistant.app.pc_independent import _Editor
    if bundle:
        assert Path(astra_core.__file__).parent == assets
        assert Path(config.__file__).is_relative_to(assets)
    config.USER_CONFIG_FILE = home / "config.json"
    previous = set()

    def collect(hwnd, _):
        if gui.GetClassName(hwnd) == "Notepad":
            previous.add(hwnd)
            gui.EnumChildWindows(hwnd, lambda child, _: previous.add(child), None)

    gui.EnumWindows(collect, None)
    old = WindowsDesktop()
    origin = old.foreground()
    can_check = bool(origin in previous and old.windows(only=origin))
    owned = []
    done = threading.Event()
    switch_probe = threading.Event()
    forbidden = []
    rt = Runtime(astra_core, lambda *_: None)
    svc = rt.services
    execute = svc.execute

    def launch(row):
        if (row["action"], row["target"]) != ("desktop", "блокнот") or owned:
            raise ControlError("Unexpected launch")
        print("LAUNCH", len(previous), gui.GetForegroundWindow(), flush=True)
        os.environ["USERPROFILE"] = user_profile
        try:
            return execute(row)
        finally:
            os.environ["USERPROFILE"] = str(home)

    svc.execute = launch
    svc.profile.update(memory=False, volume=75 if voice else 0)
    svc.pc.live = LiveDesktop()

    class TestWindow(WindowsDesktop):
        last = None

        def windows(self, *, only=None):
            active = self.foreground()
            if self.last != active:
                self.last = active
                print("ACTIVE", active, "existing", active in previous, "notepad",
                      bool(active and gui.GetClassName(active) == "Notepad"), flush=True)
            # The chat can obscure the disposable window before the first request.
            # Expose only this editor to Astra, with real foreground and identity checks.
            h = owned[0] if owned else active
            if not owned and only is None and active == origin:
                fresh = []
                def inspect_new(candidate, _):
                    if (candidate not in previous and gui.GetClassName(candidate) == "Notepad"
                            and gui.IsWindowVisible(candidate) and not gui.IsIconic(candidate)):
                        fresh.append(candidate)
                gui.EnumWindows(inspect_new, None)
                if len(fresh) > 1:
                    raise ControlError("Multiple new editors. Test cancelled.")
                if fresh:
                    h = fresh[0]
            if not h or only not in (None, h) or not gui.IsWindow(h):
                return []
            if gui.GetClassName(h) != "Notepad" or h in previous:
                return []
            rows = super().windows(only=h)
            if not rows or rows[0]["app"].casefold() != "notepad.exe":
                return []
            try:
                doc = self.notepad_binding(h, threading.Event())
            except ControlError as exc:
                print("Waiting for blank editor", h, str(exc), flush=True)
                return []
            if not owned:
                if doc.field in previous or doc.text or doc.selection != (0, 0):
                    return []
                owned.extend((h, doc.field, doc.identity))
                print("NEW", h, doc.field, flush=True)
            return rows if (doc.field, doc.identity) == tuple(owned[1:]) else []

        def focus(self, hwnd, cancel, **kwargs):
            if switch_probe.is_set():
                forbidden.append("focus")
                raise ControlError("Unexpected focus during switch check")
            starting = self.foreground() == origin and getattr(cancel, "opened", False)
            if not owned or hwnd != owned[0] or (not voice and not starting and self.foreground() != hwnd):
                raise ControlError("Test focus lost")
            doc = self.notepad_binding(hwnd, cancel)
            if [hwnd, doc.field, doc.identity] != owned:
                raise ControlError("Test editor changed")
            super().focus(hwnd, cancel, **kwargs)

        def perform(self, action, hwnd, area, cancel):
            if switch_probe.is_set():
                forbidden.append("perform")
                raise ControlError("Unexpected input during switch check")
            doc = self.notepad_document(hwnd, cancel)
            if [hwnd, doc.field, doc.identity] != owned or action["action"] not in {"type", "key"}:
                raise ControlError("Outside test document")
            if action["action"] == "key" and "+".join(action["keys"]) not in {
                    "ctrl+home", "ctrl+end", "end", "ctrl+a", "enter"}:
                raise ControlError("Outside test keyboard actions")
            super().perform(action, hwnd, area, cancel)

    def read():
        assert owned and gui.GetForegroundWindow() == owned[0] and gui.IsChild(*owned[:2])
        return _Editor.native(owned[1]).read(stable=True)[0]

    svc.pc.driver_factory = TestWindow
    run_work = svc.pc._execute
    async def traced(*args, **kwargs):
        try:
            return await run_work(*args, **kwargs)
        except Exception:
            import traceback
            traceback.print_exc()
            raise
    svc.pc._execute = traced

    def verify_real_switch():
        """Let the operator change focus during review. No focus or edit is allowed."""
        before = read()
        svc.pc_mode = "review"
        switch_probe.set()
        async def check():
            token = None
            def on_review(kind, **data):
                nonlocal token
                if kind == "pc.review":
                    token = data["token"]
            task = asyncio.create_task(svc.pc.run("В Блокноте напечатай: Проверка отмены",
                                                   svc, svc.thread_id, on_review))
            try:
                async with asyncio.timeout(8):
                    while not token and not task.done():
                        await asyncio.sleep(.02)
                assert token, "The guard test did not reach review"
                print("SWITCH NOW · microphone off", flush=True)
                async with asyncio.timeout(35):
                    while not (other := gui.GetForegroundWindow()) or other == owned[0] or old.is_own_window(other):
                        await asyncio.sleep(.05)
                assert svc.pc.resolve(token, 0)
                result = await asyncio.wait_for(task, 4)
                assert not forbidden and "изменил" in result and "отмен" in result, result
                driver = WindowsDesktop()
                assert driver.windows(only=owned[0])
                bound = driver.notepad_binding(owned[0], threading.Event())
                assert [owned[0], bound.field, bound.identity] == owned and bound.text == before
                print("PASS real switch during review", owned[0], other, result, "unchanged", flush=True)
            finally:
                if not task.done():
                    svc.pc.stop()
                    await asyncio.gather(task, return_exceptions=True)
        asyncio.run_coroutine_threadsafe(check(), rt.loop).result(52)

    rt.start()
    launcher = None
    try:
        if voice:
            asyncio.run_coroutine_threadsafe(rt.pipeline.tts.warmup(config.config.voice_id), rt.loop).result(50)
            print("TTS ready before capture", flush=True)
        if panel:
            launcher = start_panel(voice)
            origin = gui.GetForegroundWindow()
            assert old.is_own_window(origin), "Test panel lost focus"
            can_check = False

        def send(line, expected, *, transcript=False):
            async def exercise():
                if transcript:
                    assert svc.accepts_speech(line)
                query = svc.pc_query(line)
                assert query, line

                def event(kind, **data):
                    if kind == "pc.review":
                        assert not transcript, "Unexpected UI review in direct microphone mode"
                        assert svc.pc.resolve(data["token"], 0)

                return await svc.pc.run(query, svc, svc.thread_id, event, microphone=transcript)
            answer = asyncio.run_coroutine_threadsafe(exercise(), rt.loop).result(22)
            print("PC", answer, flush=True)
            if not owned or gui.GetForegroundWindow() != owned[0]:
                raise AssertionError("Isolated editor was not acquired or lost focus. No further input.")
            assert read() == expected, "Document mismatch"
            print("READBACK", repr(expected), flush=True)
            return answer

        svc.pc_mode = "review"
        assert "Готово" in send("Открой Блокнот и напечатай: Тест Astra", "Тест Astra")
        if launcher:
            launcher.destroy()
            launcher = None
        title = gui.GetWindowText(owned[0])
        if can_check:
            assert old.foreground() != origin and gui.IsWindow(origin)
            try:
                old.check(origin, threading.Event())
            except ControlError:
                print("PASS real foreground switch", origin, old.foreground(), flush=True)
            else:
                raise AssertionError("Previous window still accepted after focus change")
        assert "проверен" in send("Замени текст в Блокноте на Проверка 123", "Проверка 123")
        print("TITLE CHANGED", gui.GetWindowText(owned[0]) != title, flush=True)
        if not voice or full:
            svc.pc_mode = "direct"
            assert "проверен" in send("Задача на ПК: добавь в Блокноте вторую строку: Голос работает",
                                     "Проверка 123\nГолос работает")
            svc.pc_mode = "review"
            three = "Проверка 123\nГолос работает\nПовторный тест"
            assert "действий" in send("В Блокноте нажми End, затем Enter и напечатай: Повторный тест", three)
            svc.pc_mode = "direct"
            svc.pc.live.hands_free = True
            print("TRANSCRIPTS ONLY", flush=True)
            assert "Какой текст" in send("Добавь в Блокноте вторую строку", three, transcript=True)
            assert "Разрешить" in send("Текст Проверка диалога", three, transcript=True)
            four = three.replace("\n", "\nПроверка диалога\n", 1)
            assert "проверен" in send("Да, разрешаю", four, transcript=True)
            assert "имели в виду Блокнот" in send("Добавь в блогноте вторую строку: Отказ", four,
                                                   transcript=True)
            assert "Разрешить" in send("Да", four, transcript=True)
            assert "Остановлено" in send("Нет", four, transcript=True)
            print("PASS proposed app and denied input left the editor unchanged", flush=True)
            if not voice:
                if switch:
                    verify_real_switch()
                return
            svc.pc_mode = "review"
            assert "проверен" in send("Замени текст в Блокноте на Проверка 123", "Проверка 123")
        svc.pc_mode = "review" if review else "direct"
        original = svc.accepts_speech

        def accept(text):
            # Only accept this test's known utterances. Never echo unrelated audio.
            from astra_assistant.app.pc_apps import normalize_voice_command, parse_app_plan
            from astra_assistant.app.pc_live import suggested_editor
            _, line = svc.addressed(text)
            normal = normalize_voice_command(line).lower().strip(" .,!")
            proposal = suggested_editor(normal)
            plan = proposal or parse_app_plan(normal)
            request = (plan and plan.kind == "text_edit" and plan.edit_op == "append_line"
                       and "вторую строку" in normal
                       and (plan.missing_param == "line_text" or
                            (review and plan.text.casefold() == "голос работает")))
            response = normal in {
                              "голос работает", "текст голос работает", "да", "да разрешаю",
                              "текст второй строки голос работает", "второй строки голос работает",
                              "напиши голос работает", "напечатай голос работает",
                              "разрешаю", "разрешаю использовать клавиатуру", "подтверждаю",
                              "блокнот", "да блокнот", "нет", "отмена", "стоп"}
            if not ((request or response) and original(text)):
                relevant = {"голос", "голосом", "голоса", "глаз", "работает", "работать", "работай",
                            "голосовой", "работают", "текст", "второй", "строки", "строку", "блокноте",
                            "в", "добавь", "разрешаю", "да", "клавиатуру", "вторую", "на", "пока",
                            "блок", "блокнот", "блокнота", "блокноты", "блокноту", "блокнотик", "ноте"}
                print("UNMATCHED", [w if w in relevant else "…" for w in normal.split()[:8]], flush=True)
                return False
            if (response and normal not in {"отмена", "стоп"}
                    and not svc.pc.has_pending_clarification(svc.thread_id)):
                print("NO PENDING TASK", flush=True)
                return False
            print("SPEECH", "uncertain notepad name" if proposal else normal, flush=True)
            if normal in {"отмена", "стоп"}:
                done.set()
            return True

        svc.accepts_speech = accept
        if review:
            decide = svc.pc.try_voice_resolve_review

            def decide_test_review(thread_id, line, **kwargs):
                # Keep the real token/consent path. The test may approve only its
                # own deliberately restricted phrase on the disposable document.
                allowed = {"да", "да разрешаю", "да, разрешаю", "подтверждаю",
                           "разрешаю", "разрешаю использовать клавиатуру",
                           "нет", "стоп", "отмена", "отмени", "не надо"}
                if line.casefold().strip(" .!") not in allowed:
                    print("REVIEW unexpected answer", flush=True)
                    return None
                outcome = decide(thread_id, line, **kwargs)
                print("VOICE REVIEW", outcome, flush=True)
                return outcome

            svc.pc.try_voice_resolve_review = decide_test_review
        handle = rt.handle
        peak, last = 0., time.monotonic()
        barge = threading.Event()

        def on_audio(meta, pcm):
            nonlocal peak, last
            if meta["type"] == "mic.level":
                peak = max(peak, meta["level"])
                if time.monotonic() - last > 6:
                    print("PEAK", round(peak, 3), "focused", gui.GetForegroundWindow() == owned[0], flush=True)
                    peak, last = 0., time.monotonic()
            if meta["type"] in {"speech.start", "barge_in", "speech", "audio.error"}:
                print("EVENT", meta["type"], round(meta.get("vad_ms") or 0), flush=True)
            if meta["type"] == "speech" and pcm:
                print("INTERIOR QUIET ms", interior_pause_ms(pcm), flush=True)
            if meta["type"] == "barge_in":
                barge.set()
            handle(meta, pcm)

        rt.handle = on_audio
        def event(kind, data):
            if kind == "pc.review":
                print("REVIEW waiting for explicit consent", flush=True)
                if (not review or "голос работает" not in data.get("description", "").casefold()
                        or data.get("cloud") or len(data.get("windows", ())) != 1):
                    svc.pc.resolve(data["token"], None)
                    print("REVIEW unexpected action denied", flush=True)
            if kind == "chat.delta":
                print("REPLY", data.get("text"), flush=True)
            if kind == "chat.done" and not data.get("cancelled"):
                if gui.GetForegroundWindow() == owned[0] and read().casefold() == "проверка 123\nголос работает":
                    print("PASS voice readback", repr(read()), "interruption", barge.is_set(), flush=True)
                    done.set()

        def caption(data):
            if data.get("text"):
                print("TTS playback started", flush=True)

        rt.pipeline.avatar_controls = True
        rt.pipeline.avatar_caption = caption
        rt.pipeline.command_bar = event
        assert rt.capture(True, microphone=microphone), rt.capture_error
        print("READY", astra_core.active_input(), "mode", svc.pc_mode, flush=True)
        if cue:
            import winsound
            try:
                winsound.Beep(740, 180)
            except RuntimeError:
                print("System beep unavailable", flush=True)
        assert done.wait(100), "Timed out before a verified completion event"
        assert read().casefold() == "проверка 123\nголос работает", "Voice result not verified"
        if switch:
            assert rt.capture(False) and not rt.core.capture_running()
            rt.pipeline.command_bar = None
            verify_real_switch()
    finally:
        if launcher:
            launcher.destroy()
        if voice:
            rt.capture(False)
        rt.close()
        print("CLOSED", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", action="store_true")
    mode.add_argument("--voice", action="store_true")
    parser.add_argument("--bundle", type=Path, help="Verified local AstraStandalone directory")
    parser.add_argument("--microphone", help="Exact Windows audio input name for --voice only")
    parser.add_argument("--cue", action="store_true", help="One short beep at microphone readiness")
    parser.add_argument("--review", action="store_true", help="Test voice approval in review mode")
    parser.add_argument("--panel", action="store_true", help="Launch the test from a foreground window")
    parser.add_argument("--full", action="store_true", help="Also run all typed checks before the voice test")
    parser.add_argument("--switch", action="store_true", help="Wait for a real focus change during the last review")
    args = parser.parse_args()
    if (args.microphone or args.cue or args.review) and not args.voice:
        parser.error("--microphone, --cue and --review require --voice")
    if not __debug__:
        parser.error("Run without -O so that verification is enabled")
    with tempfile.TemporaryDirectory(prefix="astra-acceptance-") as tmp:
        run(Path(tmp), args.voice, args.bundle, args.microphone, args.cue, args.review, args.panel,
            args.full, args.switch)
