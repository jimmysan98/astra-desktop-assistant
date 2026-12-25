"""Self-contained live smoke test for Skydive Browser and Discord workflows.

Usage:
    --browser     Run isolated local browser mock test
    --discord     Run non-destructive live Discord check
    --steam       Run read-only Steam library discovery check
    --notepad     Run safe Notepad new-empty-tab check
    --calculator  Run safe Calculator 17*23 check and close

Safety guarantees:
- --browser uses ONLY an isolated 127.0.0.1 HTTP server (ephemeral port) and a
  temporary browser --user-data-dir profile, cleaned up in finally.
- --discord is strictly non-destructive: verifies detection, focuses Discord,
  captures a frame and reports OCR word count ONLY (never prints private message
  contents), opens Quick Switcher (Ctrl+K) and immediately presses Escape.
  Never types or sends any message in Discord.
"""
from __future__ import annotations

import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))

from astra_assistant.app import attachments, pc_apps, pc_live  # noqa: E402
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.pc_windows import WindowsDesktop  # noqa: E402

PAGE_1_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Astra Skydive Browser Test</title>
<style>
  :root { color-scheme: dark; }
  body {
    margin: 0; padding: 36px 48px;
    font-family: "Segoe UI", Arial, sans-serif;
    background: #141821; color: #f4f7fb;
  }
  h1 { font-size: 32px; margin: 0 0 24px; }
  .row { display: flex; gap: 20px; align-items: center; margin-bottom: 28px; flex-wrap: wrap; }
  button, a.nav {
    font-size: 22px; font-weight: 600; padding: 14px 24px;
    border-radius: 10px; border: 2px solid #5b8cff;
    background: #22304d; color: #ffffff; text-decoration: none; cursor: pointer;
  }
  button:hover, a.nav:hover { background: #2f436b; }
  input {
    font-size: 22px; padding: 12px 16px; width: 420px;
    border-radius: 10px; border: 2px solid #6b7b9a;
    background: #0e1218; color: #ffffff;
  }
  #status { font-size: 24px; font-weight: 600; color: #7ef0a6; margin-top: 12px; }
  .note { font-size: 20px; color: #c7d1e0; margin-top: 24px; }
</style>
</head>
<body>
  <h1>Astra Skydive Browser Test</h1>
  <div class="row">
    <button id="testBtn" type="button">Тестовая кнопка</button>
    <a class="nav" href="/discord">Перейти к Discord-макету</a>
  </div>
  <div class="row">
    <label for="searchBox" style="font-size:22px;">Поиск:</label>
    <input id="searchBox" type="text" placeholder="Поиск по странице" aria-label="Поиск">
  </div>
  <div id="status">Нажато: 0</div>
  <p class="note">Маркер поиска: Проверка навигации</p>
<script>
  let count = 0;
  document.getElementById("testBtn").addEventListener("click", async () => {
    count += 1;
    document.getElementById("status").textContent = "Нажато: " + count;
    try { await fetch("/api/clicked?n=" + count, { method: "POST" }); } catch (_) {}
  });
</script>
</body>
</html>
"""

PAGE_2_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Astra Discord Mock</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; height: 100vh; display: flex;
    font-family: "Segoe UI", Arial, sans-serif;
    background: #1e1f22; color: #f2f3f5;
  }
  aside {
    width: 260px; background: #2b2d31; padding: 22px 16px;
    border-right: 1px solid #3f4147;
  }
  h2 { font-size: 22px; margin: 0 0 18px; }
  .chan {
    display: block; width: 100%; text-align: left;
    margin-bottom: 12px; padding: 12px 14px; border: 0; border-radius: 8px;
    font-size: 20px; background: #313338; color: #f2f3f5; cursor: pointer;
  }
  .chan.active { background: #404249; font-weight: 700; }
  main { flex: 1; display: flex; flex-direction: column; padding: 24px 28px; }
  #header { font-size: 26px; font-weight: 700; margin-bottom: 20px; }
  #messages { flex: 1; font-size: 20px; line-height: 1.6; color: #dbdee1; }
  input {
    width: 100%; font-size: 20px; padding: 14px 16px; border-radius: 10px;
    border: 1px solid #4e5058; background: #383a40; color: #f2f3f5;
  }
</style>
</head>
<body>
  <aside>
    <h2>Сервер Астры</h2>
    <button class="chan active" data-ch="общий"># общий</button>
    <button class="chan" data-ch="разработка"># разработка</button>
    <button class="chan" data-ch="музыка"># музыка</button>
  </aside>
  <main>
    <div id="header">Канал: общий</div>
    <div id="messages">
      <p>Локальный тестовый макет Discord. Внешнего трафика нет.</p>
    </div>
    <input type="text" placeholder="Сообщение в #общий">
  </main>
<script>
  for (const btn of document.querySelectorAll(".chan")) {
    btn.addEventListener("click", async () => {
      document.querySelectorAll(".chan").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      const name = btn.dataset.ch;
      document.getElementById("header").textContent = "Канал: " + name;
      try { await fetch("/api/channel?name=" + encodeURIComponent(name), { method: "POST" }); } catch (_) {}
    });
  }
</script>
</body>
</html>
"""


def _frame_stats(image) -> tuple[float, float]:
    arr = np.asarray(image.convert("L"), dtype=np.float32)
    return float(arr.mean()), float(arr.std())


def _is_non_black(image) -> tuple[bool, float, float]:
    mean, std = _frame_stats(image)
    return (mean > 5.0 and std > 1.0), mean, std


def _start_mock_server():
    state = {"clicks": 0, "visited_discord": False, "channel": "общий"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):  # noqa: N802
            if self.path.startswith("/discord"):
                state["visited_discord"] = True
                body = PAGE_2_HTML.encode("utf-8")
            else:
                body = PAGE_1_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            parsed = urlsplit(self.path)
            if parsed.path == "/api/clicked":
                state["clicks"] += 1
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path == "/api/channel":
                params = parse_qs(parsed.query)
                state["channel"] = (params.get("name") or [""])[0]
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, state


def _find_window(driver: WindowsDesktop, predicate, timeout: float = 12.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for row in driver.windows():
            if predicate(row):
                return row
        time.sleep(0.2)
    return None


def _close_browser(proc: subprocess.Popen | None, hwnd: int | None, profile_dir: Path | None):
    if hwnd:
        try:
            import win32con
            import win32gui
            if win32gui.IsWindow(hwnd):
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
    if proc is not None:
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
    if profile_dir is not None:
        shutil.rmtree(profile_dir, ignore_errors=True)


def _reply_ok(reply: str) -> bool:
    if not isinstance(reply, str) or not reply.strip():
        return False
    folded = reply.strip().casefold()
    bad_markers = (
        "остановлено", "останавливается", "управление у вас", "не удалось",
        "нет активного", "нет доступных", "не вижу", "ошибка", "недоступно",
        "отпустите", "запуск доступен", "не нашла", "отменено", "время ",
    )
    return not any(marker in folded for marker in bad_markers)


def _wait_idle(min_ms: int = 800, timeout: float = 5.0) -> None:
    try:
        import win32api
    except Exception:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        idle = (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF
        if idle >= min_ms:
            return
        time.sleep(0.08)


def _noop_emit(kind: str, **data):
    pass


async def _run_browser_smoke() -> bool:
    browser_cmd = pc_apps.find_app_executable("chrome") or pc_apps.find_app_executable("edge")
    if not browser_cmd:
        print("FAIL [browser]: Chrome or Edge executable not found.")
        return False

    server, port, state = _start_mock_server()
    profile_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_browser_"))
    svc_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_svc_"))
    proc = None
    hwnd = None
    ok = True
    try:
        url = f"http://127.0.0.1:{port}/"
        proc = subprocess.Popen(
            [
                browser_cmd[0],
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-default-apps",
                "--disable-sync",
                "--disable-features=msEdgeFRE,msEdgeAccountConsistency,EdgeImportOnFirstRun",
                "--new-window",
                "--window-size=1100,760",
                url,
            ],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        driver = WindowsDesktop()
        row = _find_window(
            driver,
            lambda r: pc_apps.is_browser_exe(r["app"]) and "Astra Skydive Browser Test" in r["title"],
        )
        if not row:
            print("FAIL [browser]: Test browser window did not appear.")
            return False
        hwnd = row["id"]
        print(f"PASS [browser.launch]: {row['app']} hwnd={hwnd} title={row['title']!r}")
        time.sleep(0.8)

        svc = AssistantServices(svc_dir)
        svc.profile.update(volume=0)
        svc.pc.live = pc_live.LiveDesktop()

        cancel = threading.Event()
        with driver.watch(cancel):
            driver.windows(only=hwnd)
            driver.focus(hwnd, cancel)
            time.sleep(0.35)
            # 1. Foreground detection
            active = driver.prepare_live(None, cancel)
            fg_ok = active == hwnd
            print(f"{'PASS' if fg_ok else 'FAIL'} [browser.foreground]: active={active} expected={hwnd}")
            ok = ok and fg_ok

            # 2. Capture non-black Chromium frame + OCR
            driver.windows(only=hwnd)
            image, area = driver.capture(hwnd, cancel)
            non_black, mean, std = _is_non_black(image)
            words = await attachments._ocr(image, positions=True)
            print(
                f"{'PASS' if (non_black and words) else 'FAIL'} [browser.capture_ocr]: "
                f"size={image.size} mean={mean:.1f} std={std:.1f} words={len(words)}"
            )
            ok = ok and non_black and bool(words)

        # 3. Guide highlight + click + clear_annotations via real PCControl
        _wait_idle(600, 3.0)
        r_guide = await svc.pc.run("Покажи, где Тестовая кнопка", svc, svc.thread_id, _noop_emit)
        print(f"{'PASS' if 'Показала' in r_guide else 'FAIL'} [browser.guide]: {r_guide}")
        ok = ok and ("Показала" in r_guide)

        r_click = await svc.pc.run("Нажми на неё", svc, svc.thread_id, _noop_emit)
        time.sleep(0.4)
        clicked = state["clicks"] >= 1
        print(f"{'PASS' if clicked else 'FAIL'} [browser.click]: reply={r_click!r} clicks={state['clicks']}")
        ok = ok and clicked

        r_clear = await svc.pc.run("Убери пометки", svc, svc.thread_id, _noop_emit)
        clear_ok = _reply_ok(r_clear)
        print(f"{'PASS' if clear_ok else 'FAIL'} [browser.clear_annotations]: reply={r_clear!r}")
        ok = ok and clear_ok

        # 4. In-page search via real PCControl + AppPlan
        r_find = await svc.pc.run(
            "Найди на странице «Проверка навигации»", svc, svc.thread_id, _noop_emit
        )
        time.sleep(0.25)
        r_esc = await svc.pc.run("Нажми Escape", svc, svc.thread_id, _noop_emit)
        find_ok = _reply_ok(r_find) and _reply_ok(r_esc)
        print(
            f"{'PASS' if find_ok else 'FAIL'} [browser.in_page_search]: "
            f"find={r_find!r} esc={r_esc!r}"
        )
        ok = ok and find_ok

        # 5. Navigate to Page 2 via real PCControl (dynamic title change)
        r_nav = await svc.pc.run(
            f"Открой http://127.0.0.1:{port}/discord", svc, svc.thread_id, _noop_emit
        )
        page2 = _find_window(
            driver, lambda r: r["id"] == hwnd and "Astra Discord Mock" in r["title"], timeout=6.0
        )
        nav_ok = _reply_ok(r_nav) and page2 is not None and state["visited_discord"]
        print(
            f"{'PASS' if nav_ok else 'FAIL'} [browser.navigate_page2]: "
            f"reply={r_nav!r} visited={state['visited_discord']}"
        )
        ok = ok and nav_ok

        # 5b. Switch channel inside mock Discord DOM via OCR click
        time.sleep(0.4)
        r_chan = await svc.pc.run("Нажми на разработка", svc, svc.thread_id, _noop_emit)
        time.sleep(0.35)
        chan_dom_ok = state["channel"] == "разработка"
        with driver.watch(cancel):
            p2_img, _ = driver.capture(hwnd, cancel)
            p2_words = await attachments._ocr(p2_img, positions=True)
        joined_p2 = " ".join(w[0] for w in p2_words).casefold()
        chan_ocr_ok = "канал" in joined_p2 and "разработка" in joined_p2
        chan_ok = _reply_ok(r_chan) and chan_dom_ok and chan_ocr_ok
        print(
            f"{'PASS' if chan_ok else 'FAIL'} [browser.mock_channel_switch]: "
            f"reply={r_chan!r} channel={state['channel']!r} ocr_confirmed={chan_ocr_ok}"
        )
        ok = ok and chan_ok

        # 6. Tab shortcuts via real PCControl: Новая вкладка -> Закрой вкладку
        r_new_tab = await svc.pc.run("Новая вкладка", svc, svc.thread_id, _noop_emit)
        time.sleep(0.5)
        r_close_tab = await svc.pc.run("Закрой вкладку", svc, svc.thread_id, _noop_emit)
        time.sleep(0.4)
        back = _find_window(
            driver, lambda r: r["id"] == hwnd and "Astra Discord Mock" in r["title"], timeout=4.0
        )
        tab_ok = _reply_ok(r_new_tab) and _reply_ok(r_close_tab) and back is not None
        print(
            f"{'PASS' if tab_ok else 'FAIL'} [browser.tab_shortcuts]: "
            f"new={r_new_tab!r} close={r_close_tab!r}"
        )
        ok = ok and tab_ok

        # 7. Full-stack hands-free Skydive voice pipeline turn (no wake prefix)
        from astra_assistant.app.pipeline import Pipeline

        class _QuietCore:
            def capture_running(self):
                return True

            def publish(self, _payload):
                pass

            def write_pcm(self, _epoch, _block, _rate):
                return True

            def cancel_playback(self, _epoch):
                pass

        class _SilentTTS:
            async def synthesize_stream(self, _clause, _mood, _voice):
                if False:
                    yield None

        class _NoMem:
            async def search(self, *_a, **_kw):
                return []

        svc.pc.live.hands_free = True
        hf_accept = svc.accepts_speech("Новая вкладка") is True
        hf_query = svc.pc_query("Новая вкладка") is not None
        pipe = Pipeline(_QuietCore(), None, _SilentTTS(), svc, _NoMem(), services=svc)
        t1 = await pipe.run("hf_tab_open", 1, text="Новая вкладка", recognized_ms=12, voice="xenia")
        time.sleep(0.45)
        t2 = await pipe.run("hf_tab_close", 2, text="Закрой вкладку", recognized_ms=12, voice="xenia")
        time.sleep(0.35)
        back_hf = _find_window(
            driver, lambda r: r["id"] == hwnd and "Astra Discord Mock" in r["title"], timeout=4.0
        )
        hf_ok = (hf_accept and hf_query and t1.status in {"ok", "text_only"}
                 and t2.status in {"ok", "text_only"} and back_hf is not None)
        print(
            f"{'PASS' if hf_ok else 'FAIL'} [browser.hands_free_voice_pipeline]: "
            f"accepts_speech={hf_accept} pc_query={hf_query} open={t1.status} close={t2.status}"
        )
        ok = ok and hf_ok
    finally:
        _close_browser(proc, hwnd, profile_dir)
        shutil.rmtree(svc_dir, ignore_errors=True)
        server.shutdown()
        server.server_close()
    return ok


async def _run_discord_smoke() -> bool:
    driver = WindowsDesktop()
    rows = driver.windows()
    overlays = [r for r in rows if "discord overlay" in r["title"].casefold()]
    matches = pc_live.candidates(rows, "discord")
    if not matches:
        print(f"SKIP [discord]: No running Discord window found (overlays_excluded={len(overlays)}).")
        return True
    if len(matches) != 1:
        print(
            f"FAIL [discord.detect]: Expected 1 Discord window, found {len(matches)} "
            f"(overlays_excluded={len(overlays)})."
        )
        return False

    row = matches[0]
    hwnd = row["id"]
    print(f"PASS [discord.detect]: {row['app']} hwnd={hwnd} overlays_excluded={len(overlays)}")

    svc_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_dc_svc_"))
    ok = True
    try:
        svc = AssistantServices(svc_dir)
        svc.profile.update(volume=0)
        svc.pc.live = pc_live.LiveDesktop()

        # 1. Activate Discord via real PCControl (zero window picker)
        _wait_idle(600, 3.0)
        r_act = await svc.pc.run("Перейди в дискорд", svc, svc.thread_id, _noop_emit)
        act_ok = _reply_ok(r_act)
        print(f"{'PASS' if act_ok else 'FAIL'} [discord.activate]: ok={act_ok}")
        ok = ok and act_ok
        time.sleep(0.35)

        # 2. Verify non-black capture frame (no text printed)
        cancel = threading.Event()
        with driver.watch(cancel):
            image, _ = driver.capture(hwnd, cancel)
            non_black, mean, std = _is_non_black(image)
        print(
            f"{'PASS' if non_black else 'FAIL'} [discord.capture]: "
            f"size={image.size} mean={mean:.1f} std={std:.1f}"
        )
        ok = ok and non_black

        # 3. Read Discord via real PCControl + WinRT OCR (length ONLY, NEVER print text)
        r_look = await svc.pc.run("В дискорде посмотри", svc, svc.thread_id, _noop_emit)
        look_ok = _reply_ok(r_look) and len(r_look.strip()) > 0
        print(
            f"{'PASS' if look_ok else 'FAIL'} [discord.look_ocr]: "
            f"reply_len={len(r_look)}"
        )
        ok = ok and look_ok

        # 4. Non-destructive Quick Switcher via real PCControl: Ctrl+K -> Escape
        r_qs = await svc.pc.run("Открой быстрый переход", svc, svc.thread_id, _noop_emit)
        time.sleep(0.25)
        r_esc = await svc.pc.run("Нажми Escape", svc, svc.thread_id, _noop_emit)
        time.sleep(0.15)
        still_alive = bool(driver.windows(only=hwnd))
        qs_ok = _reply_ok(r_qs) and _reply_ok(r_esc) and still_alive
        print(f"{'PASS' if qs_ok else 'FAIL'} [discord.quick_switcher_cancel]: ok={qs_ok}")
        ok = ok and qs_ok

        # 5. Non-destructive scroll down & back up via real PCControl
        r_down = await svc.pc.run("Прокрути вниз", svc, svc.thread_id, _noop_emit)
        time.sleep(0.15)
        r_up = await svc.pc.run("Прокрути вверх", svc, svc.thread_id, _noop_emit)
        scroll_ok = _reply_ok(r_down) and _reply_ok(r_up)
        print(f"{'PASS' if scroll_ok else 'FAIL'} [discord.scroll]: ok={scroll_ok}")
        ok = ok and scroll_ok

        # 6. Hands-free voice turn (no wake word) activating Discord via Pipeline
        from astra_assistant.app.pipeline import Pipeline

        class _QuietCoreDC:
            def capture_running(self):
                return True

            def publish(self, _payload):
                pass

            def write_pcm(self, _epoch, _block, _rate):
                return True

            def cancel_playback(self, _epoch):
                pass

        class _SilentTTSDC:
            async def synthesize_stream(self, _clause, _mood, _voice):
                if False:
                    yield None

        class _NoMemDC:
            async def search(self, *_a, **_kw):
                return []

        svc.pc.live.hands_free = True
        pipe_dc = Pipeline(_QuietCoreDC(), None, _SilentTTSDC(), svc, _NoMemDC(), services=svc)
        t_dc = await pipe_dc.run("hf_dc_open", 1, text="Открой дискорд", recognized_ms=10, voice="xenia")
        hf_dc_ok = t_dc.status in {"ok", "text_only"} and driver.foreground() == hwnd
        print(f"{'PASS' if hf_dc_ok else 'FAIL'} [discord.hands_free_voice_pipeline]: status={t_dc.status} focused={driver.foreground() == hwnd}")
        ok = ok and hf_dc_ok
    finally:
        shutil.rmtree(svc_dir, ignore_errors=True)
    return ok


async def _run_chat_vs_pc_smoke() -> bool:
    svc_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_chat_svc_"))
    try:
        svc = AssistantServices(svc_dir)
        svc.profile.update(volume=0)
        svc.pc.live = pc_live.LiveDesktop()
        svc.pc.live.hands_free = True
        driver = WindowsDesktop()
        before_ids = {r["id"] for r in driver.windows()}
        chat_q1 = svc.pc_query("Сколько будет 17 умножить на 23?")
        chat_q2 = svc.pc_query("Что такое чёрная дыра?")
        chat_q3 = svc.pc_query("Расскажи анекдот")
        pc_q1 = svc.pc_query("Открой браузер")
        pc_q2 = svc.pc_query("В открытом калькуляторе вычисли 17 умножить на 23")
        after_ids = {r["id"] for r in driver.windows()}
        chat_ok = chat_q1 is None and chat_q2 is None and chat_q3 is None and before_ids == after_ids
        pc_ok = pc_q1 is not None and pc_q2 is not None
        ok = chat_ok and pc_ok
        print(
            f"{'PASS' if ok else 'FAIL'} [chat_vs_pc]: "
            f"ordinary_questions_stay_in_chat={chat_ok} explicit_pc_routed={pc_ok}"
        )
        return ok
    finally:
        shutil.rmtree(svc_dir, ignore_errors=True)


async def _run_steam_smoke() -> bool:
    exe = pc_apps.find_app_executable("steam")
    games = pc_apps.find_steam_games()
    print(f"{'PASS' if exe else 'SKIP'} [steam.exe]: found={bool(exe)}")
    print(f"PASS [steam.games]: count={len(games)}")
    ok = True
    if games:
        sample = games[0]["name"]
        hit, cands = pc_apps.match_steam_game(sample, games)
        match_ok = hit is not None and hit["appid"] == games[0]["appid"]
        print(f"{'PASS' if match_ok else 'FAIL'} [steam.match]: matched={match_ok} candidates={len(cands)}")
        ok = ok and match_ok
    svc_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_steam_svc_"))
    try:
        svc = AssistantServices(svc_dir)
        svc.profile.update(volume=0)
        svc.pc.live = pc_live.LiveDesktop()
        driver = WindowsDesktop()
        steam_rows = pc_live.candidates(driver.windows(), "steam")
        if steam_rows:
            r_act = await svc.pc.run("Перейди в стим", svc, svc.thread_id, _noop_emit)
            act_ok = _reply_ok(r_act)
            print(f"{'PASS' if act_ok else 'FAIL'} [steam.activate]: reply={r_act!r}")
            ok = ok and act_ok
        r_missing = await svc.pc.run(
            "В стиме запусти НесуществующаяИграТест99999",
            svc, svc.thread_id, _noop_emit,
        )
        refuse_ok = "не найдена" in r_missing.casefold() or "не установлена" in r_missing.casefold()
        print(f"{'PASS' if refuse_ok else 'FAIL'} [steam.refuse_uninstalled]: reply={r_missing!r}")
        ok = ok and refuse_ok
    finally:
        shutil.rmtree(svc_dir, ignore_errors=True)
    return ok


async def _run_notepad_smoke() -> bool:
    driver = WindowsDesktop()
    svc_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_np_svc_"))
    opened_by_us = False
    before_ids = {r["id"] for r in pc_live.candidates(driver.windows(), "блокнот")}
    try:
        svc = AssistantServices(svc_dir)
        svc.profile.update(volume=0)
        svc.pc.live = pc_live.LiveDesktop()
        if not before_ids:
            _wait_idle(600, 3.0)
            r_open = await svc.pc.run("Открой Блокнот", svc, svc.thread_id, _noop_emit)
            opened_by_us = True
            found = _find_window(driver, lambda r: bool(pc_live.candidates([r], "блокнот")), timeout=10.0)
            open_ok = _reply_ok(r_open) and found is not None
            print(f"{'PASS' if open_ok else 'FAIL'} [notepad.open]: reply={r_open!r} found={found is not None}")
            if not open_ok:
                return False
            time.sleep(0.4)
        r_tab = await svc.pc.run(
            "Открой в Блокноте новую пустую вкладку, не меняя существующие",
            svc, svc.thread_id, _noop_emit,
        )
        ok = _reply_ok(r_tab) and "вкладк" in r_tab.casefold()
        print(f"{'PASS' if ok else 'FAIL'} [notepad.new_empty_tab]: reply={r_tab!r}")
        return ok
    finally:
        if opened_by_us:
            for r in pc_live.candidates(driver.windows(), "блокнот"):
                if r["id"] not in before_ids:
                    try:
                        driver.windows(only=r["id"])
                        driver.close_window(r["id"], threading.Event())
                    except Exception:
                        pass
        shutil.rmtree(svc_dir, ignore_errors=True)


async def _run_calculator_smoke() -> bool:
    svc_dir = Path(tempfile.mkdtemp(prefix="astra_skydive_calc_svc_"))
    driver = WindowsDesktop()
    try:
        svc = AssistantServices(svc_dir)
        svc.profile.update(volume=0)
        svc.pc.live = pc_live.LiveDesktop()
        _wait_idle(600, 3.0)
        r_open = await svc.pc.run("Открой калькулятор", svc, svc.thread_id, _noop_emit)
        found = (_find_window(driver, lambda r: bool(pc_live.candidates([r], "калькулятор")), timeout=15.0)
                 if _reply_ok(r_open) else None)
        open_ok = _reply_ok(r_open) and found is not None
        print(f"{'PASS' if open_ok else 'FAIL'} [calculator.open]: reply={r_open!r} found={found is not None}")
        if not open_ok:
            return False
        time.sleep(0.5)
        r_calc = await svc.pc.run(
            "В открытом калькуляторе вычисли 17 умножить на 23",
            svc, svc.thread_id, _noop_emit,
        )
        calc_ok = _reply_ok(r_calc) and "391" in r_calc
        print(f"{'PASS' if calc_ok else 'FAIL'} [calculator.compute_17x23]: reply={r_calc!r}")
        time.sleep(0.3)
        r_close = await svc.pc.run("Закрой калькулятор", svc, svc.thread_id, _noop_emit)
        time.sleep(0.4)
        remaining = pc_live.candidates(driver.windows(), "калькулятор")
        close_ok = _reply_ok(r_close) and not remaining
        print(f"{'PASS' if close_ok else 'FAIL'} [calculator.close]: reply={r_close!r} closed={not remaining}")
        return open_ok and calc_ok and close_ok
    finally:
        shutil.rmtree(svc_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Skydive Browser, Discord, Steam, Notepad & Calculator smoke test")
    parser.add_argument("--chat-vs-pc", action="store_true", help="Verify ordinary chat questions vs explicit PC actions")
    parser.add_argument("--browser", action="store_true", help="Run isolated local browser mock test")
    parser.add_argument("--discord", action="store_true", help="Run non-destructive live Discord check")
    parser.add_argument("--steam", action="store_true", help="Run read-only Steam library discovery and safe refusal check")
    parser.add_argument("--notepad", action="store_true", help="Run safe Notepad open + new-empty-tab check")
    parser.add_argument("--calculator", action="store_true", help="Run live Calculator open -> 17*23=391 -> close check")
    args = parser.parse_args()
    if not any((args.chat_vs_pc, args.browser, args.discord, args.steam, args.notepad, args.calculator)):
        parser.error("Specify at least one mode flag")

    ok = True
    if args.chat_vs_pc:
        ok = asyncio.run(_run_chat_vs_pc_smoke()) and ok
    if args.browser:
        ok = asyncio.run(_run_browser_smoke()) and ok
    if args.discord:
        ok = asyncio.run(_run_discord_smoke()) and ok
    if args.steam:
        ok = asyncio.run(_run_steam_smoke()) and ok
    if args.notepad:
        ok = asyncio.run(_run_notepad_smoke()) and ok
    if args.calculator:
        ok = asyncio.run(_run_calculator_smoke()) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
