"""Local routing for the desktop command bar. Only user text can name an app."""
from __future__ import annotations

from dataclasses import dataclass
import re
from time import monotonic

from .pc_apps import (
    AppPlan,
    is_browser_exe,
    is_discord_exe,
    normalize_voice_command,
    normalize_window_query,
    parse_app_plan,
    validate_http_url,
)
from .pc_commands import QUOTED, ControlError, label_target, parse_action, split_request


# Each alias is a whole word. Never treat arbitrary text, document titles in
# model replies or executable paths as applications to launch.
_APPS = {
    "блокнот": (r"блокнот(?:а|е)?|notepad", {"notepad"}),
    "калькулятор": (r"калькулятор(?:а|е)?|calculator", {"calculatorapp", "calculator", "calc"}),
    "paint": (r"paint|пейнт(?:а|е)?", {"mspaint"}),
    "проводник": (r"проводник(?:а|е)?", {"explorer"}),
    "браузер": (r"браузер(?:а|е)?|яндекс браузер(?:а|е)?|yandex",
                {"msedge", "chrome", "browser", "firefox", "brave", "opera", "vivaldi", "yandex"}),
    "edge": (r"(?:microsoft )?edge|эдж(?:а|е)?", {"msedge"}),
    "chrome": (r"(?:google )?chrome|хром(?:а|е)?", {"chrome"}),
    "firefox": (r"firefox|фаерфокс(?:а|е)?", {"firefox"}),
    "steam": (r"steam|стим(?:а|е)?", {"steam", "steamwebhelper"}),
    "word": (r"(?:microsoft )?word|ворд(?:а|е)?", {"winword"}),
    "excel": (r"(?:microsoft )?excel|эксел(?:ь|я|е)", {"excel"}),
    "powerpoint": (r"(?:microsoft )?powerpoint|пауэрпоинт(?:а|е)?", {"powerpnt"}),
    "telegram": (r"telegram|телеграмм?(?:а|е)?", {"telegram"}),
    "discord": (r"discord|дискорд(?:а|е)?", {"discord", "discordptb", "discordcanary"}),
    "whatsapp": (r"whatsapp|в[ао]тсап(?:а|е)?", {"whatsapp"}),
    "viber": (r"viber|вайбер(?:а|е)?", {"viber"}),
}
_APP = "(?:" + "|".join(p for p, _ in _APPS.values()) + ")"
_APP_ADJ = (
    r"(?:уже )?(?:открыт(?:ом|ое|ый|ую|ой)|активн(?:ом|ое|ый|ую|ой)|"
    r"текущ(?:ем|ее|ий|ую|ей)|запущенн(?:ом|ое|ый|ую|ой)|"
    r"нов(?:ом|ое|ый|ую|ой)|эт(?:ом|о|от|у|ой)|пуст(?:ом|ое|ой|ую))"
)
_APP_CTX = rf"(?:{_APP_ADJ} ){{0,2}}(?:(?:окн[еоа]|вкладк[еуи]) )?({_APP})"
_LAUNCHABLE = {"блокнот", "калькулятор", "браузер", "paint", "проводник", "discord", "chrome", "edge", "firefox", "steam"}
_OPEN_THEN = re.compile(
    rf"((?:открой|запусти) ({_APP}))(?:\s*,\s*|\s+)(?:(?:и |затем |потом |после этого )+)?"
    r"((?:напиши|напечатай|введи|набери)\b.*|(?:найди|создай|нажми|кликни|нарисуй|"
    r"перейди|покажи|открой|выдели|сделай|посчитай|вычисли|умножь|сложи|раздели|"
    r"вычти|прибавь|запусти|прокрути|вставь|добавь|допиши|впиши|припиши|замени|"
    r"удали|убери|сотри|очисти|исправь|отредактируй|поменяй|серия)\b.+)", re.I)
_VERB = (r"напиши|напечатай|введи|набери|выдели|нажми|кликни|найди|открой|перейди|"
         r"прокрути|пролистай|посмотри|опиши|прочитай|покажи|сделай|замени|перенеси|"
         r"создай|вставь|нарисуй|посчитай|вычисли|умножь|сложи|раздели|подели|вычти|"
         r"прибавь|закрой|запусти|измени|добавь|допиши|впиши|припиши|удали|убери|"
         r"сотри|очисти|исправь|отредактируй|поменяй|выбери|переключи|переключись|"
         r"обнови|перезагрузи|сохрани|разверни|сверни|поставь|отметь|начни|включи|"
         r"выключи|останови|серия|по порядку")
_VERB_IN_APP_VERBS = (
    r"напиши|напечатай|введи|набери|выдели|нажми|кликни|найди|открой|перейди|"
    r"прокрути|пролистай|посмотри|опиши|покажи|сделай|замени|"
    r"создай|нарисуй|посчитай|вычисли|умножь|сложи|раздели|подели|вычти|"
    r"прибавь|закрой|запусти|измени|добавь|допиши|впиши|припиши|удали|убери|"
    r"сотри|очисти|исправь|отредактируй|поменяй|выбери|переключи|переключись|"
    r"обнови|перезагрузи|сохрани|разверни|сверни|поставь|отметь|начни|включи|"
    r"выключи|останови"
)
_OPEN_ANY_THEN = re.compile(
    r"((?:открой|запусти) ([^,\r\n:;!?«»\"“”„]{1,60}?))(?:\s*,\s*|\s+)(?:(?:и|затем|потом|после этого)\s+)+"
    rf"((?:{_VERB})\b.+)",
    re.I,
)
_IN_APP = re.compile(rf"в {_APP_CTX}[,: ]+((?:{_VERB})\b.*)", re.I)
_IN_ANY_APP = re.compile(
    rf"^в (?:{_APP_ADJ} ){{0,2}}(?:(?:окн[еоа]|вкладк[еуи]) )?([^,\r\n:;!?«»\"“”„]{{1,60}}?)[,: ]+((?:{_VERB})\b.*)$",
    re.I,
)
_VERB_IN_APP = re.compile(
    rf"((?:{_VERB_IN_APP_VERBS})(?: [^,\r\n:;!?«»\"“”„]{{1,40}}?)?) в {_APP_CTX}([,: ]+.*|$)",
    re.I,
)
_TASK_PC_PREFIX = re.compile(r"^(?:задач[аи] (?:на|для) пк|задача пк)[,: ]+", re.I)
_TYPE_IN = re.compile(rf"(?:напиши|напечатай|введи|набери)(?: текст)? в ({_APP})[,: ]+(.+)", re.I)
_TYPE_HERE = re.compile(r"(?:напиши|напечатай|введи|набери) (?:сюда|здесь|тут|в это поле|в этом поле)[,: ]+(.+)", re.I)
_DEST = re.compile(rf"(?<!\w)(из|в|во|на|между|и) (?:окн[аое] )?({_APP})(?!\w)", re.I)
_TRANSFER = re.compile(r"^(?:перенеси|скопируй|перепиши|вставь|перемести|сравни|прочитай|возьми)\b", re.I)
_HOW = re.compile(r"^(?:где|как|зачем|почему|какой|какая|какие|что|куда|объясни|подскажи|"
                  r"покажи[, ]+где|покажи[, ]+как|помоги разобраться|подскажи[, ]+где)\b", re.I)
_GUIDE = re.compile(r"(?:покажи[, ]+(?:мне[, ]+)?где(?: находится)?|где(?: здесь| тут)?(?: находится)?|"
                    r"покажи|подсвети|укажи(?: на)?) (?:кнопк[ау]|надпись|пункт|поле|вкладк[ау]|ссылк[ау]|канал) "
                    r"(.{1,100}?)\s*[.!?…]*", re.I)
_GUIDE_WHERE = re.compile(
    r"(?:покажи[, ]+(?:мне[, ]+)?где(?: находится)?|подсвети|укажи на) "
    r"(?:(?:кнопк[ау]|надпись|пункт|поле|вкладк[ау]|ссылк[ау]|канал) )?"
    r"(.{1,100}?)\s*[.!…]*",
    re.I,
)
_NON_GUIDE_LABELS = frozenset({
    "ты", "я", "мы", "он", "она", "оно", "они", "это", "тут", "здесь", "там",
    "окна", "окно", "список окон", "экран", "мой экран", "выделенный текст", "выделение",
})
_GUIDE_VERB_START = re.compile(r"^(?:найти|искать|скачать|открыть|купить|посмотреть|включить|выключить|можно)\b", re.I)
_REFER = re.compile(r"(?:нажми|кликни|щёлкни|щелкни)(?: (?:на (?:не[её]|него|это)|по не[йм]|"
                    r"на (?:эту кнопку|этот пункт)|там|туда|е[её]|его))\s*[.!…]*", re.I)
_LOCAL_VERB = (r"нажми(?:те)?|напечатай|введи|набери(?: текст)?|напиши|прокрути|пролистай|"
               r"выдели вс[её]|скопируй выделенное|перейди в адресную строку|открой новую вкладку")
_BARE_KEY = (r"(?:enter|ввод|энтер|escape|esc|эскейп|tab|таб|space|пробел|backspace|бэкспейс|"
             r"delete|делит|home|хом|end|энд|left|влево|right|вправо|up|вверх|down|вниз|"
             r"pageup|pagedown|f5|(?:ctrl|alt|shift|win|контрол|альт|шифт)\s*\+\s*\S+)")
_LINK = r"(?:(?:и |а )?(?:затем |потом )|и )"
_STEP = re.compile(
    rf"(?:,\s*(?:{_LINK})?|\s+{_LINK})(?=(?:{_LOCAL_VERB})\b|{_BARE_KEY}(?:\s*,\s*|\s+{_LINK}|[.!?]*$))",
    re.I,
)
_SENSITIVE = re.compile(
    r"(?<!\w)(?:отправ(?:ь|ить|ка)|пошли|перешли|опубликуй|опубликовать|удал(?:и|ить|ение)|"
    r"сотри|очисти|подтверди|сохрани|оплат\w*|заплати|закажи|купи|купить|покупк\w*|"
    r"парол\w*|код подтверждения|банковск\w*|send|submit|delete|publish|purchase|pay|password)(?!\w)", re.I)


def app_name(value):
    value = value.strip(' .!?«»"“”')
    return next((name for name, (pattern, _) in _APPS.items() if re.fullmatch(pattern, value, re.I)), None)


def _exe(row):
    return row["app"].casefold().removesuffix(".exe")


def _resolve_installed_app(name):
    if not name or not isinstance(name, str):
        return None
    cleaned = name.strip(' .!?«»"“”„,:')
    if not cleaned or len(cleaned) > 80 or len(cleaned.split()) > 3 or re.search(r"[\\/:\x00]", cleaned):
        return None
    try:
        from .pc_app_discovery import resolve_installed_app
    except ImportError:
        return None
    try:
        entry = resolve_installed_app(cleaned)
    except Exception:
        return None
    return entry if isinstance(entry, dict) and isinstance(entry.get("name"), str) else None


def _match_open_window_app(name, rows):
    try:
        from .pc_app_discovery import match_open_window_app
    except ImportError:
        return []
    try:
        matched = match_open_window_app(name, rows)
    except Exception:
        return []
    return list(matched) if isinstance(matched, list) else []


def _any_in_app(line):
    match = _IN_ANY_APP.fullmatch(line)
    if not match:
        return None
    candidate, rest = match[1].strip(), match[2].strip()
    if entry := _resolve_installed_app(candidate):
        return entry["name"], rest
    return None


def _any_open_then(line):
    match = _OPEN_ANY_THEN.fullmatch(line)
    if not match:
        return None
    open_part, candidate, rest = match[1], match[2].strip(), match[3].strip()
    if entry := _resolve_installed_app(candidate):
        return open_part, entry["name"], rest
    return None


def candidates(rows, name):
    """A browser tab called 'Блокнот' must not impersonate Notepad."""
    cleaned = normalize_window_query(name)
    if key := app_name(cleaned):
        return [row for row in rows if _exe(row) in _APPS[key][1]]
    text = cleaned.strip(' .!?«»"“”„').casefold()
    if not text:
        return []
    def _norm_title(title):
        return normalize_window_query(title).casefold()
    return ([r for r in rows if _exe(r) == text.removesuffix(".exe")]
            or _match_open_window_app(cleaned, rows)
            or [r for r in rows if _norm_title(r["title"]) == text]
            or [r for r in rows if text in _norm_title(r["title"])])


def _without_literals(query):
    return QUOTED.sub(" ", query)


_UNCERTAIN_EDITOR = re.compile(
    r"^(?:(?:(?:добавь|допиши|впиши)(?: (?:вторую|новую|следующую) строку)?"
    r"|(?:замени|поменяй)(?: (?:весь )?текст)?|напечатай|введи|набери|напиши) )?"
    r"(?:в )?(?P<name>бл[оа][кг][ -]?н[оа]т[аеыуи]?)(?=$|[ ,:])",
    re.I,
)


def suggested_editor(line):
    """Propose, never silently substitute, a close ASR match in the destination slot."""
    line = _TASK_PC_PREFIX.sub("", line.strip(), count=1)
    if not (m := _UNCERTAIN_EDITOR.match(line)) or line.endswith("?"):
        return None
    name = m["name"].casefold().replace("ё", "е")
    if name in {"блокнот", "блокноте", "блокнота"}:
        return None
    prefix = line[:m.start("name")]
    if re.fullmatch(r"(?:напечатай|введи|набери|напиши) ", prefix, re.I):
        return None
    if not prefix.casefold().endswith("в "):
        prefix += "в "
    candidate = prefix + "блокноте" + line[m.end("name"):]
    if re.search(r"\b(?:вторую|новую|следующую) строку,? пожалуйста[.!]?$", candidate, re.I):
        candidate = re.sub(r",? пожалуйста[.!]?$", "", candidate, flags=re.I)
    if re.match(r"^(?:в блокноте[ ,:]+)?(?:напечатай|введи|набери|напиши)\b", candidate, re.I):
        request = parse_request(candidate)
        if app_name(request.target or "") != "блокнот" or request.task:
            return None
        try:
            action = parse_action(request.query)
        except ControlError:
            return None
        if action and action["action"] == "type":
            return AppPlan(kind="text_edit", app="блокнот", edit_op="type", text=action["text"])
        return None
    plan = parse_app_plan(candidate)
    if plan and plan.kind == "text_edit" and plan.app == "блокнот":
        return plan
    return None


def natural_request(line):
    """Conservative extra routes for chat/voice. The bar itself is explicit PC mode."""
    line = re.sub(r"^пожалуйста[,\s]+", "", line.strip(), flags=re.I)
    norm = normalize_voice_command(line)
    if guide_label(line) or guide_label(norm):
        return norm
    if _OPEN_THEN.fullmatch(norm):
        return norm
    if parse_app_plan(norm) is not None or suggested_editor(norm) is not None:
        return norm
    if read_question(norm):
        return None
    if _TASK_PC_PREFIX.match(norm):
        return norm
    if (_REFER.fullmatch(norm) or _IN_APP.fullmatch(norm)
            or (_VERB_IN_APP.fullmatch(norm) and not re.search(r"(?<!\w)из\s", _VERB_IN_APP.fullmatch(norm)[1], re.I))
            or _TYPE_IN.fullmatch(norm) or _TYPE_HERE.fullmatch(norm)
            or (_TRANSFER.match(norm) and _DEST.search(_without_literals(norm)))
            or _any_in_app(norm) is not None
            or _any_open_then(norm) is not None):
        return norm
    if re.match(r"^открой (?:вкладку|ссылку)\s+", norm, re.I):
        try:
            if label_target(norm, offline=True) is not None:
                return norm
        except ControlError:
            pass
    return None


def read_question(line):
    return bool(_HOW.match(line) or line.rstrip().endswith("?"))


def guide_label(line):
    match = _GUIDE.fullmatch(line)
    if match:
        label = match[1].strip(' «»"“”„')
        if label and label.isprintable():
            return label
    if line.rstrip().endswith("?"):
        return None
    match = _GUIDE_WHERE.fullmatch(line)
    if match:
        label = match[1].strip(' «»"“”„')
        folded = label.casefold().replace("ё", "е")
        if (label and label.isprintable() and folded not in _NON_GUIDE_LABELS
                and not _GUIDE_VERB_START.match(folded)):
            return label
    return None


def sensitive(line):
    return bool(_SENSITIVE.search(_without_literals(line)))


def _safe_nav_enter(actions, row):
    """Allow Enter only inside a validated Ctrl+L/T/F/K -> type -> Enter plan."""
    if len(actions) != 3:
        return False
    first, second, third = actions
    if first.get("action") != "key" or second.get("action") != "type" or third.get("keys") != ["enter"]:
        return False
    lead = "+".join(first.get("keys", ()))
    text = second.get("text", "")
    exe = _exe(row)
    if lead == "ctrl+f":
        return bool(text.strip())
    if lead == "ctrl+k":
        return bool(text.strip()) and (is_discord_exe(exe) or is_browser_exe(exe))
    if lead in {"ctrl+l", "ctrl+t"} and is_browser_exe(exe):
        if not text.casefold().startswith(("http://", "https://")):
            return False
        return validate_http_url(text) is not None
    return False


def confirm_input(actions, row):
    """Even a literal local shortcut can commit an external operation."""
    safe_enter = _safe_nav_enter(actions, row)
    for action in actions:
        keys = "+".join(action.get("keys", ()))
        if (keys in {"delete", "ctrl+x", "ctrl+v", "ctrl+s", "ctrl+backspace"}
                or (keys == "enter" and not safe_enter
                    and _exe(row) not in {"notepad", "winword", "calculatorapp", "calculator"})):
            return True
    return False


def _typing_step(line, *, explicit=False):
    if m := _TYPE_HERE.fullmatch(line):
        line = "напечатай " + m[1]
    elif explicit or re.match(r'^напиши[ :]+[«"“„]', line, re.I):
        line = re.sub(r"^напиши(?: там| в н[её]м| туда)?(?! сообщение\b)(?=[ :])", "напечатай", line,
                      flags=re.I)
    # A sentence-ending dot outside a quoted payload is not part of the input.
    if (line.endswith(".") and (m := re.fullmatch(r"(?:напечатай|введи|набери)(?: текст)?[ :]+(.+)\.", line, re.I))
            and QUOTED.fullmatch(m[1])):
        line = line[:-1]
    return line


def local_steps(query):
    """A single-app sequence of exact shortcuts. Never split inside a literal."""
    if (not re.match(rf"(?:{_LOCAL_VERB})\b", query, re.I)
            or query.endswith("?") or not _STEP.search(query)):
        return None
    # Mask quoted spans without changing their indices. Reject ambiguous
    # quoting rather than interpreting more of the text as a command.
    masked = QUOTED.sub(lambda m: "_" * len(m[0]), query)
    if re.search('[«»"“”„]', masked):
        raise ControlError("Проверьте кавычки вокруг вводимого текста.")
    steps, start = [], 0
    for match in _STEP.finditer(masked):
        steps.append(query[start:match.start()])
        start = match.end()
    if not steps:
        return None
    steps.append(query[start:])
    if len(steps) > 12:
        raise ControlError("За одну команду можно выполнить до 12 локальных действий.")
    actions = []
    for part in steps:
        part = _typing_step(part.strip(), explicit=True)
        if split_request(part)[2]:
            return None
        action = parse_action(part)
        if (not action and actions and actions[-1]["action"] == "key"
                and re.fullmatch(rf"{_BARE_KEY}[.!]*", part, re.I)):
            action = parse_action("нажми " + part)
        if not action or action["action"] not in ("type", "key", "scroll"):
            return None
        if action["action"] == "type" and re.search('[«»"“”„]', _without_literals(part)):
            return None
        actions.append(action)
    return actions


@dataclass(frozen=True)
class Request:
    target: str | None
    query: str
    task: bool
    launch: str | None = None


def parse_request(line):
    line = _TASK_PC_PREFIX.sub("", normalize_voice_command(line), count=1)
    target, query, task = split_request(line)
    launch = None
    if not target:
        if m := _OPEN_THEN.fullmatch(query):
            known = app_name(m[2])
            entry = _resolve_installed_app(m[2])
            if known in _APPS or entry:
                launch, target, query = m[1], (m[2] if known in _APPS else entry["name"]), m[3]
            else:
                raise ControlError("Откройте приложение и повторите команду в нём.")
        elif m := _IN_APP.fullmatch(query):
            target, query = m[1], m[2]
        elif m := _TYPE_IN.fullmatch(query):
            target, query = m[1], "напечатай " + m[2]
        elif (m := _VERB_IN_APP.fullmatch(query)) and not re.search(r"(?<!\w)из\s", m[1], re.I):
            target, query = m[2], f"{m[1]}{m[3]}".strip()
        elif hit := _any_open_then(query):
            launch, target, query = hit
        elif hit := _any_in_app(query):
            target, query = hit
    if launch:
        query = re.sub(r"^(напечатай|введи|набери) (?:там|в н[её]м|туда)(?=[ :])", r"\1", query,
                       flags=re.I)
    query = _typing_step(query, explicit=bool(target))
    # An explicit task may still be a complete local command. Keep the
    # compound flag so "введи X и нажми …" never becomes literal input.
    return Request(target, query, task or split_request(query)[2], launch)


def window_names(target, query, *, literal=False):
    """Sources precede destinations. Don't interpret a typed string as a grant."""
    names = [target] if target else []
    if not literal:
        text = _without_literals(query)
        transfer = bool(_TRANSFER.match(text))
        mentions = list(_DEST.finditer(text))
        if transfer:
            mentions.sort(key=lambda m: m[1].casefold() != "из")
        for m in mentions:
            if m[1].casefold() in {"и", "между"} and not transfer:
                continue
            name = app_name(m[2])
            if name and all(app_name(n) != name for n in names):
                names.append(name)
        # "Перенеси выделение в Блокнот" needs the current source too.
        if (transfer and not target and len(names) == 1 and mentions
                and mentions[0][1].casefold() in {"в", "во", "на"}):
            names.insert(0, None)
    return names or [None]


def select_windows(rows, active, names, *, limit=8):
    selected = []
    for name in names:
        options = candidates(rows, name) if name else [r for r in rows if r["id"] == active]
        if not options:
            if name:
                raise ControlError(f"Не вижу окно «{name}». Откройте его и повторите команду.")
            raise ControlError("Нет активного приложения. Перейдите в нужное приложение или назовите его в команде.")
        choice = next((r for r in options if r["id"] == active), None)
        if choice is None:
            if len(options) > 1:
                raise ControlError(f"Открыто несколько окон «{name}». Перейдите в нужное и повторите команду.")
            choice = options[0]
        if choice not in selected:
            selected.append(choice)
    if len(selected) > limit:
        raise ControlError(f"За одну задачу можно использовать до {limit} окон.")
    return tuple(selected)


class LiveDesktop:
    """Attached only by the interactive desktop shell, with a visible Stop control."""
    def __init__(self, foreground=lambda: None, make_room=None, offer_permission=None):
        self.foreground = foreground
        self.make_room = make_room
        self.offer_permission = offer_permission
        self._hint = None

    def remember_hint(self, thread_id, row, label):
        # Never store a frame or stale click coordinates in conversational memory.
        self._hint = (monotonic() + 60, thread_id, dict(row), label)

    def follow_hint(self, thread_id, query):
        hint, self._hint = self._hint, None
        if not _REFER.fullmatch(query):
            return None
        if not hint or monotonic() > hint[0] or hint[1] != thread_id:
            raise ControlError("Уточните название кнопки. Например, «Нажми кнопку Поиск».")
        return hint[2:]
