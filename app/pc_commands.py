"""Explicit Russian PC requests and the small action vocabulary shared with vision."""
from __future__ import annotations

import json
import re


class ControlError(RuntimeError):
    """Safe to display in the dashboard."""


_PREFIX = re.compile(
    r"^(задач[аи] (?:на|для) пк|задача пк|пк|управление пк|на компьютере|на пк)([,: ]+|$)",
    re.I,
)
_SPOKEN = re.compile(
    r"(?:окна|список окон|покажи|какие окна|открой|запусти|переключись|активируй|"
    r"снимок|сделай|скрин|скриншот|клик|кликни|щ[её]лкни|двойной|правый|нажми(?:те)?|"
    r"перемести|наведи|перетащи|прокрути|пролистай|напечатай|набери|введи|"
    r"добавь|допиши|впиши|замени|убери|сотри|очисти|исправь|отредактируй|поменяй|"
    r"закрой|вычисли|посчитай|"
    r"в окне|помощь|команды|стоп|останови|отмена|найди|выбери|посмотри|прочитай|опиши|задача)\b", re.I)
# A direct instruction can come from either the composer or the microphone.
# Avoid unqualified "напиши" and "найди" which are also normal conversation.
_MESSAGE = (
    r"(?:(?:напиши(?: и отправь)?|отправь|пошли|измени|отредактируй|исправь|удали|очисти|замени) "
    r"(?:(?:мо[её] )?(?:(?:не ?отправленное|отправленное) )?сообщение|черновик|в (?:открытый )?чат)|"
    r"создай черновик)"
)
_LOOK = re.compile(
    r"(?:(?:посмотри|взгляни)(?:[, ]+(?:пожалуйста|сюда|на (?:это|окно|выделенны[йе] (?:текст|слова))|"
    r"что (?:я выделил[а]?|выделено|видно|ты видишь)))?|"
    r"(?:прочитай|переведи|покажи) выделенн(?:ое|ый текст|ые слова)(?: на [а-яё-]+(?: язык)?)?|"
    r"что (?:я выделил[а]?|выделено)(?: в окне)?)\s*[.!?…]*", re.I)
_LOOK_SPEECH = re.compile(
    r"(?:(?:посмотри|посмотрю|глянь|взгляни|прочитай|скажи|переведи|объясни) (?:и переведи )?)?"
    r"(?:(?:мне |пожалуйста )?(?:то )?что (?:здесь |тут |там |сейчас )?"
    r"(?:написано|я (?:тут |там |сейчас )?выделил[а]?|выделено)|"
    r"(?:этот )?выделенный (?:мной )?текст|выделенное|текст который я выделил[а]?)"
    r"(?: я (?:это |его |этот текст )?выделил[а]?)?(?: и переведи(?: его| это)?)?"
    r"(?: на [а-яё-]+(?: язык)?)?", re.I)
_SERIES = re.compile(r"^(?:серия|по порядку)[,:]\s*", re.I)
_INPUT_VERBS = (
    r"клик(?:ни)?|(?:дважды )?щ[её]лкни|двойной клик|правый клик|левый клик|лкм|пкм|нажми(?:те)?|перетащи|"
    r"(?:перемести|передвинь|подвинь|наведи) (?:мышь|мышку|курсор|указатель)|"
    r"прокрути|пролистай|напечатай|набери текст|введи|выдели вс[её]|"
    r"скопируй выделенное|открой новую вкладку|перейди в адресную строку"
)
_DIRECT = re.compile(
    rf"(?:(?:{_INPUT_VERBS})\b|переключись на |активируй окно |"
    r"покажи (?:список )?окна\b|список окон\b|какие окна открыты\b|"
    r"(?:сделай )?снимок окна\b|опиши окно\b|что (?:ты )?(?:видишь|видно) в окне\b)", re.I)
_WINDOW_VERBS = (r"найди|выбери|посмотри|прочитай|опиши|выдели|открой|набери|напиши|задача|перенеси|перепиши|скопируй|"
                 rf"переведи (?:выделенн\w+|текст который я выделил[а]?)|серия|по порядку|{_MESSAGE}")
_WINDOW_TASK = re.compile(rf"(?:{_WINDOW_VERBS})\b", re.I)
_WINDOW = re.compile(
    rf"в окне (.[^\r\n]{{0,199}}?)(?:[,:]\s*|\s+(?=(?:{_INPUT_VERBS}|{_WINDOW_VERBS}|сделай снимок|снимок)\b))(.+)",
    re.I,
)
_TASK = re.compile(r"^(?:задача|автозадача)(?:[,:]\s*|\s+|$)", re.I)
_TYPE = re.compile(r"(?:напечатай|набери|введи)(?: текст)?[ :]+(.+)", re.I)
QUOTED = re.compile(r'«[^»]*»|"[^"]*"|“[^”]*”|„[^“”]*[“”]')
_INSPECT = re.compile(r"^(?:опиши|прочитай|посмотри|взгляни|переведи выделенн\w*|что (?:ты )?(?:видишь|видно) в окне)\b", re.I)
_NEXT_STEP = re.compile(
    rf"(?:\s+(?:(?:и |а )?(?:затем |потом )|и )(?:{_INPUT_VERBS}|{_WINDOW_VERBS}|переключись)|"
    rf",\s*(?:{_INPUT_VERBS}))\b", re.I)
_POLITE = re.compile(r"^пожалуйста[,\s]+", re.I)
_POINTER = {"move", "click", "double_click", "right_click", "drag", "scroll"}
_NAMES = {
    "move": "Переместить мышь", "click": "Щёлкнуть", "right_click": "Щёлкнуть правой кнопкой",
    "double_click": "Двойной щелчок", "scroll": "Прокрутить", "drag": "Перетащить",
}
_KEYS = {
    "enter", "escape", "tab", "space", "backspace", "delete", "home", "end",
    "left", "right", "up", "down", "pageup", "pagedown", "f5", "f11",
}
_CHORDS = {"ctrl+" + k for k in "acvxfzys"} | {
    "ctrl+home", "ctrl+end", "ctrl+left", "ctrl+right", "shift+tab",
    "shift+left", "shift+right", "shift+up", "shift+down", "shift+home", "shift+end",
}
_LOCAL_CHORDS = {
    "ctrl+l", "ctrl+t", "ctrl+n", "shift+enter", "ctrl+backspace",
    "ctrl+w", "ctrl+r", "ctrl+k", "ctrl+tab", "ctrl+shift+tab",
    "ctrl+shift+t", "ctrl+shift+m", "ctrl+shift+d",
    "alt+left", "alt+right", "alt+up", "alt+down",
} | {f"ctrl+{n}" for n in range(1, 10)}
_ALIASES = {"ввод": "enter", "энтер": "enter", "esc": "escape", "пробел": "space",
            "вверх": "up", "вниз": "down", "влево": "left", "вправо": "right",
            "контрол": "ctrl", "контроль": "ctrl", "control": "ctrl", "контрл": "ctrl",
            "альт": "alt",
            "шифт": "shift", "таб": "tab", "табуляция": "tab", "эскейп": "escape",
            "ентер": "enter", "делит": "delete", "бэкспейс": "backspace",
            "хом": "home", "энд": "end", "эфф": "f", "эф": "f", "эй": "a",
            "си": "c", "ви": "v", "икс": "x", "зет": "z", "эс": "s", "эл": "l", "ти": "t"}
_NON_LABEL_WORDS = frozenset({
    "неё", "нее", "него", "ней", "нем", "нём", "них", "это", "эту", "этот", "эти",
    "ту", "то", "тот", "там", "туда", "здесь", "тут", "её", "ее", "его",
    "кнопку", "кнопка", "ссылку", "ссылка", "вкладку", "вкладка", "пункт", "поле",
    "эту кнопку", "этот пункт", "эту ссылку", "эту вкладку",
    "центр", "центру", "центр окна", "центру окна", "по центру", "по центру окна",
    "по центра окна", "курсор", "мышь", "мышку", "мышкой", "мышью",
    "левую кнопку мыши", "правую кнопку мыши", "правой кнопкой", "правой кнопкой мыши",
    "левой кнопкой", "левой кнопкой мыши",
    "1", "2", "3", "4", "5", "6", "7", "8", "9",
    "первую", "вторую", "третью", "четвертую", "четвёртую", "пятую",
    "шестую", "седьмую", "восьмую", "девятую",
    "enter", "escape", "esc", "tab", "space", "backspace", "delete", "home", "end",
    "left", "right", "up", "down", "pageup", "pagedown",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "ctrl", "alt", "shift", "win", "control",
    "ввод", "энтер", "ентер", "пробел", "эскейп", "делит", "бэкспейс", "таб", "табуляция",
    "контрол", "контроль", "контрл", "альт", "шифт",
})
_SHORTCUTS = {"выдели все": "ctrl+a", "скопируй выделенное": "ctrl+c",
              "открой новую вкладку": "ctrl+t", "перейди в адресную строку": "ctrl+l"}
_POINTER_WORDS = (
    ("клик|кликни|щ[её]лкни|нажми|левый клик|(?:нажми )?лкм|нажми левую кнопку мыши", "click"),
    ("двойной клик|кликни дважды|дважды щ[её]лкни", "double_click"),
    ("правый клик|(?:нажми )?пкм|нажми правую кнопку мыши|(?:кликни|щ[её]лкни) правой кнопкой(?: мыши)?", "right_click"),
    ("(?:перемести|передвинь|подвинь|наведи) (?:мышь|мышку|курсор|указатель)", "move"),
)
_INVALID = "Не удалось проверить действие. Уточните команду ПК."
_COORD = r"(\d{1,5})[ ,]+(\d{1,5})"


def window_request(line: str):
    if match := _WINDOW.fullmatch(line):
        return match[1], _POLITE.sub("", match[2])
    if match := re.fullmatch(r"что (?:ты )?(?:видишь|видно) в окне (.{1,200})", line, re.I):
        return match[1], "Опиши окно"
    return None


def look_request(line: str) -> bool:
    """Short, read-only visual questions. Do not hijack e.g. 'посмотри в интернете'."""
    line = _POLITE.sub("", line.strip())
    if _LOOK.fullmatch(line):
        return True
    speech = re.sub(r"[\s,.!?…:—–]+", " ", line).strip()
    return bool(_LOOK_SPEECH.fullmatch(speech) and (
        re.search(r"выдел(?:ил|ено|енный)", speech, re.I) or
        re.match(r"^(?:посмотри|посмотрю|глянь|взгляни|прочитай|скажи|переведи|объясни) ", speech, re.I)))


def message_request(line: str) -> bool:
    return bool(re.match(rf"(?:{_MESSAGE})\b", line, re.I))


def capability_reply(line, wake_name, *, live=False):
    """Explain the desktop integration without scheduling any action."""
    line = re.sub(r"[\s,.!?…:—–]+", " ", line.casefold().replace("ё", "е")).strip()
    ask = r"(?:а )?(?:(?:ты )?(?:можешь|умеешь|сможешь)(?: ли)?(?: ты)?(?: сама| самостоятельно)? )"
    if line in {"включи режим экрана", "как включить режим экрана", "начни смотреть на экран"}:
        return ("Откройте «Плюс», выберите монитор и нажмите «Режим экрана на 10 минут». "
                "Для одного снимка спросите «Что на экране?»")
    if re.fullmatch(ask + r"(?:видеть|распознавать|анализировать|описывать) (?:картинки|фото|изображения)", line):
        return ("Да. Прикрепите изображение через «Плюс» или вставьте его в чат. "
                "На компьютере я распознаю текст, цвета и предметы. Для подробного описания "
                "выберите модель с поддержкой изображений, например DeepSeek Flash.")
    if re.fullmatch(ask + r"(?:(?:управлять|пользоваться|работать с|использовать|контролировать|"
                    r"двигать|двигать и нажимать|проводя|управляя) )?(?:моим |моей |мою )?"
                    r"(?:пк|компьютер(?:ом)?|курсором|(?:мыш(?:ью|ь|ку|кой|кой компьютера)|клавиатур(?:ой|у))"
                    r"(?: (?:и )?(?:мыш(?:ью|ь|ку|кой)|клавиатур(?:ой|у)))?)(?: за меня)?", line):
        if live:
            return ("Да, я работаю в активном приложении. Можно назвать другое прямо в команде. "
                    f"Например, «{wake_name}, нажми Ctrl+F» или «{wake_name}, открой Блокнот и напиши План». "
                    "Режим «В фоне» оставит вам мышь и клавиатуру. Для остановки нажмите Esc.")
        return ("Да, я могу управлять мышью и клавиатурой в выбранных окнах. "
                f"Скажите «{wake_name}, кликни по центру окна» или «{wake_name}, нажми Ctrl+F». "
                "Включите «Своя мышь и клавиатура Астры», чтобы работать в другом окне. "
                "Для нескольких шагов выберите «Задача на ПК». Остановить меня можно клавишей Esc.")
    if re.fullmatch(r"(?:" + ask + r"(?:видеть|посмотреть на|читать)|(?:ты )?видишь(?: ли ты)?) "
                    r"(?:мой |мое |мной )?(?:экран|окно|выделение|выделенный текст|то что я выделил[а]?)", line):
        if live:
            return (f"Скажите «{wake_name}, посмотри» для активного приложения или назовите окно в команде. "
                    "Могу прочитать выделенный текст, если приложение передаёт его через Windows. "
                    "Перед первой передачей содержимого окна модели я спрошу разрешения.")
        return (f"Скажите «{wake_name}, что видишь на экране?» для просмотра всего экрана. "
                "В меню «Плюс» можно выбрать монитор и включить режим экрана для следующих вопросов. "
                f"Могу посмотреть выбранное окно. Скажите «{wake_name}, посмотри» и выберите его. "
                "Если приложение передаёт выделение через Windows, я прочитаю выделенный текст.")
    if re.fullmatch(ask + r"(?:за меня )?(?:писать|отправлять|изменять|удалять|редактировать)"
                    r"(?: и (?:отправлять|удалять|редактировать))? сообщения(?: за меня)?", line):
        return ("Могу работать с сообщениями в открытом чате, если Windows видит поле ввода. "
                "Выберите «Мессенджер» в меню «Плюс». Перед отправкой я покажу окно и текст.")
    return None


def split_request(line: str) -> tuple[str | None, str, bool]:
    """Separate a local window name from the goal before any launch or typing."""
    line, task = _TASK.subn("", _POLITE.sub("", line))
    target = window_request(line)
    if target:
        window, line = target
        line, inner_task = _TASK.subn("", line)
        task = task or inner_task
    else:
        window = None
    text = _TYPE.fullmatch(line)
    compound = text and not _quoted(text[1]) and _NEXT_STEP.search(text[1])
    return window, line, bool(task or compound)


def inspection(line: str, *, task=False):
    # Quoting an on-screen command while asking for a description must never
    # enable input. Only an explicit second instruction makes reading a step.
    if (task and re.match(r"^прочитай\b", line, re.I)
            and re.search(r"(?:,\s*|\s+(?:и |затем |потом )+)"
                          r"(?:перенеси|перепиши|переключись|вставь|скопируй|напечатай|введи|запиши)\b",
                          re.sub(r'«[^»]*»|"[^"]*"|“[^”]*”|„[^“]*“', '', line), re.I)):
        return False
    return look_request(line) or bool(_INSPECT.match(line))


def _quoted(text: str):
    return QUOTED.fullmatch(text) is not None


def _is_non_label(label: str) -> bool:
    folded = " ".join(label.casefold().strip(" .!?").split())
    if not folded or folded in _NON_LABEL_WORDS:
        return True
    if re.fullmatch(r"\d{1,5}(?:[ ,]+\d{1,5})?", folded):
        return True
    if "+" in folded:
        return True
    if re.fullmatch(r"(?:ctrl|alt|shift|win|контрол|контроль|control|контрл|альт|шифт)\s+\S+", folded):
        return True
    if re.fullmatch(r"[a-zа-яё0-9]", folded):
        return True
    return False


def label_target(line: str, *, offline=False):
    """Explicit local OCR, also usable for a named button without a provider."""
    line = re.sub(r"^нажмите\b", "нажми", line, flags=re.I)
    if offline:
        select = re.fullmatch(r"найди слово (\S{1,82}) и выдели (?:его|это слово)[.!?]?", line, re.I)
        if select:
            word = select[1][1:-1] if _quoted(select[1]) else select[1]
            if re.fullmatch(r"[\w-]{1,80}", word):
                return "double_click", word
    for words, kind in _POINTER_WORDS:
        hit = re.fullmatch(rf"(?:{words}) (по надписи|на надпись|(?:на )?кнопку) (.+)", line, re.I)
        if not hit or (hit[1].lower().endswith("кнопку") and not offline):
            continue
        label = hit[2].strip()
        label = label[1:-1] if _quoted(label) else label
        if not label.strip() or len(label) > 100 or not label.isprintable():
            raise ControlError("Укажите короткую надпись целиком.")
        return kind, label
    if offline:
        for words, kind in _POINTER_WORDS:
            hit = re.fullmatch(rf"(?:{words}) (?:на|по) (.+)", line, re.I)
            if not hit:
                continue
            raw_label = hit[1].strip()
            raw_label = re.sub(r"^(?:ссылку|вкладку|пункт|поле)\s+", "", raw_label, flags=re.I)
            label = raw_label[1:-1] if _quoted(raw_label) else raw_label
            if _is_non_label(label):
                return None
            if len(label) > 100 or not label.isprintable():
                raise ControlError("Укажите короткую надпись целиком.")
            return kind, label
        hit = re.fullmatch(r"открой (?:вкладку|ссылку) (.+)", line, re.I)
        if hit:
            raw_label = hit[1].strip()
            label = raw_label[1:-1] if _quoted(raw_label) else raw_label
            if _is_non_label(label):
                return None
            if len(label) > 100 or not label.isprintable():
                raise ControlError("Укажите короткую надпись целиком.")
            return "click", label
    return None


def pointer_target(line: str):
    """A named point is resolved locally, never accepted from model JSON."""
    line = " ".join(line.casefold().replace("ё", "е").strip(" .!?").split())
    line = re.sub(r"^нажмите\b", "нажми", line)
    for words, kind in _POINTER_WORDS:
        if re.fullmatch(rf"(?:{words}) (?:(?:по центру|в центр)(?: окна)?|по центра окна)", line):
            return kind, "centre"
        if kind != "move" and line != "нажми" and re.fullmatch(
                rf"(?:{words})(?: мышкой| мышью| здесь| под курсором)?", line):
            return kind, "cursor"
    return None


def pc_request(line: str) -> str | None:
    line = _POLITE.sub("", line.strip())
    match = _PREFIX.match(line)
    if not match:
        if re.match(r"^(?:введи меня в курс дела|в окне (?:дома|квартиры|комнаты|поезда))\b", line, re.I):
            return None
        if re.match(r"^автозадача(?:[,: ]|$)", line, re.I):
            return line
        if _DIRECT.match(line) or look_request(line) or message_request(line) or _SERIES.match(line):
            return line
        target = window_request(line)
        if target and (_DIRECT.match(target[1]) or _WINDOW_TASK.match(target[1]) or look_request(target[1])):
            return line
        return None
    query = line[match.end():].strip()
    # A comma explicitly selects PC mode. Speech recognition often omits punctuation.
    if query and not match[2].strip() and not (_SPOKEN.match(query) or _DIRECT.match(query) or _TASK.match(query)
                                              or look_request(query) or message_request(query) or _SERIES.match(query)):
        return None
    return query


def validate(action: dict, *, model=False, task_windows=0) -> dict:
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
    elif model and task_windows and kind == "switch":
        # Slots are local to this grant. Never accept native handles or names.
        slot = action.get("window")
        if fields in ({"window"}, {"window", "note"}) and type(slot) is int and 1 <= slot <= task_windows:
            if "note" in fields:
                validate({"action": "type", "text": action["note"]})
            return action
    elif model and task_windows and kind == "wait" and not fields:
        return action
    elif kind == "type" or (model and (kind == "done" or (task_windows and kind == "blocked"))):
        text = action.get("text")
        if (fields == {"text"} and isinstance(text, str) and 1 <= len(text) <= 1000
                and text.strip() and text.isprintable() and not re.search(r"[\u202a-\u202e\u2066-\u2069]", text)):
            return action
    elif kind == "key" and fields == {"keys"}:
        keys = action["keys"]
        max_keys = 3 if not model else 2
        if (isinstance(keys, list) and 1 <= len(keys) <= max_keys
                and all(isinstance(k, str) and re.fullmatch("[a-z0-9]+", k) for k in keys)):
            chord = "+".join(keys)
            if task_windows and chord in {"delete", "ctrl+x", "ctrl+v", "ctrl+c", "ctrl+s", "ctrl+z", "ctrl+y"}:
                raise ControlError("Эта клавиша доступна только с проверкой каждого шага. Управление у вас.")
            if (chord in _KEYS or chord in _CHORDS or re.fullmatch("[a-z0-9]", chord)
                    or (not model and chord in _LOCAL_CHORDS)):
                return action
        raise ControlError("Это сочетание клавиш недоступно в управлении ПК.")
    raise ControlError(_INVALID)


def parse_series(query: str) -> list[dict] | None:
    """Local commands only. Quotes protect literal semicolons inside typed text."""
    match = _SERIES.match(query)
    if not match:
        return None
    parts = []
    line = query[match.end():]
    start, closing = 0, ""
    for i, char in enumerate(line):
        if closing:
            if char in closing:
                closing = ""
        elif char == ";":
            parts.append(line[start:i].strip())
            start = i + 1
        else:
            closing = {"«": "»", '"': '"', "“": "”", "„": "“”"}.get(char, "")
    parts.append(line[start:].strip())
    if closing or not 2 <= len(parts) <= 12:
        raise ControlError("Укажите от 2 до 12 действий через точку с запятой. Проверьте кавычки.")
    actions = []
    for index, item in enumerate(parts, 1):
        action = parse_action(item)
        if not action:
            raise ControlError(f"Шаг {index} не распознан. Для серии укажите координаты, клавиши или текст.")
        if action["action"] == "type" and not _quoted(_TYPE.fullmatch(item)[1]):
            raise ControlError(f"На шаге {index} заключите вводимый текст в кавычки «…».")
        actions.append(action)
    return actions


def independent_action(action):
    """Window-local editing commands. Never turn application shortcuts into typed text."""
    if action["action"] != "key":
        return action["action"] in {"move", "click", "double_click", "drag", "scroll", "type"}
    chord = "+".join(action["keys"])
    return bool(re.fullmatch("[a-z0-9]", chord)) or chord in {
        "enter", "space", "backspace", "delete", "home", "end", "left", "right", "up", "down",
        "ctrl+a", "ctrl+home", "ctrl+end", "ctrl+left", "ctrl+right", "ctrl+backspace",
        "shift+enter", "shift+home", "shift+end", "shift+left", "shift+right", "shift+up", "shift+down",
    }


def parse_action(query: str) -> dict | None:
    """Exact shortcuts only. A free-form request always needs separate cloud consent."""
    text = _TYPE.fullmatch(query)
    if text:
        value = text[1]
        if _quoted(value):
            value = value[1:-1]
        elif len(value) > 1 and value.startswith(("«", '"', "“", "„")):
            raise ControlError("Заключите вводимый текст в одну пару кавычек. Для нескольких действий используйте серию.")
        return validate(dict(action="type", text=value))
    line = " ".join(query.casefold().replace("ё", "е").strip(" .!?").split())
    line = re.sub(r"^нажмите\b", "нажми", line)
    for words, kind in _POINTER_WORDS:
        if match := re.fullmatch(rf"(?:{words})(?: мышкой| мышью)? (?:на |в |по )?{_COORD}", line):
            return validate(dict(action=kind, x=int(match[1]), y=int(match[2])))
    if line in _SHORTCUTS:
        return validate(dict(action="key", keys=_SHORTCUTS[line].split("+")))
    if match := re.fullmatch(r"нажми (?:клавиши |клавишу |сочетание клавиш |стрелку )?(.+)", line):
        chord = re.sub(r"\b(?:page|пейдж) (up|down|ап|даун)\b",
                       lambda m: "pageup" if m[1] in {"up", "ап"} else "pagedown", match[1])
        keys = [_ALIASES.get(k, k) for k in re.split(r"\s*\+\s*|\s+плюс\s+|\s+", chord)]
        if len(keys) == 1 and keys[0] not in _KEYS and not re.fullmatch("[a-z0-9]", keys[0]):
            return None
        if len(keys) > 1 and keys[0] not in {"ctrl", "alt", "win", "shift"} and "+" not in line:
            return None
        return validate(dict(action="key", keys=keys))
    if match := re.fullmatch(rf"перетащи (?:из )?{_COORD} (?:в |на )?{_COORD}", line):
        return validate(dict(action="drag", x=int(match[1]), y=int(match[2]),
                             to_x=int(match[3]), to_y=int(match[4])))
    if match := re.fullmatch(r"(?:прокрути|пролистай) (?:страницу )?(вверх|вниз)(?: (?:на )?(\d{1,2}))?", line):
        amount = int(match[2] or 3) * (1 if match[1] == "вверх" else -1)
        return validate(dict(action="scroll", x=0, y=0, amount=amount))
    return None


def parse_model(raw: str, *, task_windows=0) -> dict:
    def unique(items):
        row = dict(items)
        if len(row) != len(items):
            raise ControlError(_INVALID)
        return row

    try:
        return validate(json.loads(raw, object_pairs_hook=unique), model=True, task_windows=task_windows)
    except (ValueError, RecursionError):
        raise ControlError(_INVALID) from None


def describe(action: dict, *, centre=False) -> str:
    kind = action["action"]
    if kind == "type":
        return "Напечатать «" + action["text"] + "»"
    if kind == "key":
        return "Нажать " + "+".join(action["keys"]).upper()
    if kind == "scroll":
        way = "вверх" if action["amount"] > 0 else "вниз"
        return f"Прокрутить {way} на {abs(action['amount'])}"
    if centre:
        return _NAMES[kind] + " по центру окна"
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
