"""Explicit Russian PC requests and the small action vocabulary shared with vision."""
from __future__ import annotations

import json
import re


class ControlError(RuntimeError):
    """Safe to display in the dashboard."""


_PREFIX = re.compile(r"^(пк|управление пк|на компьютере|на пк)([,: ]+|$)", re.I)
_SPOKEN = re.compile(
    r"(?:окна|список окон|покажи|какие окна|открой|запусти|переключись|активируй|"
    r"снимок|сделай|скрин|скриншот|клик|кликни|щ[её]лкни|двойной|правый|нажми|"
    r"перемести|наведи|перетащи|прокрути|пролистай|напечатай|набери|введи|"
    r"в окне|помощь|команды|стоп|останови|отмена|найди|выбери|посмотри|прочитай)\b", re.I)
_POINTER = {"move", "click", "double_click", "right_click", "drag", "scroll"}
_NAMES = {
    "move": "Переместить мышь", "click": "Щёлкнуть", "right_click": "Щёлкнуть правой кнопкой",
    "double_click": "Двойной щелчок", "scroll": "Прокрутить", "drag": "Перетащить",
}
_KEYS = {
    "enter", "escape", "tab", "space", "backspace", "delete", "home", "end",
    "left", "right", "up", "down", "pageup", "pagedown",
}
_CHORDS = {"ctrl+" + k for k in "acvxfzys"} | {
    "ctrl+home", "ctrl+end", "ctrl+left", "ctrl+right", "shift+tab",
    "shift+left", "shift+right", "shift+up", "shift+down", "shift+home", "shift+end",
}
_ALIASES = {"ввод": "enter", "энтер": "enter", "esc": "escape", "пробел": "space",
            "вверх": "up", "вниз": "down", "влево": "left", "вправо": "right",
            "контрол": "ctrl", "шифт": "shift", "таб": "tab"}
_INVALID = "Не удалось проверить действие. Уточните команду ПК."
_COORD = r"(\d{1,5})[ ,]+(\d{1,5})"


def pc_request(line: str) -> str | None:
    match = _PREFIX.match(line)
    if not match:
        return None
    query = line[match.end():].strip()
    # A comma explicitly selects PC mode. Speech recognition often omits punctuation.
    if query and not match[2].strip() and not _SPOKEN.match(query):
        return None
    return query


def validate(action: dict, *, model=False) -> dict:
    """Reject extra fields and coercions, including bool-as-int and hidden keystrokes."""
    if not isinstance(action, dict) or type(action.get("action")) is not str:
        raise ControlError(_INVALID)
    kind = action["action"]
    fields = set(action) - {"action"}
    if kind in _POINTER:
        expected = {"x", "y"}
        if kind == "drag":
            expected.update(("to_x", "to_y"))
        if kind == "scroll":
            amount = action.get("amount")
            if type(amount) is not int or not 1 <= abs(amount) <= 10:
                raise ControlError(_INVALID)
            fields.remove("amount")
        if fields == expected and all(type(action[k]) is int and 0 <= action[k] <= 65535 for k in fields):
            return action
    elif kind == "type" or (model and kind == "done"):
        text = action.get("text")
        if (fields == {"text"} and isinstance(text, str) and 1 <= len(text) <= 1000
                and text.strip() and text.isprintable() and not re.search(r"[\u202a-\u202e\u2066-\u2069]", text)):
            return action
    elif kind == "key" and fields == {"keys"}:
        keys = action["keys"]
        if (isinstance(keys, list) and 1 <= len(keys) <= 2
                and all(isinstance(k, str) and re.fullmatch("[a-z0-9]+", k) for k in keys)):
            chord = "+".join(keys)
            if chord in _KEYS or chord in _CHORDS or re.fullmatch("[a-z0-9]", chord):
                return action
        raise ControlError("Это сочетание клавиш недоступно в управлении ПК.")
    raise ControlError(_INVALID)


def parse_action(query: str) -> dict | None:
    """Exact shortcuts only. A free-form request always needs separate cloud consent."""
    text = re.fullmatch(r"(?:напечатай|набери|введи)(?: текст)?[ :]+(.+)", query, re.I)
    if text:
        value = text[1]
        if len(value) >= 2 and (value[0], value[-1]) in {("«", "»"), ('"', '"')}:
            value = value[1:-1]
        return validate(dict(action="type", text=value))
    line = " ".join(query.casefold().replace("ё", "е").strip(" .!?").split())
    for words, kind in (
        ("клик|кликни|щелкни|нажми", "click"), ("двойной клик|кликни дважды", "double_click"),
        ("правый клик|кликни правой кнопкой", "right_click"),
        ("перемести мышь|перемести курсор|наведи курсор", "move"),
    ):
        if match := re.fullmatch(rf"(?:{words}) (?:на |в )?{_COORD}", line):
            return validate(dict(action=kind, x=int(match[1]), y=int(match[2])))
    if match := re.fullmatch(r"нажми (?:клавиши |клавишу )?(.+)", line):
        keys = [_ALIASES.get(k, k) for k in re.split(r"\s*\+\s*|\s+", match[1])]
        if len(keys) == 1 and keys[0] not in _KEYS and not re.fullmatch("[a-z0-9]", keys[0]):
            return None
        if len(keys) > 1 and keys[0] not in {"ctrl", "alt", "win", "shift"} and "+" not in line:
            return None
        return validate(dict(action="key", keys=keys))
    if match := re.fullmatch(rf"перетащи (?:из )?{_COORD} (?:в |на )?{_COORD}", line):
        return validate(dict(action="drag", x=int(match[1]), y=int(match[2]),
                             to_x=int(match[3]), to_y=int(match[4])))
    if match := re.fullmatch(r"(?:прокрути|пролистай) (вверх|вниз)(?: (?:на )?(\d{1,2}))?", line):
        amount = int(match[2] or 3) * (1 if match[1] == "вверх" else -1)
        return validate(dict(action="scroll", x=0, y=0, amount=amount))
    return None


def parse_model(raw: str) -> dict:
    def unique(items):
        row = dict(items)
        if len(row) != len(items):
            raise ControlError(_INVALID)
        return row

    try:
        return validate(json.loads(raw, object_pairs_hook=unique), model=True)
    except (ValueError, RecursionError):
        raise ControlError(_INVALID) from None


def describe(action: dict) -> str:
    kind = action["action"]
    if kind == "type":
        return "Напечатать «" + action["text"] + "»"
    if kind == "key":
        return "Нажать " + "+".join(action["keys"]).upper()
    if kind == "scroll":
        way = "вверх" if action["amount"] > 0 else "вниз"
        return f"Прокрутить {way} на {abs(action['amount'])}"
    text = f"{_NAMES[kind]} ({action['x']}, {action['y']})"
    if kind == "drag":
        text += f" → ({action['to_x']}, {action['to_y']})"
    return text


def to_pixels(action, area, size=None):
    """Map a possibly resized image onto its visible physical window rectangle."""
    if action["action"] not in _POINTER:
        return action
    left, top, width, height = area
    iw, ih = size or (width, height)
    result = action.copy()
    if action["action"] == "scroll" and not size:
        result.update(x=width // 2, y=height // 2)
    for prefix in ("", "to_") if action["action"] == "drag" else ("",):
        x, y = result[prefix + "x"], result[prefix + "y"]
        if not (0 <= x < iw and 0 <= y < ih):
            raise ControlError("Точка за пределами видимой части выбранного окна.")
        result[prefix + "x"] = left + (2 * x + 1) * width // (2 * iw)
        result[prefix + "y"] = top + (2 * y + 1) * height // (2 * ih)
    return result
