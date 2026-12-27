"""Local Notepad operations. No document text is sent to a model or kept between turns."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

from .pc_commands import ControlError, QUOTED, validate
from .pc_independent import _keystroke, _units
from .pc_apps import parse_app_plan


@dataclass(frozen=True)
class Document:
    identity: tuple
    field: int
    text: str
    selection: tuple[int, int]
    rich_edit: bool = False

    def __post_init__(self):
        start, end = sorted(self.selection)
        if not 0 <= start <= end <= len(self.text):
            raise ControlError("Выделение не соответствует документу.")
        object.__setattr__(self, "selection", (start, end))

    @property
    def pin(self):
        # The stamp is only compared inside this process, for one short dialogue.
        return self.identity, self.field, self.rich_edit, hash(self.text), self.selection

    def after(self, action):
        start, end, value = _keystroke(action, self.text, *self.selection, "\n")
        if value is None:
            return replace(self, selection=tuple(sorted((start, end))))
        text = self.text[:start] + value + self.text[end:]
        if _units(text.replace("\n", "\r\n")) > 60000:
            raise ControlError("Документ слишком длинный для проверки результата.")
        pos = start + len(value)
        return replace(self, text=text, selection=(pos, pos))

    def inserted(self, current, value):
        """How many characters of this exact insertion can be proved by readback?"""
        start, end = self.selection
        n = len(current) - len(self.text) + end - start
        if 0 < n <= len(value) and current == self.text[:start] + value[:n] + self.text[end:]:
            return n
        return 0


@dataclass(frozen=True)
class Edit:
    kind: str
    text: str = ""
    old: str | None = None

    def description(self):
        what = {"second": "Добавить вторую строку", "append": "Добавить строку в конце",
                "replace": "Заменить весь текст",
                "type": "Напечатать"}[self.kind]
        return f"{what} в Блокноте — «{self.text}»"

    def actions(self, document):
        keys = []
        if self.kind == "second":
            # Do not depend on the position of the user's caret or current selection.
            keys = (["ctrl+home", "end"] if "\n" in document.text else ["ctrl+end"]) + ["enter"]
        elif self.kind == "append" and document.text:
            keys = ["ctrl+end", "enter"]
        elif self.kind == "replace":
            if self.old is not None and document.text != self.old:
                raise ControlError("Исходный текст не совпадает со всем документом. Замена отменена.")
            keys = ["ctrl+a"]
        return [dict(action="key", keys=k.split("+")) for k in keys] + [literal(self.text)]


def check_origin(driver, hwnd, origin):
    current = driver.foreground()
    if current not in {hwnd, origin} and not getattr(driver, "is_own_window", lambda _: False)(current):
        raise ControlError("Активное окно изменилось. Ввод отменён.")


def literal(value):
    return validate(dict(action="type", text=value))


def payload(text):
    text = text.strip()
    if text.endswith(".") and QUOTED.fullmatch(text[:-1]):
        text = text[:-1]
    if QUOTED.fullmatch(text):
        text = text[1:-1]
    elif text.startswith(("«", '"', "“", "„")):
        raise ControlError("Проверьте кавычки вокруг вводимого текста.")
    if not text:
        raise ControlError("Нет текста для ввода.")
    return literal(text)["text"]


def parse_edit(query, plan=None):
    """Only called for an explicitly identified or already bound Notepad."""
    if "\r" in query or "\n" in query:
        raise ControlError("Для этого действия укажите одну строку без переносов.")
    if query.endswith("?"):
        return None
    if re.search(r"(?:^|[: ])(?:«»|\"\"|„“|“”)[.!]?$", query):
        raise ControlError("Нет текста для ввода.")
    if not plan and (m := re.fullmatch(r"(?:добавь|допиши|вставь) (?:вторую|2-?ю) строку"
                         r"(?:[,: —-]+(?:(?:с текстом|и напечатай|и напиши)[,: ]+)?(.+)|[.!:]?)", query, re.I)):
        return Edit("second", payload(m[1]) if m[1] else "")
    if plan is None:
        plan = parse_app_plan(query, target="блокнот")
    if plan and plan.kind == "text_edit":
        if plan.edit_op == "append_line":
            kind = "second" if re.search(r"\bвторую строку\b", query, re.I) else "append"
        else:
            kind = {"type": "type", "replace_all": "replace"}[plan.edit_op]
        return Edit(kind, plan.text)
    if m := re.fullmatch(r"замени (" + QUOTED.pattern + r") на[ :]+(.+)", query, re.I):
        return Edit("replace", payload(m[2]), payload(m[1]))
    if re.fullmatch(r"(?:напечатай|введи|набери|напиши)(?: текст)?[.:!]*", query, re.I):
        return Edit("type")
    return None
