"""One interruptible PC request, with one-shot local review and a fixed target."""
from __future__ import annotations

import asyncio
import base64
from collections import Counter
from contextlib import suppress
from functools import partial
import re
import threading
import uuid

from .attachments import Attachment
from .cloud_ai import pc_connections, pc_uses_ocr
from .pc_commands import ControlError, describe, parse_action, to_pixels
from . import pc_vision as vision
from .pc_windows import WindowsDesktop
from .voice_access import offline

HELP = ("В чате напишите «ПК, окна», «ПК, открой Блокнот», «ПК, снимок окна», "
        "«ПК, напечатай Привет», «ПК, клик 120 80» или «ПК, нажми Ctrl+F». "
        "Голосом начните с имени ассистента. Для остановки двиньте мышь или нажмите Esc.")
STOPPED = "Остановлено. Управление у вас."
_REVIEW_SECONDS = 60


class _Stop(threading.Event):
    """The input hook can wake a pending model call without polling."""
    def __init__(self, loop):
        super().__init__()
        self.wake = asyncio.Event()
        self.loop = loop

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


def _matches(rows, target):
    name = target.casefold().strip(" .!?«»")
    if not name:
        return []
    aliases = {"блокнот": "notepad", "калькулятор": "calculatorapp", "пейнт": "mspaint",
               "paint": "mspaint", "проводник": "explorer"}
    exact = [row for row in rows if name == row["title"].casefold()
             or aliases.get(name, name).removesuffix(".exe") == row["app"].casefold().removesuffix(".exe")]
    return exact or [row for row in rows if name in row["title"].casefold()]


class PCControl:
    def __init__(self):
        self.driver_factory = WindowsDesktop
        self.show_review = None
        self._lock = threading.Lock()
        self._stop = None
        self._pending = None
        self._native = None

    @property
    def active(self):
        with self._lock:
            return self._stop is not None and not self._stop.is_set()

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
        with self._lock:
            if self._stop is None:
                return False
            self._stop.set()
            self._pending = None
            return True

    def preview(self, token):
        with self._lock:
            pending = self._pending
            if not pending or pending[0] != token or not pending[3]:
                return None
            return base64.b64encode(pending[3]).decode("ascii")

    def resolve(self, token, index):
        """The dashboard can only choose a server-side option, never supply an action."""
        with self._lock:
            if not self._pending or self._pending[0] != token or self._stop.is_set():
                return False
            _, future, count, _ = self._pending
            if index is not None and (type(index) is not int or not 0 <= index < count):
                return False
            self._pending = None

        def settle():
            if not future.done():
                future.set_result(index)
        future.get_loop().call_soon_threadsafe(settle)
        return True

    async def _review(self, rows, emit, cancel, description, *, cloud="", frame=None, action=None):
        token = uuid.uuid4().hex
        decision = asyncio.get_running_loop().create_future()
        if frame and not frame.jpeg:
            frame.jpeg = await asyncio.to_thread(vision.encode_frame, frame.image)
        with self._lock:
            if cancel.is_set() or self._stop is not cancel:
                raise InterruptedError
            self._pending = (token, decision, len(rows), frame.jpeg if frame else None)
        try:
            if self.show_review:
                await asyncio.to_thread(self.show_review)
            if cancel.is_set():
                raise InterruptedError
            point = None
            if frame and "x" in action:
                point = [(action["x"] + .5) / frame.size[0], (action["y"] + .5) / frame.size[1]]
            emit("pc.review", token=token, windows=_labels(rows),
                 description=description, cloud=cloud, preview=bool(frame), point=point)
            index = await asyncio.wait_for(decision, _REVIEW_SECONDS)
            if index is None or cancel.is_set():
                raise InterruptedError
            return rows[index]
        except TimeoutError:
            raise ControlError("Время подтверждения истекло. Управление у вас.") from None
        finally:
            with self._lock:
                if self._pending and self._pending[0] == token:
                    self._pending = None

    async def run(self, query, services, thread_id, emit, *, microphone=False):
        if not query or query.casefold() in {"помощь", "команды", "что ты умеешь"}:
            return HELP
        if query.casefold().strip(" .!?") in {"стоп", "отмена", "остановись", "останови управление"}:
            self.stop()
            return STOPPED
        cancel = _Stop(asyncio.get_running_loop())
        with self._lock:
            if self._stop is not None or (self._native is not None and not self._native.done()):
                return "Предыдущая команда ПК ещё останавливается. Управление у вас."
            if services.thread_id != thread_id:
                raise asyncio.CancelledError
            self._stop = cancel
        work = asyncio.create_task(self._execute(query, services, thread_id, emit, microphone, cancel))
        stopped = asyncio.create_task(cancel.wake.wait())
        try:
            await asyncio.wait((work, stopped), return_when=asyncio.FIRST_COMPLETED)
            if cancel.is_set():
                return STOPPED
            return work.result()
        except InterruptedError:
            return STOPPED
        except ControlError as exc:
            return str(exc)
        except Exception:
            return "Не удалось выполнить действие. Проверьте доступность окна. Управление у вас."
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

    async def _execute(self, query, services, thread_id, emit, microphone, cancel):
        request = re.sub(r"^пожалуйста[,\s]+", "", query, flags=re.I)
        line = request.casefold().strip(" .!?")
        target = re.fullmatch(r"в окне (.{1,200}?)[,:]\s*(.+)", request, re.I)
        instruction = re.sub(r"^пожалуйста[,\s]+", "", target[2], flags=re.I) if target else request
        if re.match(r"^(?:не|ничего не|отмени|отмена|стоп)\b", instruction, re.I):
            return STOPPED
        driver = self.driver_factory()
        # Reuse the existing exact, user-authored launch registry. Never pass model text here.
        row = services._command_for(request) if not target else None
        if row and not row["enabled"]:
            return "Команда отключена."
        if row and row["action"] in {"desktop", "app"}:
            launch = services.prepare_launch(row)
            if isinstance(launch, str):
                return launch
            with driver.watch(cancel):
                return await self._invoke(services.finish_launch, launch, cancel)
        if re.match(r"^(?:запусти|открой)\s", instruction, re.I) and not re.match(
                r"открой (?:меню|вкладку|список|настройки|панель|раздел|выпадающий список)\b", instruction, re.I):
            return "Запуск доступен для встроенных программ и сохранённых команд приложений."
        action = parse_action(instruction)
        if microphone and not target and action and action["action"] == "scroll":
            # Bind to the foreground now. Avoid walking every process for a voice scroll.
            hwnd = driver.foreground()
            if hwnd and await self._invoke(self._scroll, driver, action, hwnd, cancel):
                return "Готово."
        rows = await self._invoke(driver.windows)
        if not rows:
            raise ControlError("Нет доступных окон. Откройте приложение и повторите запрос.")
        if line in {"окна", "список окон", "покажи окна", "какие окна открыты"}:
            return "Открытые окна\n" + "\n".join(_labels(rows[:30]))
        switch = re.fullmatch(r"(?:переключись на|активируй окно|покажи окно) (.+)", line)
        if switch:
            matches = _matches(rows, switch[1])
            if len(matches) != 1:
                raise ControlError("Не удалось однозначно выбрать окно. Скажите «ПК, окна» и уточните заголовок.")
            with driver.watch(cancel):
                await self._invoke(driver.focus, matches[0]["id"], cancel)
            return "Окно активировано."
        if target:
            rows = _matches(rows, target[1])
            if not rows:
                raise ControlError("Не нашла такое окно. Уточните заголовок командой «ПК, окна».")
        query = instruction
        shot = query.casefold().strip(" .!?") in {"снимок окна", "сделай снимок окна", "скриншот", "скрин"}
        if action or shot:
            areas = {}
            if action and "x" in action and action["action"] != "scroll":
                areas = await self._invoke(self._areas, driver, rows)
            chosen = await self._review(rows, emit, cancel, "Снять окно в чат" if shot else describe(action))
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
                await self._invoke(driver.perform, to_pixels(action, area), hwnd, area, cancel)
                return "Готово."
        provider, model = services.profile["provider"], services.profile["model"]
        if offline() or provider == "none":
            return "Для свободной задачи нужна облачная модель. " + HELP
        data = ("распознанный текст окна с координатами без изображений"
                if pc_uses_ocr(provider, model) else "снимки выбранного окна")
        name = "DeepSeek" if provider == "deepseek" else provider
        notice = (f"Сервис {name} ({model}) получит запрос, {data} и выполненные шаги "
                  f"только для этой задачи. До {vision.MAX_STEPS} действий, каждое — после подтверждения.")
        chosen = await self._review(rows, emit, cancel, query, cloud=notice)
        async with pc_connections():
            return await self._plan(driver, chosen, services, thread_id, provider, model, query, emit, cancel)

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

    async def _plan(self, driver, chosen, services, thread_id, provider, model, query, emit, cancel):
        hwnd = chosen["id"]
        previous = []
        frame = action = None

        def validate_session():
            if (cancel.is_set() or offline() or services.thread_id != thread_id
                    or (provider, model) != (services.profile["provider"], services.profile["model"])):
                raise InterruptedError

        for step in range(vision.MAX_STEPS + 1):
            validate_session()
            with driver.watch(cancel):
                await self._invoke(driver.focus, hwnd, cancel)
                if action:
                    await self._invoke(vision.recheck, driver, hwnd, cancel, frame, action)
                    validate_session()
                    await self._invoke(driver.perform, physical, hwnd, frame.area, cancel)
                    previous.append(action)
                emit("pc.status", message=f"Проверяю окно · выполнено действий {step}. Esc — остановить.")
                driver.check(hwnd, cancel)
                frame = await self._invoke(vision.observe, driver, hwnd, cancel,
                                           text_only=pc_uses_ocr(provider, model))
                driver.check(hwnd, cancel)
                action = await vision.propose(services, thread_id, provider, model, query, frame, previous, cancel)
                driver.check(hwnd, cancel)
                validate_session()
                if action["action"] == "done":
                    return f"Выполнено действий — {step}. " + action["text"]
                if step == vision.MAX_STEPS:
                    return f"Выполнено действий — {step}. Достигнут предел задачи. Управление у вас."
                if previous and previous[-1] == action:
                    raise ControlError("Модель предложила повторить действие. Управление у вас.")
                physical = to_pixels(action, frame.area, frame.size)
            await self._review([chosen], emit, cancel, describe(action), frame=frame, action=action)
        raise AssertionError("unreachable")
