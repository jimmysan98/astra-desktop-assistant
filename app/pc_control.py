"""One interruptible PC request, bound locally to its application(s)."""
from __future__ import annotations

import ast
import asyncio
import base64
from collections import Counter, deque
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
import inspect
import operator
import os
from pathlib import Path
import re
import subprocess
import threading
from time import monotonic
import uuid

from .attachments import Attachment, prepare_ocr, screen_summary
from .cloud_ai import pc_connections, pc_uses_ocr
from .pc_commands import (ControlError, describe, independent_action, inspection, label_target, look_request,
                          parse_action, parse_series, pointer_target, split_request, to_pixels)
from .desktop_intents import desktop_command
from . import pc_vision as vision
from . import pc_live as live
from .pc_messages import Conversation, parse_message
from .pc_windows import WindowsDesktop
from .voice_access import offline

HELP = ("Попробуйте «ПК, окна», «открой Блокнот», «снимок окна», "
        "«в окне Блокнот напечатай Привет», «кликни 120 80», «нажми Ctrl+F» или «кликни по надписи Печать». "
        "Скажите «Что видишь на экране?», «Посмотри» или «Переведи выделенный текст на английский». "
        "Для чата — «Напиши сообщение: Привет», «Отправь черновик» или «Удали сообщение “Привет”». "
        "Серия действий — «Серия: ЛКМ 120 80; нажми Ctrl+A; напечатай “Привет”». "
        "Для нескольких окон — «ПК, задача: перенеси заголовок из браузера в Блокнот». "
        "Можно сразу сказать «Открой Блокнот и напечатай Привет» или «Покажи, где кнопка Поиск». "
        "Если не назвать приложение, Астра работает в активном окне. "
        "Голосом начните с имени ассистента. Для остановки нажмите Esc.")
STOPPED = "Остановлено. Управление у вас."
_REVIEW_SECONDS = 60
_MAX_WINDOWS = 8
_TASK_SECONDS = 600
_CLARIFICATION_SECONDS = 90
_LAUNCH_TIMEOUT = 15.0
_IN_APP_OPEN_RE = re.compile(
    r"^открой\s+(?:(?:нов\w+|пуст\w+|текущ\w+|последн\w+|закрыт\w+|эту|этот|это|другую|другой|"
    r"перв\w+|втор\w+|треть\w+|следующ\w+|предыдущ\w+|все|свою|мою)\s+){0,3}"
    r"(?:меню|вкладк\w*|список|выпадающий\s+список|настройк\w*|параметр\w*|панел\w*|раздел\w*|"
    r"поиск|поле\s+поиска|файл\w*|документ\w*|библиотек\w*|канал\w*|сервер\w*|чат\w*|ссылк\w*|"
    r"страниц\w*|окн\w*|истори\w*|закладк\w*|загрузк\w*|диалог\w*|профил\w*|боков\w+)\b",
    re.I,
)
_ORDINAL_CHOICES = {
    "1": 0, "первое": 0, "первую": 0, "первый": 0, "один": 0, "первого": 0,
    "2": 1, "второе": 1, "вторую": 1, "второй": 1, "два": 1, "второго": 1,
    "3": 2, "третье": 2, "третью": 2, "третий": 2, "три": 2, "третьего": 2,
    "4": 3, "четвертое": 3, "четвертую": 3, "четвертый": 3, "четыре": 3,
    "5": 4, "пятое": 4, "пятую": 4, "пятый": 4, "пять": 4,
    "6": 5, "шестое": 5, "шестую": 5, "шестой": 5, "шесть": 5,
    "7": 6, "седьмое": 6, "седьмую": 6, "седьмой": 6, "семь": 6,
    "8": 7, "восьмое": 7, "восьмую": 7, "восьмой": 7, "восемь": 7,
}


@dataclass(frozen=True)
class _Clarification:
    expires_at: float
    thread_id: str
    kind: str  # "switch" | "activate" | "close" | "steam_launch" | "target"
    original_query: str
    candidates: tuple[dict, ...]
    confirm: bool = False


@dataclass
class _TaskContext:
    goal: str = ""
    target_app: str = ""
    state: str = "idle"
    step: int = 0
    last_result: str = ""
    paused_goal: str = ""
    paused_thread_id: str = ""
    queue: deque = field(default_factory=lambda: deque(maxlen=8))


@dataclass(frozen=True)
class _Review:
    token: str
    decision: asyncio.Future
    count: int
    jpeg: bytes | None
    task_count: int
    input_choice: bool
    live_cloud: bool


class _Stop(threading.Event):
    """The input hook can wake a pending model call without polling."""
    def __init__(self, loop):
        super().__init__()
        self.wake = asyncio.Event()
        self.loop = loop
        self.message = STOPPED
        self.independent = False
        self.live = None
        self.background = False
        self.verified_input = False
        self.allow_title_change = False
        self._highlight_box = None

    def expire(self):
        if not self.is_set():
            self.message = "Время автоматической задачи истекло. Управление у вас."
            self.set()

    def status(self, message):
        return "Фоновый ввод · " + message if self.independent else message

    def set(self):
        if not self.is_set():
            super().set()
            with suppress(RuntimeError):  # loop already shut down
                self.loop.call_soon_threadsafe(self.wake.set)


def _label(window):
    return f"{window['app']} — {window['title']}"


def _labels(rows):
    # Distinguish identical titles locally, including windows of the same process.
    labels = [_label(row) for row in rows]
    counts = Counter(labels)
    for i, (row, label) in enumerate(zip(rows, labels)):
        if counts[label] > 1:
            owner = f"PID {row['pid']} · " if row.get("pid") else ""
            labels[i] = f"{owner}окно {row['id']} · {label}"
    return labels


def _norm_title_text(text: str) -> str:
    cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text or "")
    cleaned = re.sub(r"[\u2010-\u2015\u2212]+", "-", cleaned)
    return " ".join(cleaned.casefold().replace("ё", "е").split())


def _normalize_window_query(target: str) -> str:
    mod = _pc_apps()
    if mod is not None and hasattr(mod, "normalize_window_query"):
        try:
            target = mod.normalize_window_query(target)
        except Exception:
            pass
    cleaned = _norm_title_text(target).strip(' .!?«»"“”')
    cleaned = re.sub(
        r"^(?:уже\s+)?(?:открыт(?:ое|ый|ая|ые)\s+)?(?:окно|приложение|программу|вкладку)\s+",
        "",
        cleaned,
        flags=re.I,
    ).strip()
    return cleaned


def _matches(rows, target):
    name = _normalize_window_query(target)
    if not name:
        return []
    aliases = {"блокнот": "notepad", "блокнота": "notepad", "блокноте": "notepad",
               "калькулятор": "calculatorapp", "калькулятора": "calculatorapp", "калькуляторе": "calculatorapp",
               "пейнт": "mspaint", "paint": "mspaint", "проводник": "explorer", "проводника": "explorer",
               "проводнике": "explorer", "телеграм": "telegram", "телеграма": "telegram",
               "телеграмм": "telegram", "дискорд": "discord", "дискорда": "discord",
               "ватсап": "whatsapp", "вотсап": "whatsapp", "вайбер": "viber",
               "хром": "chrome", "chrome": "chrome", "google chrome": "chrome",
               "эдж": "msedge", "edge": "msedge", "microsoft edge": "msedge",
               "фаерфокс": "firefox", "файрфокс": "firefox", "firefox": "firefox",
               "стим": "steam", "steam": "steam"}
    exact = [row for row in rows if name == _norm_title_text(row["title"])
             or aliases.get(name, name).removesuffix(".exe") == row["app"].casefold().removesuffix(".exe")]
    if not exact and name in {"браузер", "браузера", "браузере"}:
        exact = [row for row in rows if row["app"].casefold() in {
            "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "browser.exe", "opera.exe", "vivaldi.exe"}]
    return exact or [row for row in rows if name in _norm_title_text(row["title"])]


def _window_candidates(rows, target):
    norm_target = _normalize_window_query(target)
    found = live.candidates(rows, norm_target) if norm_target else []
    return found or _matches(rows, norm_target or target)


def _eval_safe_arithmetic(expr: str) -> str | None:
    """Safely evaluate basic ASCII arithmetic (only to sanity-check Calculator display)."""
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.UAdd: operator.pos,
        ast.USub: operator.neg,
    }
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError:
        return None

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
            return ops[type(node.op)](visit(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in (ast.Add, ast.Sub, ast.Mult, ast.Div):
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Div) and right == 0:
                raise ZeroDivisionError
            return ops[type(node.op)](left, right)
        raise ValueError

    try:
        value = visit(tree)
    except Exception:
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


def _norm_number_display(text: str) -> str:
    cleaned = re.sub(r"[\s\u00a0\u202f]+", "", (text or "").strip())
    return cleaned.replace(",", ".").replace("−", "-")


def _resolve_clarification_choice(clarification: _Clarification, line: str) -> dict | None:
    text = _norm_title_text(line).strip(" .!?«»\"“”№#")
    if not text:
        return None
    candidates = clarification.candidates
    stripped_num = re.sub(r"^(?:окно|вариант|номер|игра|пункт)\s+", "", text)
    if stripped_num in _ORDINAL_CHOICES:
        idx = _ORDINAL_CHOICES[stripped_num]
        if 0 <= idx < len(candidates):
            return candidates[idx]
        return None
    if stripped_num.isdigit():
        idx = int(stripped_num) - 1
        if 0 <= idx < len(candidates):
            return candidates[idx]
        return None
    label_key = "name" if clarification.kind == "steam_launch" else "title"
    exact = [c for c in candidates if _norm_title_text(c.get(label_key, "")) == text]
    if len(exact) == 1:
        return exact[0]
    sub = [c for c in candidates if text in _norm_title_text(c.get(label_key, ""))]
    if len(sub) == 1:
        return sub[0]
    return None


def _format_clarification_list(candidates, *, key="title", limit=6) -> str:
    items = [f"{i}. {c.get(key, '')[:80]}" for i, c in enumerate(candidates[:limit], 1)]
    return " ".join(items)


def _pc_apps():
    try:
        from . import pc_apps
        return pc_apps
    except ImportError:
        return None


_EXEC_TLDS = frozenset({
    "exe", "bat", "cmd", "msi", "ps1", "vbs", "wsf", "scr",
    "dll", "cpl", "msc", "lnk", "reg", "sys", "hta", "pif",
})


def _parse_app_plan(query, *, target=None, active_app=None):
    mod = _pc_apps()
    if mod is None or not hasattr(mod, "parse_app_plan"):
        return None
    try:
        plan = mod.parse_app_plan(query, target=target, active_app=active_app)
    except TypeError:
        try:
            plan = mod.parse_app_plan(query)
        except Exception:
            return None
    if plan is not None and plan.kind == "url" and plan.url:
        # Never confuse local executable names (e.g. cmd.exe, calc.exe) with web domains.
        host = plan.url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].casefold()
        ext = host.rsplit(".", 1)[-1] if "." in host else ""
        if ext in _EXEC_TLDS and not re.search(r"https?://", query, re.I):
            return None
    return plan


def _is_dynamic_title_app(exe: str) -> bool:
    name = (exe or "").casefold()
    mod = _pc_apps()
    if mod is not None:
        if hasattr(mod, "is_browser_exe") and mod.is_browser_exe(name):
            return True
        if hasattr(mod, "is_discord_exe") and mod.is_discord_exe(name):
            return True
    return name in {
        "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
        "browser.exe", "opera.exe", "vivaldi.exe", "discord.exe",
    }


def _find_app_executable(app_name: str):
    mod = _pc_apps()
    if mod is not None:
        if hasattr(mod, "find_app_executable"):
            found = mod.find_app_executable(app_name)
            if found:
                return found
        if hasattr(mod, "find_installed_app"):
            return mod.find_installed_app(app_name)
    return None


def _launch_executable(exe):
    if isinstance(exe, (list, tuple)) and exe:
        first = Path(exe[0])
        if not first.is_file():
            raise ControlError("Файл приложения не найден.")
        try:
            subprocess.Popen([str(x) for x in exe], shell=False)
        except OSError:
            raise ControlError("Не удалось запустить приложение.") from None
        return
    if isinstance(exe, (str, os.PathLike)):
        path = Path(exe)
        if not path.is_file():
            raise ControlError("Файл приложения не найден.")
        try:
            os.startfile(str(path))
        except OSError:
            raise ControlError("Не удалось запустить приложение.") from None
        return
    raise ControlError("Не удалось найти установленное приложение.")


def _point_with_box(driver, hwnd, point, cancel, box=None, label=""):
    kwargs = {}
    if box is not None or label:
        try:
            params = inspect.signature(driver.point).parameters
            has_var = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            if box is not None and ("box" in params or has_var):
                kwargs["box"] = box
            if label and ("label" in params or has_var):
                kwargs["label"] = label
        except (TypeError, ValueError):
            pass
    return driver.point(hwnd, point, cancel, **kwargs)


def _validate_session(services, thread_id, provider, model, cancel):
    if (cancel.is_set() or offline() or services.thread_id != thread_id
            or (provider, model) != (services.profile["provider"], services.profile["model"])):
        raise InterruptedError


async def _after_input(driver, frame, action):
    """Give queued input a couple of display frames, then verify the repaint."""
    timeout = getattr(driver, "repaint_timeout", 0)
    if action.get("keys") == ["ctrl", "f"] or action["action"] == "right_click":
        # Menus and Find can replace the focused field in a second paint.
        await asyncio.sleep(.15)
        return None
    if not timeout:
        # Drivers without asynchronous painting need one ordinary observation.
        await asyncio.sleep(.065)
        return None
    deadline = monotonic() + timeout
    await asyncio.sleep(.035)
    return frame.image, deadline


def _check_progress(recent, action, frame, slot):
    """Allow deliberate navigation. Bound attempts against an unchanged view."""
    scene = hash(frame.jpeg) if frame.jpeg else hash(str(frame.words))
    kind = action["action"]
    # Notes don't turn an endless A→B→A cycle into progress.
    operation = {k: v for k, v in action.items() if k != "note"}
    key = (slot, operation, scene, frame.field)
    limit = 2 if kind in {"scroll", "key", "switch"} else 1
    if kind == "wait":
        limit = 3
    if recent.count(key) >= limit:
        raise ControlError("Модель предложила повторить действие без видимого прогресса. Управление у вас.")
    recent.append(key)


class PCControl:
    def __init__(self):
        self.driver_factory = WindowsDesktop
        self.show_review = None
        self.live = None
        self._lock = threading.Lock()
        self._stop = None
        self._pending = None
        self._native = None
        self._clarification = None
        self._context = _TaskContext()

    @property
    def active(self):
        with self._lock:
            return self._stop is not None and not self._stop.is_set()

    def task_context(self) -> dict:
        with self._lock:
            ctx = self._context
            return {
                "goal": ctx.goal,
                "target_app": ctx.target_app,
                "state": ctx.state,
                "step": ctx.step,
                "last_result": ctx.last_result,
                "paused_goal": ctx.paused_goal,
                "queued": len(ctx.queue),
            }

    def enqueue_task(self, query: str) -> bool:
        if not isinstance(query, str) or not query.strip():
            return False
        with self._lock:
            if len(self._context.queue) >= 8:
                return False
            self._context.queue.append(query.strip())
            return True

    def has_pending_clarification(self, thread_id: str) -> bool:
        with self._lock:
            cl = self._clarification
            if cl is None:
                return False
            if monotonic() >= cl.expires_at or cl.thread_id != thread_id:
                self._clarification = None
                return False
            return True

    def matches_clarification(self, thread_id: str, line: str) -> bool:
        with self._lock:
            cl = self._clarification
            if cl is None:
                return False
            if monotonic() >= cl.expires_at or cl.thread_id != thread_id:
                self._clarification = None
                return False
            return _resolve_clarification_choice(cl, line) is not None

    def _set_clarification(self, thread_id: str, kind: str, original_query: str,
                           candidates, *, confirm: bool = False):
        with self._lock:
            self._clarification = _Clarification(
                expires_at=monotonic() + _CLARIFICATION_SECONDS,
                thread_id=thread_id,
                kind=kind,
                original_query=original_query,
                candidates=tuple(dict(c) for c in candidates),
                confirm=confirm,
            )
            self._context.state = "waiting_clarification"

    def _pop_matching_clarification(self, thread_id: str, line: str):
        with self._lock:
            cl = self._clarification
            if cl is None:
                return None, None
            if monotonic() >= cl.expires_at or cl.thread_id != thread_id:
                self._clarification = None
                return None, None
            choice = _resolve_clarification_choice(cl, line)
            if choice is None:
                return None, None
            self._clarification = None
            return cl, choice

    def pause(self) -> bool:
        with self._lock:
            ctx = self._context
            target = ctx.goal or ctx.paused_goal
            if self._stop is None and not target:
                return False
            if target:
                ctx.paused_goal = target
            ctx.state = "paused"
            if self._stop is not None:
                self._stop.message = "Задача поставлена на паузу. Скажите «продолжи задачу», чтобы возобновить."
                self._stop.set()
                self._pending = None
            return True

    async def _invoke(self, fn, *args, **kwargs):
        # The next task must wait for any pending key/button release. Keep only
        # a completion signal on the controller, never the result (possibly a
        # screenshot) or an exception with the worker's local variables.
        loop = asyncio.get_running_loop()
        finished = loop.create_future()
        call = loop.run_in_executor(None, partial(fn, *args, **kwargs))
        with self._lock:
            self._native = finished

        def release(done):
            if not done.cancelled():
                done.exception()  # The awaiting turn may have already been stopped.
            if not finished.done():
                finished.set_result(None)

        call.add_done_callback(release)
        try:
            return await asyncio.shield(call)
        finally:
            # A retained cancellation traceback must not keep the worker result.
            del call

    def stop(self):
        from .pc_cursor import clear_annotations
        clear_annotations()
        with self._lock:
            self._clarification = None
            self._context.queue.clear()
            self._context.paused_goal = ""
            self._context.state = "idle"
            if self._stop is None:
                return False
            self._stop.set()
            self._pending = None
            return True

    def preview(self, token):
        with self._lock:
            pending = self._pending
            if not pending or pending.token != token or not pending.jpeg:
                return None
            return base64.b64encode(pending.jpeg).decode("ascii")

    def resolve(self, token, index, independent=False):
        """The dashboard can only choose a server-side option, never supply an action."""
        return self._resolve(token, index, automatic=False, independent=independent)

    def remember_model(self, token):
        """Only the pending disclosure for this task can grant repeated cloud use."""
        return self._resolve(token, 0, automatic=False, independent=False, remember=True)

    def start_task(self, token, indices, independent=False):
        if type(indices) is not list or not 1 <= len(indices) <= _MAX_WINDOWS:
            return False
        return self._resolve(token, tuple(indices), automatic=True, independent=independent)

    def _resolve(self, token, index, *, automatic, independent, remember=False):
        with self._lock:
            pending = self._pending
            if not pending or pending.token != token or self._stop.is_set() or pending.decision.done():
                return False
            if type(independent) is not bool or (independent and not pending.input_choice):
                return False
            if remember and not pending.live_cloud:
                return False
            future = pending.decision
            if automatic:
                if (any(type(i) is not int or not 0 <= i < pending.task_count for i in index)
                        or index[0] >= pending.count or len(set(index)) != len(index)):
                    return False
            elif index is not None and (type(index) is not int or not 0 <= index < pending.count):
                return False
            self._pending = None

        def settle():
            if not future.done():
                future.set_result((index, independent, remember))
        future.get_loop().call_soon_threadsafe(settle)
        return True

    async def _review(self, rows, emit, cancel, description, *, cloud="", frame=None, action=None, step=None,
                      task_rows=None, message_action=None, needs_ocr=False, input_driver=None, commands=(),
                      cloud_grant=None):
        token = uuid.uuid4().hex
        decision = asyncio.get_running_loop().create_future()
        choices = [dict(row) for row in rows]
        task_options = {"messageAction": message_action} if message_action else {}
        if cloud_grant:
            task_options["rememberModel"] = True
        if cancel.live:
            task_options["fixedTarget"] = True
        input_choice = callable(getattr(input_driver, "use_independent_input", None))
        if input_choice:
            task_options["inputChoice"] = True
            if not all(map(independent_action, commands)):
                task_options["requiresSystemInput"] = True
                input_choice = False
        elif cancel.independent:
            task_options["independent"] = True
        if task_rows is not None:
            primary = {row["id"] for row in rows}
            choices.extend(dict(row) for row in task_rows if row["id"] not in primary)
            task_options["automation"] = dict(additional=_labels(choices)[len(rows):], maxWindows=_MAX_WINDOWS,
                                              steps=vision.AUTO_STEPS, seconds=_TASK_SECONDS,
                                              guidedSteps=vision.MAX_STEPS)
        if frame and not frame.jpeg:
            frame.jpeg = await asyncio.to_thread(vision.encode_frame, frame.image)
        with self._lock:
            if cancel.is_set() or self._stop is not cancel:
                raise InterruptedError
            self._pending = _Review(token, decision, len(rows), frame.jpeg if frame else None,
                                    len(choices) if task_rows is not None else 0, input_choice, bool(cloud_grant))
        preload = None
        dismiss = None
        try:
            # Only the first-use disclosure for a fixed set of applications
            # fits in the floating panel. All other reviews keep their previews.
            if cloud_grant and cancel.live and cancel.live.offer_permission:
                dismiss = cancel.live.offer_permission(token, cloud, description)
            if dismiss is None and self.show_review:
                await asyncio.to_thread(self.show_review)
            if cancel.is_set():
                raise InterruptedError
            def point(prefix):
                if frame and prefix + "x" in action:
                    return [(action[prefix + "x"] + .5) / frame.size[0],
                            (action[prefix + "y"] + .5) / frame.size[1]]
                return None

            if dismiss:
                emit("pc.status", message="Разрешить доступ к приложению?")
            else:
                emit("pc.review", token=token, windows=_labels(choices)[:len(rows)], **task_options,
                     description=description, cloud=cloud, preview=bool(frame), point=point(""),
                     destination=point("to_"), step=step, limit=vision.MAX_STEPS if step else None)
            if needs_ocr:
                # Overlap the one-off Windows import with window selection.
                # This contains no window handles, frames or profile data.
                loop = asyncio.get_running_loop()
                preload = loop.call_later(.05, loop.run_in_executor, None, prepare_ocr)
            index, independent, remember = await asyncio.wait_for(decision, _REVIEW_SECONDS)
            if index is None or cancel.is_set():
                raise InterruptedError
            if cancel.live and not cloud_grant:
                cancel.verified_input = True
            if remember:
                services, thread_id, provider, model = cloud_grant
                with services.lock:
                    _validate_session(services, thread_id, provider, model, cancel)
                    services.save(pc_cloud=True)
            if independent:
                ids = tuple(choices[i]["id"] for i in (index if isinstance(index, tuple) else (index,)))
                input_driver.use_independent_input(ids)
                cancel.independent = True
                emit("pc.status", message="Своя мышь и клавиатура Астры · Esc — остановить.")
            if isinstance(index, tuple):
                return tuple(choices[i] for i in index)
            return choices[index]
        except TimeoutError:
            raise ControlError("Время подтверждения истекло. Управление у вас.") from None
        finally:
            if preload is not None:
                preload.cancel()
            with self._lock:
                if self._pending and self._pending.token == token:
                    self._pending = None
            if dismiss:
                dismiss()

    def _status_reply(self) -> str:
        ctx = self.task_context()
        state_labels = {
            "idle": "Сейчас нет активной задачи.",
            "running": f"Выполняю: «{ctx['goal']}»." if ctx["goal"] else "Выполняю задачу.",
            "paused": f"На паузе: «{ctx['paused_goal'] or ctx['goal']}». Скажите «продолжи задачу».",
            "waiting_clarification": "Жду уточнения выбора окна или игры.",
            "waiting_confirmation": "Жду подтверждения действия.",
        }
        reply = state_labels.get(ctx["state"], "Готова к задаче.")
        if ctx["queued"]:
            reply += f" В очереди задач: {ctx['queued']}."
        return reply

    async def run(self, query, services, thread_id, emit, *, microphone=False, pc_cancelled=None):
        if not query or query.casefold() in {"помощь", "команды", "что ты умеешь"}:
            return HELP
        if query.casefold().strip(" .!?") in {"стоп", "отмена", "остановись", "останови управление"}:
            self.stop()
            return STOPPED
        immediate = _parse_app_plan(query)
        if immediate is not None:
            if immediate.kind == "annotate_clear":
                from .pc_cursor import clear_annotations
                clear_annotations()
                return immediate.summary or "Убрала пометки с экрана."
            if immediate.kind == "status":
                return self._status_reply()
            if immediate.kind == "pause":
                if self.pause():
                    return "Задача поставлена на паузу. Скажите «продолжи задачу», чтобы возобновить."
                return "Сейчас нет активной задачи."
            if immediate.kind == "resume":
                with self._lock:
                    paused = self._context.paused_goal
                    same_thread = not self._context.paused_thread_id or self._context.paused_thread_id == thread_id
                    if not paused or not same_thread:
                        return "Нет задачи на паузе."
                    self._context.paused_goal = ""
                    self._context.state = "idle"
                query = paused
        cancel = _Stop(asyncio.get_running_loop())
        if self.live and services.pc_mode != "review":
            cancel.live = self.live
            cancel.background = services.pc_mode == "background"
        with self._lock:
            if self._stop is not None or (self._native is not None and not self._native.done()):
                return "Предыдущая команда ПК ещё останавливается. Управление у вас."
            if services.thread_id != thread_id:
                raise asyncio.CancelledError
            # Stop can invalidate the turn after pipeline dispatch but before
            # we register its event. Recheck while stop() shares this lock.
            if pc_cancelled and pc_cancelled():
                return STOPPED
            self._stop = cancel
            self._context.goal = query
            self._context.state = "running"
            self._context.step = 0
            self._context.paused_thread_id = thread_id
        work = asyncio.create_task(self._execute(query, services, thread_id, emit, microphone, cancel))
        stopped = asyncio.create_task(cancel.wake.wait())
        result = STOPPED
        try:
            await asyncio.wait((work, stopped), return_when=asyncio.FIRST_COMPLETED)
            if cancel.is_set():
                result = cancel.message
                return result
            result = work.result()
            # Drain any explicitly queued follow-up PC tasks sequentially.
            while not cancel.is_set() and services.thread_id == thread_id:
                with self._lock:
                    if not self._context.queue or self._context.state == "waiting_clarification":
                        break
                    next_query = self._context.queue.popleft()
                    self._context.goal = next_query
                next_res = await self._execute(next_query, services, thread_id, emit, microphone, cancel)
                result = f"{result} {next_res}".strip() if result else next_res
            return result
        except InterruptedError:
            result = STOPPED
            return result
        except ControlError as exc:
            result = str(exc)
            return result
        except Exception:
            result = "Не удалось выполнить действие. Проверьте доступность окна. Управление у вас."
            return result
        finally:
            cancel.set()
            try:
                # A physical interruption and a worker exception may win the
                # same event-loop tick. Collect both outcomes even if done.
                for task in (work, stopped):
                    if not task.done() and not task.cancelling():
                        task.cancel()
                cleanup = asyncio.gather(work, stopped, return_exceptions=True)
                interrupted = False
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        interrupted = True
                if interrupted:
                    raise asyncio.CancelledError
            finally:
                with self._lock:
                    if self._stop is cancel:
                        self._stop = self._pending = None
                    self._context.last_result = (result or "")[:240]
                    if self._context.state == "running":
                        self._context.state = "idle"

    async def _launch_then_bind(self, driver, services, phrase, target, emit, cancel):
        """Wait for the requested program itself. Never type into whatever happens to open."""
        row = services._command_for(phrase)
        if not row or not row["enabled"]:
            raise ControlError("Команда запуска недоступна или отключена.")
        if row["action"] != "desktop" and not (row["action"] == "url" and live.app_name(target) == "браузер"):
            raise ControlError("Не удалось проверить приложение для составной команды.")
        launch = services.prepare_launch(row)
        if isinstance(launch, str):
            raise ControlError(launch)
        emit("pc.status", completed=0, message=f"Открываю «{target}» · Esc — остановить.")
        with driver.watch(cancel):
            before = {r["id"]: r for r in await self._invoke(driver.windows)}
            result = await self._invoke(services.finish_launch, launch, cancel)
            if result != "Готово.":
                raise ControlError(result)
            deadline = monotonic() + _LAUNCH_TIMEOUT
            previous = None
            while monotonic() < deadline:
                if cancel.is_set():
                    raise InterruptedError
                active = driver.foreground()
                rows = await self._invoke(driver.windows, only=active) if active else []
                match = next(iter(live.candidates(rows, target)), None)
                # A pending launch must never turn into typing in the old document.
                if match and (live.app_name(target) != "блокнот" or before.get(active) != match):
                    if match == previous:
                        return active
                    previous = match
                else:
                    previous = None
                await asyncio.sleep(.075)
        raise ControlError("Запуск запрошен, но новое окно не удалось проверить. Повторите только действие.")

    @staticmethod
    def _background(driver, rows, commands, cancel):
        if not cancel.background or cancel.independent:
            return
        if not all(map(independent_action, commands)):
            raise ControlError("Этой команде нужен системный ввод. Выберите «Сразу» на панели Астры.")
        if driver.foreground() in {row["id"] for row in rows}:
            raise ControlError("Фоновый ввод работает в другом окне. Для активного окна выберите «Сразу».")
        driver.use_independent_input(tuple(row["id"] for row in rows))
        cancel.independent = True

    async def _local_target(self, driver, rows, emit, cancel, description, *, commands=(), needs_ocr=False):
        if not cancel.live:
            return await self._review(rows, emit, cancel, description, needs_ocr=needs_ocr,
                                      input_driver=driver if commands else None, commands=commands)
        chosen = rows[0]
        self._background(driver, (chosen,), commands, cancel)
        if live.confirm_input(commands, chosen):
            await self._review([chosen], emit, cancel, description, needs_ocr=needs_ocr)
        return chosen

    async def _close_chosen_window(self, driver, chosen, services, thread_id, emit, cancel, *, confirm=False, summary=""):
        if cancel.background:
            return "Для закрытия окна выберите «Сразу» на панели Астры."
        unsaved = chosen["title"].lstrip().startswith("*")
        if confirm or unsaved or not cancel.live:
            desc = (f"Закрыть окно «{chosen['title']}» (есть несохранённые изменения)?"
                    if unsaved else f"Закрыть окно «{chosen['title']}»?")
            await self._review([chosen], emit, cancel, desc)
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
        if not hasattr(driver, "close_window"):
            raise ControlError("Закрытие окна не поддерживается этим драйвером.")
        with driver.watch(cancel):
            outcome = await self._invoke(driver.close_window, chosen["id"], cancel, allow_unsaved=True)
        if outcome == "closed":
            return summary or f"Закрыла «{chosen['title']}»."
        if outcome in {"unsaved", "prompt"}:
            return "В окне есть несохранённые данные — подтвердите закрытие в диалоге."
        return "Запрос на закрытие отправлен, но окно осталось открытым. Проверьте приложение."

    async def _resolve_clarification(self, driver, cl, choice, services, thread_id, emit, cancel):
        if cl.kind == "steam_launch":
            appid = str(choice.get("appid", ""))
            name = choice.get("name", "")
            if not appid.isdigit():
                raise ControlError("Некорректный идентификатор игры Steam.")
            try:
                await self._invoke(os.startfile, f"steam://rungameid/{appid}")
            except OSError:
                raise ControlError("Не удалось запустить игру через Steam.") from None
            return f"Запускаю установленную игру «{name}» в Steam."
        rows = await self._invoke(driver.windows)
        chosen = next((r for r in rows if r["id"] == choice["id"]), None)
        if chosen is None:
            raise ControlError("Выбранное окно уже закрыто или изменилось. Повторите команду.")
        if cl.kind in {"switch", "activate"}:
            if cancel.background:
                return "Для переключения активного окна выберите «Сразу» на панели Астры."
            with driver.watch(cancel):
                await self._invoke(driver.focus, chosen["id"], cancel)
            return "Окно активировано."
        if cl.kind == "close":
            return await self._close_chosen_window(
                driver, chosen, services, thread_id, emit, cancel, confirm=cl.confirm
            )
        raise ControlError("Не удалось выполнить уточнение. Повторите исходную команду.")

    async def _execute(self, query, services, thread_id, emit, microphone, cancel):
        original_raw = query
        cl, choice = self._pop_matching_clarification(thread_id, original_raw)
        if cl is not None and choice is not None:
            driver = self.driver_factory()
            return await self._resolve_clarification(driver, cl, choice, services, thread_id, emit, cancel)
        launch_first = None
        if self.live:
            request = live.parse_request(query)
            target, query, task, launch_first = request.target, request.query, request.task, request.launch
        else:
            target, query, task = split_request(query)
        line = query.casefold().strip(" .!?")
        if not line:
            return HELP
        if re.match(r"^(?:не|ничего не|отмени|отмена|стоп)\b", query, re.I):
            return STOPPED
        if self.live and launch_first and query.endswith("?"):
            return "Не запускала приложение. Для запуска повторите команду без вопросительного знака."
        if microphone and re.fullmatch(r"нажми(?:те)? (?:клавишу )?(?:вот|интер)", line):
            return "Не расслышала клавишу. Для Enter скажите «Нажми клавишу Ввод»."
        driver = self.driver_factory()
        active = None
        active_rows = None
        if cancel.live:
            if hasattr(driver, "prepare_live"):
                active = await self._invoke(driver.prepare_live, cancel.live.foreground(), cancel)
            else:
                active = driver.foreground()

        async def get_active_rows():
            nonlocal active_rows
            if active_rows is None:
                active_rows = await self._invoke(driver.windows, only=active) if active else []
            return active_rows

        # Reuse the existing exact, user-authored launch registry. Never pass model text here.
        row = services._command_for(query) if not target else None
        if row and not row["enabled"]:
            return "Команда отключена."
        user_saved = bool(row and row is services.commands.get(
            " ".join(query.strip(" \r\n.!").casefold().replace("ё", "е").split())))
        if cancel.live and not user_saved and not query.endswith("?"):
            raw_plan = _parse_app_plan(original_raw)
            if raw_plan is not None and (
                (not launch_first and raw_plan.kind == "activate")
                or raw_plan.kind in {"discord_switch", "calculate", "steam_library", "steam_launch"}
            ):
                return await self._execute_app_plan(
                    driver, raw_plan, active, get_active_rows, services, thread_id, emit, cancel,
                    raw_query=original_raw,
                )
        browser_url = (row and row["action"] == "url"
                       and (desktop_command(query) or {}).get("target") == "браузер")
        if (not task or cancel.live) and row and (row["action"] in {"desktop", "app"} or browser_url):
            if cancel.background:
                return "Для запуска нужен системный ввод. Выберите «Сразу» на панели Астры."
            launch = services.prepare_launch(row)
            if isinstance(launch, str):
                return launch
            with driver.watch(cancel):
                return await self._invoke(services.finish_launch, launch, cancel)
        label = action = named_point = None
        message = parse_message(query, spoken=microphone)
        if cancel.background and (launch_first or message):
            return "Этой команде нужен системный ввод. Выберите «Сразу» на панели Астры."
        series = parse_series(query)
        if cancel.live and not (message or series):
            series = live.local_steps(query)
        follow = cancel.live.follow_hint(thread_id, query) if cancel.live else None
        guide = live.guide_label(query) if cancel.live else None
        if guide or follow:
            label = ("point", guide) if guide else ("click", follow[1])
        elif (not task or (cancel.live and not split_request(query)[2])) and not series and not message:
            label = label_target(query, offline=bool(cancel.live) or offline() or services.profile["provider"] == "none")
            if not label:
                action = parse_action(query)
                named_point = None if action else pointer_target(query)
        if (cancel.live and query.endswith("?") and not (guide or message or
                (action and action["action"] == "type"))):
            label = action = named_point = None
        if not (message or series or label or action or named_point or launch_first):
            active_app = None
            if cancel.live and active:
                cur_rows = await get_active_rows()
                if cur_rows:
                    active_app = cur_rows[0]["app"]
            app_plan = _parse_app_plan(query, target=target, active_app=active_app)
            if app_plan is not None and (not query.endswith("?") or app_plan.kind == "status"):
                return await self._execute_app_plan(
                    driver, app_plan, active, get_active_rows, services, thread_id, emit, cancel,
                    raw_query=original_raw,
                )
        if (not action and not series and re.match(r"^(?:запусти|открой)\s", query, re.I)
                and not _IN_APP_OPEN_RE.match(query)):
            return "Запуск доступен для встроенных программ и сохранённых команд приложений."
        cursor = None
        if named_point and named_point[1] == "cursor":
            cursor = await self._invoke(driver.pointer)
        if microphone and not target and not cancel.live and action and action["action"] == "scroll":
            # Bind to the foreground now. Avoid walking every process for a voice scroll.
            hwnd = driver.foreground()
            if hwnd and await self._invoke(self._scroll, driver, action, hwnd, cancel):
                return "Готово."
        if launch_first:
            active = await self._launch_then_bind(driver, services, launch_first, target, emit, cancel)
        listing = line in {"окна", "список окон", "покажи окна", "покажи список окон", "какие окна открыты"}
        switch = re.fullmatch(r"(?:переключись на|активируй окно|покажи окно) (.+)", line)
        if cancel.live:
            names = live.window_names(target, query, literal=bool(action or series or message or label or named_point))
            if follow and cancel.background and not target:
                # A background hint refers to the previously named application.
                # It must not turn into input in the user's foreground app.
                active = follow[0]["id"]
                active_rows = None
        if cursor:
            rows = await self._invoke(driver.windows, only=cursor[0])
            if len(rows) != 1 or rows[0]["id"] != cursor[0]:
                raise ControlError("Наведите курсор на доступное окно приложения и повторите команду.")
        elif cancel.live and not listing and not switch and names == [None]:
            # No need to query unrelated process names or document titles.
            rows = await get_active_rows()
            if not rows:
                raise ControlError("Нет активного приложения. Перейдите в нужное приложение или назовите его в команде.")
        else:
            rows = await self._invoke(driver.windows)
        if (cancel.live and not launch_first and target and live.app_name(target) == "блокнот"
                and (action or (series and series[0]) or {}).get("action") == "type" and not live.candidates(rows, target)):
            active = await self._launch_then_bind(driver, services, "открой блокнот", target, emit, cancel)
            rows = await self._invoke(driver.windows, only=active)
        if not rows:
            raise ControlError("Нет доступных окон. Откройте приложение и повторите запрос.")
        if not target and (not task or cancel.live) and listing:
            return "Открытые окна\n" + "\n".join(_labels(rows[:30]))
        if not target and (not task or cancel.live) and switch:
            if cancel.background:
                return "Для переключения активного окна выберите «Сразу» на панели Астры."
            matches = _window_candidates(rows, switch[1])
            if len(matches) == 0:
                raise ControlError("Не удалось однозначно выбрать окно. Скажите «ПК, окна» и уточните заголовок.")
            if len(matches) > 1:
                self._set_clarification(thread_id, "switch", original_raw, matches)
                listing_text = _format_clarification_list(matches)
                if cancel.live:
                    return f"Открыто несколько окон: {listing_text} Уточните название или номер."
                raise ControlError(
                    f"Не удалось однозначно выбрать окно: {listing_text} Уточните заголовок или номер."
                )
            with driver.watch(cancel):
                await self._invoke(driver.focus, matches[0]["id"], cancel)
            return "Окно активировано."
        all_rows = rows
        if cancel.live:
            rows = live.select_windows(rows, cursor[0] if cursor else active, names, limit=_MAX_WINDOWS)
            if follow and rows[0] != follow[0]:
                raise ControlError("Окно изменилось. Снова укажите название кнопки.")
            if launch_first and rows[0]["id"] != active:
                raise ControlError("Окно изменилось после запуска. Ввод отменён.")
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
            app = rows[0]["app"].removesuffix(".exe")
            emit("pc.status", completed=0, message=f"{app} · Esc — остановить.")
        elif target:
            rows = _matches(rows, target)
            if not rows:
                raise ControlError("Не нашла такое окно. Уточните заголовок командой «ПК, окна».")
        if message:
            chosen = rows[0] if cancel.live else await self._review(rows, emit, cancel,
                "Выберите окно с открытым чатом. Астра локально проверит поле и покажет действие перед запуском.",
                message_action="Проверить чат")
            if services.thread_id != thread_id or cancel.is_set():
                raise InterruptedError
            return await Conversation(self, driver, chosen["id"], message, cancel, emit,
                                      lambda: services.thread_id == thread_id).run(chosen, spoken=microphone)
        if series:
            return await self._series(driver, rows, series, services, thread_id, emit, cancel)
        if label:
            return await self._by_label(driver, rows, label, services, thread_id, emit, cancel)
        shot = (not task or cancel.live) and line in {"снимок окна", "сделай снимок окна", "скриншот", "скрин"}
        if action or shot or named_point:
            areas = {}
            # A centre is relative to the restored window. Only absolute
            # user points must remain bound to the pre-review rectangle.
            if cursor or (action and "x" in action and action["action"] != "scroll"):
                areas = await self._invoke(self._areas, driver, rows)
            if named_point:
                kind = named_point[0]
                if cursor:
                    area = areas.get(cursor[0])
                    if not area:
                        raise ControlError("Не удалось определить окно под курсором.")
                    x, y = cursor[1]
                    action = dict(action=kind, x=x - area[0], y=y - area[1])
                    to_pixels(action, area)  # Reject a point on the title bar before approval.
                    description = describe(action)
                else:
                    action = dict(action=kind)
                    description = describe(action, centre=True)
            else:
                description = "Снять окно в чат" if shot else describe(action)
            chosen = await self._local_target(driver, rows, emit, cancel, description,
                                              commands=(action,) if action else ())
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
            hwnd = chosen["id"]
            with driver.watch(cancel):
                await self._invoke(driver.focus, hwnd, cancel)
                if cancel.is_set() or services.thread_id != thread_id:
                    raise InterruptedError
                if shot:
                    frame = await self._invoke(vision.observe, driver, hwnd, cancel)
                    if cancel.is_set() or services.thread_id != thread_id:
                        raise InterruptedError
                    file = Attachment("Снимок окна.jpg", "", frame.jpeg)
                    emit("chat.screen", token=services.attachments.put(thread_id, file))
                    return "Снимок окна в чате. Он остался на компьютере."
                area = driver.area(hwnd)
                if areas and areas.get(hwnd) != area:
                    raise ControlError("Размер или положение окна изменились. Уточните координаты.")
                if cancel.is_set() or services.thread_id != thread_id:
                    raise InterruptedError
                if named_point and not cursor:
                    action = dict(action=kind, x=area[2] // 2, y=area[3] // 2)
                await self._invoke(driver.perform, to_pixels(action, area), hwnd, area, cancel)
                return "Готово."
        provider, model = services.profile["provider"], services.profile["model"]
        read_only = inspection(query, task=task) or bool(cancel.live and live.read_question(query))
        if offline() or provider == "none":
            if read_only:
                chosen = await self._local_target(driver, rows, emit, cancel,
                    "Распознать текст и объекты в окне на компьютере, без передачи в сеть."
                    + (" Сначала проверю выделение." if look_request(query) else ""))
                hwnd = chosen["id"]
                if cancel.is_set() or services.thread_id != thread_id:
                    raise InterruptedError
                with driver.watch(cancel):
                    await self._invoke(driver.focus, hwnd, cancel)
                    frame = await self._invoke(vision.observe, driver, hwnd, cancel, text_only=True,
                                               selection=look_request(query), describe=True)
                    driver.check(hwnd, cancel)
                    if services.thread_id != thread_id:
                        raise InterruptedError
                result = ("Выделено в окне — " + frame.selection[:1000] if frame.selection else
                          screen_summary(Attachment("Окно", " ".join(word[0] for word in frame.words),
                                                    description=frame.description)))
                if re.search(r"\bпереведи\b", query, re.I):
                    result += " Для перевода подключите модель."
                return result
            if cancel.live:
                return ("Для этой задачи выберите модель и добавьте ключ в настройках ИИ. "
                        "Без сети можно сказать «Открой Блокнот и напечатай Привет».")
            return "Для свободной задачи нужна облачная модель. " + HELP
        data = ("распознанный текст окна с координатами без изображений"
                if pc_uses_ocr(provider, model) else "снимки выбранного окна")
        name = "DeepSeek" if provider == "deepseek" else provider
        if read_only and pc_uses_ocr(provider, model):
            data += ", локальное описание объектов"
        if read_only and look_request(query):
            data += " и доступный выделенный текст"
        notice = (f"Сервис {name} ({model}) получит запрос и {data}. Только просмотр без мыши и клавиатуры."
                  if read_only else
                  f"Сервис {name} ({model}) получит запрос, {data} и выполненные шаги "
                  f"только для этой задачи.")
        if cancel.live:
            if not read_only and live.sensitive(query):
                return "Для такого действия нужен ваш контроль. Используйте ручной режим или «Мессенджер»."
            self._background(driver, rows[:1] if read_only else rows, (), cancel)
            if not services.pc_cloud:
                scope = rows[:1] if read_only else rows
                details = " · ".join(_labels(scope))
                if not read_only:
                    notice += " Модель увидит заголовки этих окон. Астра сама выполнит шаги до результата."
                await self._review(rows[:1], emit, cancel, query + "\n" + details, cloud=notice,
                                   cloud_grant=(services, thread_id, provider, model),
                                   needs_ocr=pc_uses_ocr(provider, model) and not look_request(query))
            chosen = rows[0] if read_only else rows
        else:
            chosen = await self._review(rows, emit, cancel, query, cloud=notice,
                                        task_rows=None if read_only else all_rows,
                                        input_driver=None if read_only else driver,
                                        needs_ocr=pc_uses_ocr(provider, model) and not look_request(query))
        async with pc_connections():
            if isinstance(chosen, tuple):
                # Signal native input *before* tearing down the observer, even
                # if a worker is typing when the task deadline expires.
                deadline = asyncio.get_running_loop().call_later(_TASK_SECONDS, cancel.expire)
                try:
                    return await self._auto_plan(driver, chosen, services, thread_id, provider, model, query,
                                                 emit, cancel)
                finally:
                    deadline.cancel()
            return await self._plan(driver, chosen, services, thread_id, provider, model, query, emit, cancel,
                                    read_only=read_only)

    async def _find_or_launch_app(self, driver, app_name, active, services, emit, cancel, *, require_window=True):
        rows = await self._invoke(driver.windows)
        matches = _window_candidates(rows, app_name)
        if matches:
            chosen = next((r for r in matches if r["id"] == active), matches[0])
            return chosen, False
        cmd_row = services._command_for("открой " + app_name)
        if cmd_row and not cmd_row["enabled"]:
            raise ControlError("Команда запуска отключена.")
        emit("pc.status", completed=0, message=f"Открываю «{app_name}» · Esc — остановить.")
        with driver.watch(cancel):
            if cmd_row and cmd_row["action"] in {"desktop", "app", "url"}:
                launch = services.prepare_launch(cmd_row)
                if isinstance(launch, str):
                    raise ControlError(launch)
                result = await self._invoke(services.finish_launch, launch, cancel)
                if result != "Готово.":
                    raise ControlError(result)
            else:
                exe = _find_app_executable(app_name)
                if not exe:
                    raise ControlError(f"Не нашла приложение «{app_name}». Откройте его и повторите команду.")
                await self._invoke(_launch_executable, exe)
            deadline = monotonic() + _LAUNCH_TIMEOUT
            previous = None
            while monotonic() < deadline:
                if cancel.is_set():
                    raise InterruptedError
                fg = driver.foreground()
                fg_rows = await self._invoke(driver.windows, only=fg) if fg else []
                found = _window_candidates(fg_rows, app_name)
                if not found:
                    all_now = await self._invoke(driver.windows)
                    found = _window_candidates(all_now, app_name)
                match = found[0] if found else None
                if match:
                    if previous and match["id"] == previous["id"]:
                        return match, True
                    previous = match
                else:
                    previous = None
                await asyncio.sleep(.1)
        if not require_window:
            return None, True
        raise ControlError(f"Приложение «{app_name}» запускается слишком долго. Повторите команду, когда окно откроется.")

    async def _execute_app_plan(self, driver, plan, active, get_active_rows, services, thread_id, emit, cancel, *, raw_query=""):
        kind = plan.kind
        if kind == "annotate_clear":
            from .pc_cursor import clear_annotations
            clear_annotations()
            return plan.summary or "Убрала пометки с экрана."
        if kind == "status":
            return self._status_reply()
        if kind == "pause":
            if self.pause():
                return "Задача поставлена на паузу. Скажите «продолжи задачу», чтобы возобновить."
            return "Сейчас нет активной задачи."
        if kind == "resume":
            with self._lock:
                paused = self._context.paused_goal
                same_thread = not self._context.paused_thread_id or self._context.paused_thread_id == thread_id
                if not paused or not same_thread:
                    return "Нет задачи на паузе."
                self._context.paused_goal = ""
            return await self._execute(paused, services, thread_id, emit, False, cancel)
        if kind == "close":
            if cancel.background:
                return "Для закрытия окна выберите «Сразу» на панели Астры."
            if plan.app:
                rows = await self._invoke(driver.windows)
                matches = _window_candidates(rows, plan.app)
                if not matches:
                    return f"Окно «{plan.app}» не открыто."
                if len(matches) > 1:
                    self._set_clarification(thread_id, "close", raw_query, matches, confirm=bool(plan.confirm))
                    return f"Открыто несколько окон: {_format_clarification_list(matches)} Уточните название или номер."
                chosen = matches[0]
            else:
                rows = await get_active_rows() if cancel.live else await self._invoke(driver.windows)
                if not rows:
                    return "Нет активного окна для закрытия."
                chosen = rows[0]
            return await self._close_chosen_window(
                driver, chosen, services, thread_id, emit, cancel, confirm=bool(plan.confirm), summary=plan.summary
            )
        if kind == "calculate":
            if cancel.background:
                return "Для работы с Калькулятором выберите «Сразу» на панели Астры."
            expr = (plan.expression or plan.query or "").strip()
            if not expr:
                raise ControlError("Не удалось разобрать выражение для Калькулятора.")
            chosen, _ = await self._find_or_launch_app(
                driver, plan.app or "калькулятор", active, services, emit, cancel, require_window=True
            )
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
            if not cancel.live:
                await self._review([chosen], emit, cancel, plan.summary or f"Вычислить {expr} в Калькуляторе")
                if cancel.is_set() or services.thread_id != thread_id:
                    raise InterruptedError
            hwnd = chosen["id"]
            expected = (plan.expected_result or "").strip() or (_eval_safe_arithmetic(expr) or "")
            with driver.watch(cancel):
                await self._invoke(driver.focus, hwnd, cancel)
                area = driver.area(hwnd)
                emit("pc.status", completed=0, message=f"Калькулятор · {expr} · Esc — остановить.")
                await self._invoke(driver.perform, {"action": "key", "keys": ["escape"]}, hwnd, area, cancel)
                await asyncio.sleep(.08)
                await self._invoke(driver.perform, {"action": "type", "text": expr}, hwnd, area, cancel)
                await asyncio.sleep(.10)
                await self._invoke(driver.perform, {"action": "key", "keys": ["enter"]}, hwnd, area, cancel)
                await asyncio.sleep(.28)
                actual = None
                if hasattr(driver, "read_calculator_result"):
                    actual = await self._invoke(driver.read_calculator_result, hwnd, cancel)
                if not actual:
                    try:
                        frame = await self._invoke(vision.observe, driver, hwnd, cancel, text_only=True)
                        nums = [w[0] for w in frame.words if re.fullmatch(r"[-−]?\d[\d\s\u00a0\u202f.,]*", w[0])]
                        if expected:
                            norm_exp = _norm_number_display(expected)
                            matched = next((n for n in nums if _norm_number_display(n) == norm_exp), None)
                            actual = matched or (nums[-1] if nums else None)
                        elif nums:
                            actual = nums[-1]
                    except Exception:
                        actual = None
            if actual:
                if expected and _norm_number_display(actual) != _norm_number_display(expected):
                    return (f"Не удалось подтвердить вычисление в Калькуляторе "
                            f"(на дисплее: {actual}). Проверьте окно Калькулятора.")
                return f"В Калькуляторе: {actual}."
            return "Ввод отправлен в Калькулятор, но не удалось прочитать результат с дисплея. Проверьте окно Калькулятора."
        if kind == "steam_library":
            if cancel.background:
                return "Для открытия Steam выберите «Сразу» на панели Астры."
            rows = await self._invoke(driver.windows)
            steam_rows = _window_candidates(rows, "steam")
            if not steam_rows and not _find_app_executable("steam"):
                raise ControlError("Steam не найден на этом компьютере.")
            try:
                await self._invoke(os.startfile, "steam://open/games")
            except OSError:
                raise ControlError("Не удалось открыть библиотеку Steam.") from None
            return plan.summary or "Открываю библиотеку Steam."
        if kind == "steam_launch":
            if cancel.background:
                return "Для запуска игры в Steam выберите «Сразу» на панели Астры."
            game_query = (plan.game_name or plan.query or "").strip()
            mod = _pc_apps()
            match = None
            candidates = []
            if mod is not None and hasattr(mod, "match_steam_game"):
                result = await self._invoke(mod.match_steam_game, game_query)
                if isinstance(result, tuple) and len(result) == 2:
                    match, candidates = result
                elif isinstance(result, dict):
                    match = result
                elif isinstance(result, list):
                    candidates = result
                    if len(candidates) == 1:
                        match = candidates[0]
            if match is None:
                if len(candidates) > 1:
                    self._set_clarification(thread_id, "steam_launch", raw_query, candidates)
                    return (f"Нашла несколько установленных игр в Steam: "
                            f"{_format_clarification_list(candidates, key='name')} Уточните название или номер.")
                return (f"Игра «{game_query}» не найдена среди установленных в Steam. "
                        "Покупка и установка не выполняются.")
            appid = str(match.get("appid", ""))
            name = match.get("name", game_query)
            if not appid.isdigit():
                raise ControlError("Некорректный идентификатор игры Steam.")
            try:
                await self._invoke(os.startfile, f"steam://rungameid/{appid}")
            except OSError:
                raise ControlError("Не удалось запустить игру через Steam.") from None
            return f"Запускаю установленную игру «{name}» в Steam."
        if kind == "activate":
            if cancel.background:
                return "Для переключения или запуска приложения выберите «Сразу» на панели Астры."
            if not plan.app:
                raise ControlError("Укажите приложение для переключения.")
            rows = await self._invoke(driver.windows)
            matches = _window_candidates(rows, plan.app)
            explicit_switch = bool(re.match(r"^(?:переключись|активируй|покажи окно)\b", raw_query.strip(), re.I))
            if len(matches) > 1 and explicit_switch:
                self._set_clarification(thread_id, "switch", raw_query, matches)
                return f"Открыто несколько окон: {_format_clarification_list(matches)} Уточните название или номер."
            if matches:
                chosen = next((r for r in matches if r["id"] == active), matches[0])
                launched = False
            else:
                chosen, launched = await self._find_or_launch_app(
                    driver, plan.app, active, services, emit, cancel, require_window=False
                )
            if chosen is None:
                return plan.summary or f"Запускаю «{plan.app}»."
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
            with driver.watch(cancel):
                await self._invoke(driver.focus, chosen["id"], cancel)
            return plan.summary or ("Окно активировано." if not launched else "Готово.")
        if kind not in {"steps", "url", "search", "discord_switch"}:
            raise ControlError("Неподдерживаемый сценарий приложения.")
        raw_actions = list(plan.actions or ())
        if not raw_actions:
            if kind == "url" and plan.url:
                raw_actions = [
                    {"action": "key", "keys": ["ctrl", "l"]},
                    {"action": "type", "text": plan.url},
                    {"action": "key", "keys": ["enter"]},
                ]
            elif kind == "search" and plan.query:
                raw_actions = [
                    {"action": "key", "keys": ["ctrl", "t"]},
                    {"action": "type", "text": plan.query},
                    {"action": "key", "keys": ["enter"]},
                ]
            elif kind == "discord_switch" and (plan.query or plan.server):
                target_text = f"{plan.query} {plan.server}".strip() if (plan.query and plan.server) else (plan.query or plan.server)
                raw_actions = [
                    {"action": "key", "keys": ["ctrl", "k"]},
                    {"action": "type", "text": target_text},
                    {"action": "key", "keys": ["enter"]},
                ]
        elif kind == "discord_switch" and plan.server and plan.query:
            # If server + channel were both requested, include server in Quick Switcher query
            # when the action only typed the channel name.
            updated = []
            for act in raw_actions:
                if act.get("action") == "type" and act.get("text") == plan.query:
                    updated.append({"action": "type", "text": f"{plan.query} {plan.server}"})
                else:
                    updated.append(act)
            raw_actions = updated
        if not raw_actions:
            return plan.summary or "Готово."
        if cancel.background and (
            plan.allow_title_change
            or not all(independent_action(a) for a in raw_actions if a.get("action") != "wait")
        ):
            return "Этой команде нужен системный ввод. Выберите «Сразу» на панели Астры."
        if plan.app:
            chosen, _ = await self._find_or_launch_app(
                driver, plan.app, active, services, emit, cancel, require_window=True
            )
        else:
            rows = await get_active_rows() if cancel.live else await self._invoke(driver.windows)
            if not rows:
                raise ControlError("Нет активного приложения. Перейдите в нужное приложение или назовите его в команде.")
            chosen = rows[0] if cancel.live else await self._review(
                rows, emit, cancel, plan.summary or "Выполнить команду в приложении"
            )
        if cancel.is_set() or services.thread_id != thread_id:
            raise InterruptedError
        if cancel.live and plan.confirm:
            await self._review([chosen], emit, cancel, plan.summary or "Подтвердите действие в приложении")
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
        hwnd = chosen["id"]
        before_title = chosen.get("title", "")
        app_label = chosen["app"].removesuffix(".exe")
        with self._lock:
            self._context.target_app = app_label
        emit("pc.status", completed=0, message=f"{app_label} · Esc — остановить.")
        prev_allow = getattr(cancel, "allow_title_change", False)
        cancel.allow_title_change = bool(plan.allow_title_change)
        after_title = ""
        try:
            with driver.watch(cancel):
                if hasattr(driver, "begin_task"):
                    await self._invoke(driver.begin_task, (hwnd,), cancel)
                else:
                    await self._invoke(driver.focus, hwnd, cancel)
                area = driver.area(hwnd)
                actions = [a if a.get("action") == "wait" else to_pixels(a, area) for a in raw_actions]
                for i, act in enumerate(actions):
                    if cancel.is_set() or services.thread_id != thread_id:
                        raise InterruptedError
                    with self._lock:
                        self._context.step = i + 1
                    if act.get("action") == "wait":
                        await asyncio.sleep(min(2.0, max(.05, float(act.get("ms", 200)) / 1000.0)))
                        continue
                    if plan.allow_title_change and hasattr(driver, "refresh_title"):
                        await self._invoke(driver.refresh_title, hwnd, cancel)
                    driver.check(hwnd, cancel)
                    area = driver.area(hwnd)
                    emit("pc.status", completed=i, message=cancel.status(
                        f"Шаг {i + 1} из {len(actions)} · Esc — остановить."))
                    await self._invoke(driver.perform, act, hwnd, area, cancel)
                    if i + 1 < len(actions):
                        keys = "+".join(act.get("keys", ()))
                        delay = (.28 if keys in {"ctrl+k", "ctrl+t", "ctrl+shift+t"}
                                 else .18 if keys in {"ctrl+l", "ctrl+f", "ctrl+w", "ctrl+tab",
                                                      "ctrl+shift+tab", "alt+left", "alt+right"}
                                 else .08)
                        await asyncio.sleep(delay)
                if kind == "discord_switch" and hasattr(driver, "refresh_title"):
                    await asyncio.sleep(.45)
                    after_title = await self._invoke(driver.refresh_title, hwnd, cancel) or ""
        finally:
            cancel.allow_title_change = prev_allow
        if kind == "discord_switch" and after_title and before_title:
            wanted = _norm_title_text(plan.query or plan.server)
            if _norm_title_text(after_title) == _norm_title_text(before_title) and wanted and wanted not in _norm_title_text(before_title):
                return (f"Отправила переход к «{plan.query or plan.server}» в Discord, "
                        f"но окно осталось на «{before_title}». Проверьте название канала или сервера.")
        return plan.summary or "Готово."

    async def _series(self, driver, rows, series, services, thread_id, emit, cancel):
        """The user approves the whole list and its single target in one review."""
        points = any("x" in action and action["action"] != "scroll" for action in series)
        areas = await self._invoke(self._areas, driver, rows) if points else {}
        steps = " · ".join(f"{i}. {describe(a)}" for i, a in enumerate(series, 1))
        chosen = await self._local_target(driver, rows, emit, cancel, "Выполнить по порядку в одном окне. " + steps,
                                          commands=series)
        hwnd = chosen["id"]
        if services.thread_id != thread_id or cancel.is_set():
            raise InterruptedError
        dynamic = bool(cancel.live and _is_dynamic_title_app(chosen["app"]))
        prev_allow = getattr(cancel, "allow_title_change", False)
        if dynamic:
            cancel.allow_title_change = True
        try:
            with driver.watch(cancel):
                await self._invoke(driver.begin_task, (hwnd,), cancel)
                area = driver.area(hwnd)
                if points and area != areas.get(hwnd):
                    raise ControlError("Размер или положение окна изменились. Уточните координаты.")
                # Validate even the last point before the first keystroke.
                actions = [to_pixels(action, area) for action in series]
                field = driver.field(hwnd)
                for i, action in enumerate(actions):
                    if dynamic and i > 0 and hasattr(driver, "refresh_title"):
                        await self._invoke(driver.refresh_title, hwnd, cancel)
                    driver.check(hwnd, cancel)
                    if services.thread_id != thread_id or cancel.is_set():
                        raise InterruptedError
                    if area != driver.area(hwnd) or field != driver.field(hwnd):
                        raise ControlError("Окно или поле ввода изменилось. Серия остановлена.")
                    emit("pc.status", completed=i, message=cancel.status(f"Действие {i + 1} из {len(actions)} · Esc — остановить."))
                    await self._invoke(driver.perform, action, hwnd, area, cancel)
                    if i + 1 < len(actions):
                        chord = "+".join(action.get("keys", ()))
                        new_field = cancel.live and chord in {"ctrl+f", "ctrl+l", "ctrl+t", "ctrl+k"}
                        await asyncio.sleep(.2 if new_field else .08)
                        if (cancel.independent or action["action"] in {"click", "double_click"}
                                or "tab" in action.get("keys", ()) or new_field):
                            field = driver.field(hwnd)
        finally:
            cancel.allow_title_change = prev_allow
        return f"Выполнено действий — {len(actions)}."

    async def _by_label(self, driver, rows, label, services, thread_id, emit, cancel):
        kind, text = label
        description = f"Найти надпись «{text}» на снимке окна. Распознавание на компьютере, без отправки в сеть."
        has_uia = callable(getattr(driver, "find_label", None))
        chosen = await self._local_target(driver, rows, emit, cancel, description, needs_ocr=not has_uia,
                                          commands=() if kind == "point" else (dict(action=kind),))
        hwnd = chosen["id"]
        dynamic = _is_dynamic_title_app(chosen["app"])
        if cancel.is_set() or services.thread_id != thread_id:
            raise InterruptedError
        with driver.watch(cancel):
            await self._invoke(driver.focus, hwnd, cancel)
            if has_uia:
                found = await self._invoke(driver.find_label, hwnd, text, cancel)
                if found is not None:
                    px, py, box = found
                    driver.check(hwnd, cancel)
                    area = driver.area(hwnd)
                    if cancel.is_set() or services.thread_id != thread_id:
                        raise InterruptedError
                    if (area[0] <= px < area[0] + area[2] and area[1] <= py < area[1] + area[3]
                            and cancel.live and (kind == "point" or not live.sensitive(text))):
                        if kind == "point":
                            await self._invoke(_point_with_box, driver, hwnd, (px, py), cancel, box, text)
                            if cancel.is_set() or services.thread_id != thread_id:
                                raise InterruptedError
                            cancel.live.remember_hint(thread_id, chosen, text)
                            return f"Показала «{text}». Можно сказать «Нажми на неё»."
                        prev_box = getattr(cancel, "_highlight_box", None)
                        prev_allow = getattr(cancel, "allow_title_change", False)
                        cancel._highlight_box = box
                        if dynamic:
                            cancel.allow_title_change = True
                        try:
                            await self._invoke(driver.perform, dict(action=kind, x=px, y=py), hwnd, area, cancel)
                        finally:
                            cancel._highlight_box = prev_box
                            cancel.allow_title_change = prev_allow
                        return "Готово."
            frame = await self._invoke(vision.observe, driver, hwnd, cancel)
            action = await self._invoke(vision.locate_label, frame, "move" if kind == "point" else kind, text, cancel)
            driver.check(hwnd, cancel)
            physical = to_pixels(action, frame.area, frame.size)
            if cancel.live and (kind == "point" or not live.sensitive(text)):
                await self._invoke(vision.recheck, driver, hwnd, cancel, frame, action)
                if cancel.is_set() or services.thread_id != thread_id:
                    raise InterruptedError
                if kind == "point":
                    await self._invoke(driver.point, hwnd, (physical["x"], physical["y"]), cancel)
                    if cancel.is_set() or services.thread_id != thread_id:
                        raise InterruptedError
                    cancel.live.remember_hint(thread_id, chosen, text)
                    return f"Показала «{text}». Можно сказать «Нажми на неё»."
                prev_allow = getattr(cancel, "allow_title_change", False)
                if dynamic:
                    cancel.allow_title_change = True
                try:
                    await self._invoke(driver.perform, physical, hwnd, frame.area, cancel)
                finally:
                    cancel.allow_title_change = prev_allow
                return "Готово."
        if cancel.is_set() or services.thread_id != thread_id:
            raise InterruptedError
        await self._review([chosen], emit, cancel, f"{describe(action)} · «{text}»", frame=frame, action=action)
        if cancel.is_set() or services.thread_id != thread_id:
            raise InterruptedError
        with driver.watch(cancel):
            await self._invoke(driver.focus, hwnd, cancel)
            await self._invoke(vision.recheck, driver, hwnd, cancel, frame, action)
            if cancel.is_set() or services.thread_id != thread_id:
                raise InterruptedError
            prev_allow = getattr(cancel, "allow_title_change", False)
            if dynamic:
                cancel.allow_title_change = True
            try:
                await self._invoke(driver.perform, physical, hwnd, frame.area, cancel)
            finally:
                cancel.allow_title_change = prev_allow
        return "Готово."

    @staticmethod
    def _scroll(driver, action, hwnd, cancel):
        with driver.watch(cancel):
            if not driver.windows(only=hwnd):
                return False
            driver.check(hwnd, cancel)
            area = driver.area(hwnd)
            driver.perform(to_pixels(action, area), hwnd, area, cancel)
            return True

    @staticmethod
    def _areas(driver, rows):
        areas = {}
        for row in rows:
            hwnd = row["id"]
            try:
                areas[hwnd] = driver.area(hwnd)
            except (ControlError, OSError):
                areas[hwnd] = None
        return areas

    async def _auto_plan(self, driver, rows, services, thread_id, provider, model, query, emit, cancel):
        """One continuous input guard, one verified frame per decision, no refocus on interruption."""
        def validate():
            _validate_session(services, thread_id, provider, model, cancel)

        windows = [dict(window=i, app=row["app"], title=row["title"]) for i, row in enumerate(rows, 1)]
        ids = tuple(row["id"] for row in rows)
        slot, hwnd = 1, ids[0]
        previous, recent = [], []
        stale = 0
        after_input = None
        validate()
        with driver.watch(cancel):
            await self._invoke(driver.begin_task, ids, cancel)
            while True:
                validate()
                dynamic = _is_dynamic_title_app(rows[slot - 1]["app"])
                if previous and dynamic and hasattr(driver, "refresh_title"):
                    new_title = await self._invoke(driver.refresh_title, hwnd, cancel)
                    if new_title:
                        windows[slot - 1]["title"] = new_title[:200]
                driver.check(hwnd, cancel)
                count = len(previous)
                emit("pc.status", completed=count, message=cancel.status(
                    f"Авто · окно {slot} из {len(rows)} · шагов {count} из {vision.AUTO_STEPS} · Esc — остановить."))
                frame = await self._invoke(vision.observe, driver, hwnd, cancel,
                                           text_only=pc_uses_ocr(provider, model), after_input=after_input)
                after_input = None
                validate()
                driver.check(hwnd, cancel)
                action = await vision.propose(services, thread_id, provider, model, query, frame, previous,
                                              cancel, windows=windows, current_window=slot)
                validate()
                driver.check(hwnd, cancel)
                kind = action["action"]
                if kind == "blocked":
                    return f"Задача не завершена. Выполнено шагов — {count}. " + action["text"]
                if count >= vision.AUTO_STEPS and kind != "done":
                    return f"Достигнут предел в {count} шагов. Задача не завершена. Управление у вас."
                if kind == "switch" and action["window"] == slot:
                    raise ControlError("Это окно уже активно. Управление у вас.")
                # Validate coordinates before comparing their surroundings, even on very small frames.
                physical = to_pixels(action, frame.area, frame.size)
                if kind != "wait":
                    try:
                        await self._invoke(vision.recheck, driver, hwnd, cancel, frame, action)
                    except vision.StaleFrame:
                        stale += 1
                        if stale > 2:
                            raise ControlError("Окно продолжает меняться. Задача остановлена без ввода по старому кадру.")
                        emit("pc.status", message=cancel.status("Окно обновилось. Смотрю заново · Esc — остановить."))
                        await asyncio.sleep(.2)
                        continue
                stale = 0
                validate()
                driver.check(hwnd, cancel)
                if kind == "done":
                    return f"Выполнено шагов — {count}. " + action["text"]
                _check_progress(recent, action, frame, slot)
                origin = slot
                if kind == "switch":
                    slot = action["window"]
                    dest = ids[slot - 1]
                    await self._invoke(driver.switch, hwnd, dest, cancel)
                    hwnd = dest
                elif kind != "wait":
                    prev_allow = getattr(cancel, "allow_title_change", False)
                    if dynamic:
                        cancel.allow_title_change = True
                    try:
                        await self._invoke(driver.perform, physical, hwnd, frame.area, cancel)
                        after_input = await _after_input(driver, frame, action)
                        if dynamic and hasattr(driver, "refresh_title"):
                            new_title = await self._invoke(driver.refresh_title, hwnd, cancel)
                            if new_title:
                                windows[slot - 1]["title"] = new_title[:200]
                    finally:
                        cancel.allow_title_change = prev_allow
                previous.append(dict(action, from_window=origin))
                del frame
                # switch() already verified both foreground and input focus.
                # Keep the intervention guard active across every display frame.
                if kind in {"wait", "switch"}:
                    await asyncio.sleep(.65 if kind == "wait" else .016)

    async def _plan(self, driver, chosen, services, thread_id, provider, model, query, emit, cancel, *, read_only):
        hwnd = chosen["id"]
        previous, recent = [], []
        frame = action = None

        def validate_session():
            _validate_session(services, thread_id, provider, model, cancel)

        for step in range(vision.MAX_STEPS + 1):
            validate_session()
            after_input = None
            with driver.watch(cancel):
                await self._invoke(driver.focus, hwnd, cancel)
                if action:
                    await self._invoke(vision.recheck, driver, hwnd, cancel, frame, action)
                    validate_session()
                    await self._invoke(driver.perform, physical, hwnd, frame.area, cancel)
                    previous.append(action)
                    after_input = await _after_input(driver, frame, action)
                    validate_session()
                emit("pc.status", message=cancel.status(f"Проверяю окно · выполнено действий {step}. Esc — остановить."))
                driver.check(hwnd, cancel)
                frame = await self._invoke(vision.observe, driver, hwnd, cancel,
                                           text_only=pc_uses_ocr(provider, model),
                                           selection=read_only and look_request(query), after_input=after_input,
                                           describe=read_only)
                after_input = None
                driver.check(hwnd, cancel)
                validate_session()
                action = await vision.propose(services, thread_id, provider, model, query, frame, previous, cancel,
                                              read_only=read_only)
                driver.check(hwnd, cancel)
                validate_session()
                if action["action"] == "done":
                    return action["text"] if read_only else f"Выполнено действий — {step}. " + action["text"]
                if read_only:
                    raise ControlError("Включён только просмотр. Предложенное действие отклонено.")
                if step == vision.MAX_STEPS:
                    return f"Выполнено действий — {step}. Достигнут предел задачи. Управление у вас."
                _check_progress(recent, action, frame, 1)
                physical = to_pixels(action, frame.area, frame.size)
            await self._review([chosen], emit, cancel, describe(action), frame=frame, action=action, step=step + 1)
        raise AssertionError("unreachable")
