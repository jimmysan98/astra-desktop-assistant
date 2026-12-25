"""One user-authored operation on one open conversation, entirely on-device."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
import re

from . import pc_vision as vision
from .pc_access import Control
from .pc_commands import ControlError, message_request, validate


@dataclass(frozen=True)
class Message:
    operation: str
    chat: str = ""
    text: str = ""
    original: str = ""


_HELP = ("Уточните команду. Например, «напиши сообщение: Привет», «отправь черновик», "
         "«измени отправленное сообщение “Привет” на “Добрый день”» или «удали сообщение “Привет”».")
_QUOTED = r'(?:«[^»]+»|"[^"]+"|“[^”]+”|„[^“]+“)'
_VERB = re.compile(r"^(напиши и отправь|напиши|отправь|пошли|измени|отредактируй|исправь|замени|"
                   r"создай|очисти|удали)\s+", re.I)
_OBJECT = re.compile(r"^(?:мо[её] )?(черновик|(?:не ?отправленное |отправленное )?сообщение)\b", re.I)
_CHAT = re.compile(rf'^в (?:открыт(?:ый|ом) )?чате?(?:\s+({_QUOTED})| ([^:«»“”„"]{{1,100}})(?=:)|(?=[:.]|$))', re.I)
_SPOKEN_CHAT = re.compile(r'^в (?:открытый )?чат ([^:«»“”„"]{1,100}?) (?:сообщение|текст) ', re.I)


def _literal(value):
    value = value.strip()
    if re.fullmatch(_QUOTED, value):
        value = value[1:-1]
    elif value.startswith(("«", '"', "“", "„")):
        raise ControlError("Проверьте кавычки и укажите текст сообщения целиком.")
    return validate(dict(action="type", text=value))["text"]


def parse_message(line: str, *, spoken=False) -> Message | None:
    """Never fall back from a partial message command to model-generated input."""
    if not message_request(line):
        return None
    match = _VERB.match(line)
    if not match:
        raise ControlError(_HELP)
    verb = match[1].casefold()
    rest = line[match.end():]
    obj = _OBJECT.match(rest)
    noun = obj[1].casefold().replace("не ", "не") if obj else "сообщение"
    rest = rest[obj.end():].lstrip() if obj else rest
    chat = ""
    if target := _CHAT.match(rest):
        if target[1] or target[2]:
            chat = _literal(target[1] or target[2])
            if len(chat) > 100:
                raise ControlError("Укажите название открытого чата до 100 символов.")
        rest = rest[target.end():].lstrip()
        if not obj:
            rest = re.sub(r"^сообщение\b\s*", "", rest, flags=re.I)
    elif (spoken and verb in {"напиши", "отправь", "напиши и отправь", "пошли"}
          and (target := _SPOKEN_CHAT.match(rest))):
        chat = _literal(target[1])
        rest = rest[target.end():].lstrip()
    elif re.match(r"^в (?:открыт\w+ )?чат[е]?\b", rest, re.I):
        raise ControlError("Укажите чат в кавычках, например «Отправь в чат “Команда”: Я на месте».")
    body = re.sub(r"^[:,]\s*", "", rest)
    draft = noun in {"черновик", "неотправленное сообщение"}
    send = verb in {"отправь", "пошли", "напиши и отправь"}
    if verb in {"очисти", "удали"}:
        if draft and not body.strip(" .!"):
            return Message("clear", chat)
        if body and not draft and verb == "удали":
            return Message("delete", chat, original=_literal(body))
    elif verb in {"измени", "замени", "отредактируй", "исправь"}:
        if draft and body:
            return Message("replace", chat, _literal(re.sub(r"^на\s+", "", body, flags=re.I)))
        pair = re.fullmatch(rf"({_QUOTED})\s+на\s+(.+)", body, re.I)
        if pair:
            parts = pair.groups()
        elif spoken and noun == "отправленное сообщение":
            # Vosk omits quotes. Accept a single, explicit boundary only.
            parts = re.split(r"\s+на\s+", body, flags=re.I)
        else:
            parts = ()
        if not draft and len(parts) == 2:
            old, new = map(_literal, parts)
            if old == new:
                raise ControlError("Текст сообщения уже совпадает с новым.")
            return Message("edit", chat, new, old)
    elif send and draft and not body.strip(" .!"):
        return Message("send_draft", chat)
    elif body and noun != "отправленное сообщение" and not (draft and send):
        if (trailing := re.fullmatch(rf"({_QUOTED}) и отправь", body, re.I)) and verb == "напиши" and not draft:
            return Message("send", chat, _literal(trailing[1]))
        return Message("send" if send else "write", chat, _literal(body))
    raise ControlError(_HELP)


_CHANGED = "Чат или поле сообщения изменились. Действие остановлено."
_FIELD = ("Не удалось однозначно прочитать поле сообщения. Откройте один чат с доступным "
          "полем ввода и повторите команду.")
_EDIT = {"изменить", "редактировать", "изменить сообщение", "редактировать сообщение", "edit", "edit message"}
_DELETE = {"удалить", "удалить сообщение", "delete", "delete message"}
_PERSONAL = {"удалить у меня", "удалить для меня", "delete for me", "delete for myself"}
_SEND = {"отправить", "отправить сообщение", "send", "send message"}
_SAVE = {"сохранить", "сохранить изменения", "готово", "save", "save changes", "done"}
_CANCEL_EDIT = {"cancel edit", "cancel editing", "отменить редактирование", "отменить правку"}
_EXTRA = {"удалить вложение", "убрать вложение", "remove attachment", "отменить пересылку",
          "cancel forwarding", "отменить ответ", "cancel reply", "убрать файл", "remove file"}
_CANCEL = {"отмена", "отменить", "cancel"}
_CONFIRM_DELETE = re.compile(
    r"(?:(?:вы (?:действительно )?хотите )?удалить (?:это )?сообщение|"
    r"(?:are you sure you want to )?delete (?:this )?message)\?", re.I)
_OTHER_DELETE = re.compile(r"для всех|у всех|также для|также у |for everyone|for all|also delete|"
                           r"удалить (?:чат|переписку|историю|несколько)|delete (?:chat|history|messages)", re.I)
_LABELS = {"Text", "ListItem", "Group", "Hyperlink", "Custom", "DataItem"}
_AUTHORIZE = {
    "write": "Ввести черновик", "replace": "Заменить черновик", "clear": "Очистить черновик",
    "send": "Отправить один раз", "send_draft": "Отправить черновик",
    "edit": "Сохранить правку", "delete": "Удалить сообщение",
}


def _label(control):
    return control.name.casefold().strip().rstrip(".…").strip()


def _single(items, problem):
    if len(items) != 1:
        raise ControlError(problem)
    return items[0]


def _spoken_text(text):
    return " ".join(text.casefold().replace("ё", "е").strip(" .!?…").split())


def _pointer(control, kind="click"):
    x, y = control.centre
    return dict(action=kind, x=x, y=y)


def _marker(control, frame):
    # Controls are in physical screen coordinates. Only the local preview is scaled.
    x, y = control.centre
    left, top, w, h = frame.area
    return dict(action="click", x=(x-left)*frame.size[0]//w, y=(y-top)*frame.size[1]//h)


@dataclass
class View:
    frame: vision.Frame
    controls: list[Control]
    editor: Control

    def in_pane(self, control):
        x, y = control.centre
        left, top, width, _ = self.editor.box
        return left - 36 <= x <= left + width + 64 and y < top

    def messages(self, text, *, spoken=False):
        expected = _spoken_text(text) if spoken else text
        if not expected:
            return []
        return [c for c in self.controls if c.role in _LABELS
                and (_spoken_text(c.name) if spoken else c.name) == expected
                and self.in_pane(c) and c.centre[1] > self.frame.area[1] + 45]

    def same_message(self, target):
        found = self.messages(target.name)
        return len(found) == 1 and (found[0].uid, found[0].box) == (target.uid, target.box)

    def header(self, name):
        _, top, _, height = self.frame.area
        return [c for c in self.controls if c.role in _LABELS | {"Header", "Button", "HeaderItem"}
                and self.in_pane(c) and c.centre[1] <= top + height * .33
                and c.name.casefold() == name.casefold()]

    def buttons(self, names):
        return [c for c in self.controls if c.role == "Button" and _label(c) in names]

    def editor_buttons(self, names):
        x, y, w, h = self.editor.box
        return [c for c in self.buttons(names)
                if x <= c.centre[0] <= x + w + 180 and y - 24 <= c.centre[1] <= y + h + 24]

    def menu(self, names, before):
        return [c for c in self.controls if c.role in {"MenuItem", "Button"} and _label(c) in names
                and not any(p.uid == c.uid and p.name == c.name for p in before.controls)]

    def editor_state(self):
        return self.buttons(_EXTRA | _CANCEL_EDIT), self.editor_buttons(_SAVE | _SEND)

    def delete_confirmation(self, menu):
        # Only a new, explicit single-message prompt. Never infer a choice
        # from the position of a generic "Delete" button.
        previous = {(c.uid, c.name) for c in menu.controls}
        added = [c for c in self.controls if (c.uid, c.name) not in previous]
        buttons = [c for c in added if c.role == "Button"]
        personal = [c for c in buttons if _label(c) in _PERSONAL]
        if personal:
            return _single(personal, _CHANGED)
        if any(c.role in {"CheckBox", "RadioButton", "MenuItem"} or _OTHER_DELETE.search(c.name)
               for c in added):
            return None
        prompt = [c for c in added if c.role in {"Text", "Group", "Window"}
                  and _CONFIRM_DELETE.fullmatch(c.name.strip())]
        if (len(prompt) != 1 or len(buttons) != 2 or
                not any(_label(c) in _CANCEL for c in buttons)):
            return None
        return next((c for c in buttons if _label(c) in _DELETE), None)

    def pinned_header(self):
        # The preview binds a recipient even when the user didn't name one.
        left, _, w, _ = self.frame.area
        x, _, width, _ = self.editor.box
        iw, ih = self.frame.size
        return self.frame.image.crop((max(0, (x-left-32)*iw//w), 0,
                                      min(iw, (x+width-left+44)*iw//w), max(1, ih//5)))

    def header_labels(self):
        _, top, _, height = self.frame.area
        return [(c.uid, c.name) for c in self.controls if c.role in _LABELS | {"Header", "HeaderItem"}
                and self.in_pane(c) and c.centre[1] <= top + height * .15]


def _editor(controls, area):
    editors = [c for c in controls if c.value is not None and c.centre[1] > area[1] + area[3] * .5]
    return _single(editors, _FIELD)


def _observe(driver, hwnd, cancel):
    driver.check(hwnd, cancel)
    field = driver.field(hwnd)
    area = driver.area(hwnd)
    controls = driver.conversation_controls(hwnd, cancel)
    frame = vision.observe(driver, hwnd, cancel)
    driver.check(hwnd, cancel)
    if field != frame.field or area != frame.area:
        raise ControlError(_CHANGED)
    editor = _editor(controls, area)
    if len(editor.value) > 1000 or (editor.value and not editor.value.isprintable()):
        raise ControlError("Сейчас поддерживаются однострочные сообщения до 1000 знаков.")
    return View(frame, controls, editor)


def _prepare(request, view):
    draft, op = view.editor.value, request.operation
    if view.buttons(_EXTRA | _CANCEL_EDIT) or view.editor_buttons(_SAVE):
        raise ControlError("Сначала закройте вложения, ответ, пересылку или режим правки в мессенджере.")
    if request.chat:
        _single(view.header(request.chat), "Не вижу однозначного заголовка указанного чата. Проверьте получателя.")
    if draft and op in {"write", "send", "edit", "delete"}:
        raise ControlError("В поле уже есть текст. Сначала отправьте, измените или очистите черновик.")
    if not draft.strip() and op in {"replace", "clear", "send_draft"}:
        raise ControlError("В этом чате нет доступного черновика.")
    target = view.editor
    if request.original:
        target = _single(view.messages(request.original),
                         "Не нашла ровно одно видимое сообщение с таким текстом. Уточните оригинал.")
    description = _AUTHORIZE[op] + (f" в чате «{request.chat}»." if request.chat else " в открытом чате.")
    if op in {"replace", "clear", "send_draft"}:
        description += f" Сейчас в поле «{draft}»."
    if request.original:
        description += f" Ваше сообщение «{request.original}»."
    if request.text:
        description += f" Новый текст «{request.text}»."
    if op in {"write", "replace", "clear"}:
        description += " Без отправки."
    if op in {"send", "send_draft"}:
        description += " Проверьте адресата и отсутствие вложений. Будет нажатие «Отправить» или Enter."
    if op == "delete":
        description += " В зависимости от мессенджера сообщение может исчезнуть у собеседников."
    return target, description


class Conversation:
    """Bound to the approved window for one operation, with no provider or retries of input."""

    def __init__(self, controller, driver, hwnd, request, cancel, emit, still_current):
        self.controller = controller
        self.driver, self.hwnd, self.request = driver, hwnd, request
        self.cancel, self.emit, self.still_current = cancel, emit, still_current
        self.steps = 0
        self.committed = False
        self.initial = None

    def check(self):
        if self.cancel.is_set() or not self.still_current():
            raise InterruptedError
        self.driver.check(self.hwnd, self.cancel)

    async def read(self):
        self.check()
        view = await self.controller._invoke(_observe, self.driver, self.hwnd, self.cancel)
        self.check()
        if self.initial:
            base = self.initial
            if view.frame.area != base.frame.area or view.editor.uid != base.editor.uid:
                raise ControlError(_CHANGED)
            name = self.request.chat
            if name:
                if [c.uid for c in view.header(name)] != [c.uid for c in base.header(name)]:
                    raise ControlError(_CHANGED)
            elif view.header_labels() != base.header_labels() or view.pinned_header() != base.pinned_header():
                raise ControlError(_CHANGED)
        return view

    async def _verify_controls(self, view, action, *, confirm_menu=None):
        # UIA values (for example a changed draft) can change before a repaint.
        # Re-read the editor and matched control independently of the image check.
        live = await self.controller._invoke(self.driver.conversation_controls, self.hwnd, self.cancel)
        self.check()
        editor = _editor(live, view.frame.area)
        if editor != view.editor or self.driver.field(self.hwnd) != view.frame.field:
            raise ControlError(_CHANGED)
        current = View(view.frame, live, editor)
        if current.editor_state() != view.editor_state():
            raise ControlError(_CHANGED)
        if (confirm_menu is not None and
                current.delete_confirmation(confirm_menu) != view.delete_confirmation(confirm_menu)):
            raise ControlError(_CHANGED)
        if self.request.chat and current.header(self.request.chat) != view.header(self.request.chat):
            raise ControlError(_CHANGED)
        if not self.request.chat and current.header_labels() != view.header_labels():
            raise ControlError(_CHANGED)
        if "x" in action:
            point = action["x"], action["y"]
            expected = [c for c in view.controls if c.centre == point]
            if not expected or expected != [c for c in live if c.centre == point]:
                raise ControlError(_CHANGED)
        if self.request.original and view.messages(self.request.original) != current.messages(self.request.original):
            raise ControlError(_CHANGED)

    async def wait_for(self, ready, problem):
        # Observe delayed paint/focus changes. Never repeat an input, even on timeout.
        for delay in (.045, .065, .09, .12, .16, .2, .25):
            await asyncio.sleep(delay)
            view = await self.read()
            if ready(view):
                return view
        raise ControlError(problem)

    async def act(self, view, action, status, *, commit=False, confirm_menu=None):
        self.check()
        if action["action"] in {"key", "type"} and not view.editor.focused:
            raise ControlError("У поля сообщения нет фокуса. Ввод остановлен.")
        self.emit("pc.status", completed=self.steps, message=status + " · Esc — остановить.")
        marker = action
        if "x" in action:
            x, y, w, h = view.frame.area
            marker = dict(action, x=(action["x"] - x) * view.frame.size[0] // w,
                          y=(action["y"] - y) * view.frame.size[1] // h)
        await self._verify_controls(view, action, confirm_menu=confirm_menu)
        await self.controller._invoke(vision.recheck, self.driver, self.hwnd, self.cancel, view.frame, marker)
        self.check()
        self.committed |= commit
        await self.controller._invoke(self.driver.perform, action, self.hwnd, view.frame.area, self.cancel)
        self.steps += 1
        self.check()

    async def message_menu(self, view, target):
        request = self.request
        await self.act(view, _pointer(target, "right_click"), "Открываю меню выбранного сообщения")
        menu = await self.wait_for(lambda v: v.menu(_EDIT | _DELETE | _PERSONAL, view),
                                   "В выбранном окне не видно меню сообщения.")
        if menu.editor.value or not menu.same_message(target):
            raise ControlError(_CHANGED)
        # An incoming message may have 'delete for me' but cannot be edited.
        edit = _single(menu.menu(_EDIT, view), "Не видно команды правки вашего сообщения. Управление у вас.")
        if request.operation == "edit":
            await self.act(menu, _pointer(edit), "Открываю редактирование")
            return await self.wait_for(lambda v: v.editor.focused and v.editor.value == request.original
                                       and not v.menu(_EDIT, view),
                                       "Мессенджер не открыл исходный текст для правки.")
        delete = _single(menu.menu(_PERSONAL, view) or menu.menu(_DELETE, view),
                         "Не удалось однозначно выбрать удаление сообщения.")
        await self.act(menu, _pointer(delete), "Удаляю выбранное сообщение", commit=True)
        result = await self.wait_for(lambda v: not v.messages(request.original) or v.delete_confirmation(menu),
                                     "Проверьте запрос на удаление в мессенджере.")
        button = result.delete_confirmation(menu)
        if button and result.same_message(target):
            await self.act(result, _pointer(button), "Подтверждаю удаление сообщения", confirm_menu=menu)
            result = await self.wait_for(lambda v: not v.messages(request.original)
                                         and not v.buttons(_PERSONAL | _DELETE), "Проверьте удаление в мессенджере.")
        if result.messages(request.original) or result.buttons(_PERSONAL | _DELETE):
            raise ControlError("Проверьте удаление в мессенджере.")
        return result

    async def perform(self, view, target):
        request, op = self.request, self.request.operation
        if request.original:
            view = await self.message_menu(view, target)
            if op == "delete":
                return "Сообщение исчезло из открытого чата."
        before = view.editor.value
        if not view.editor.focused:
            await self.act(view, _pointer(view.editor), "Выбираю поле сообщения")
            view = await self.wait_for(lambda v: v.editor.focused and v.editor.value == before,
                                       "Проверьте поле ввода. Не удалось подтвердить фокус.")
        if op in {"replace", "clear", "edit"}:
            await self.act(view, dict(action="key", keys=["ctrl", "a"]), "Выделяю исходный текст")
            view = await self.wait_for(lambda v: v.editor.focused and v.editor.value == before, _CHANGED)
        if op != "send_draft":
            action = (dict(action="key", keys=["backspace"]) if op == "clear" else
                      dict(action="type", text=request.text))
            await self.act(view, action, "Очищаю черновик" if op == "clear" else "Ввожу текст")
            view = await self.wait_for(lambda v: v.editor.focused and v.editor.value == request.text,
                                       "Текст в поле не совпал. Проверьте черновик. Ничего не отправляла.")
        if op in {"write", "replace", "clear"}:
            return "Черновик очищен." if op == "clear" else "Текст в черновике проверен. Без отправки."
        text = before if op == "send_draft" else request.text
        if (view.editor.value != text or any(c.role == "MenuItem" for c in view.controls)
                or view.buttons(_EXTRA) or (op == "edit" and view.editor_buttons(_SEND))
                or (op != "edit" and (view.buttons(_CANCEL_EDIT) or view.editor_buttons(_SAVE)))):
            raise ControlError("Не удалось проверить режим ввода. Проверьте текст в мессенджере.")
        buttons = view.editor_buttons(_SAVE if op == "edit" else _SEND)
        if op == "edit" and not buttons:
            raise ControlError("Не вижу кнопку сохранения правки. Проверьте текст в мессенджере.")
        submit = (_pointer(_single(buttons, "Нашла несколько кнопок подтверждения."))
                  if buttons else dict(action="key", keys=["enter"]))
        count = len(self.initial.messages(text))
        await self.act(view, submit, "Сохраняю правку" if op == "edit" else "Отправляю сообщение", commit=True)
        await self.wait_for(lambda v: not v.editor.value and len(v.messages(text)) > count
                            and (op != "edit" or not v.messages(request.original)),
                            "Не вижу результата в переписке.")
        return ("Вижу исправленное сообщение в чате." if op == "edit"
                else "Сообщение появилось в чате. Доставка не проверялась.")

    async def run(self, chosen, *, spoken=False):
        with self.driver.watch(self.cancel):
            await self.controller._invoke(self.driver.begin_task, (self.hwnd,), self.cancel)
            self.initial = await self.read()
            if spoken and self.request.original:
                match = _single(self.initial.messages(self.request.original, spoken=True),
                                "Не нашла ровно одно сообщение по голосовой команде. Уточните оригинал.")
                # From preview onwards pin and compare the exact UIA text, including punctuation.
                original = validate(dict(action="type", text=match.name))["text"]
                if self.request.text == original:
                    raise ControlError("Текст сообщения уже совпадает с новым.")
                self.request = replace(self.request, original=original)
            target, description = _prepare(self.request, self.initial)
        await self.controller._review([chosen], self.emit, self.cancel, description,
                                      frame=self.initial.frame, action=_marker(target, self.initial.frame),
                                      message_action=_AUTHORIZE[self.request.operation])
        if self.cancel.is_set() or not self.still_current():
            raise InterruptedError
        with self.driver.watch(self.cancel):
            await self.controller._invoke(self.driver.focus, self.hwnd, self.cancel)
            await self.controller._invoke(vision.recheck, self.driver, self.hwnd, self.cancel, self.initial.frame,
                                          _marker(target, self.initial.frame))
            view = await self.read()
            if view.editor != self.initial.editor or _prepare(self.request, view)[0] != target:
                raise ControlError(_CHANGED)
            try:
                return await self.perform(view, target)
            except ControlError:
                if self.committed:
                    return "Не удалось подтвердить результат в чате. Проверьте мессенджер. Повторять действие не буду."
                raise
