"""Russian whole-utterance shortcuts. Only fixed targets and explicit user input."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess

from .dialogue_memory import LocalReply


_PROGRAMS = {
    "блокнот": "notepad.exe", "калькулятор": "calc.exe",
    "paint": "mspaint.exe", "диспетчер задач": "taskmgr.exe",
    "панель управления": "control.exe",
}
_APP_LAUNCH = {
    "discord": "Discord", "chrome": "Chrome", "edge": "Edge", "firefox": "Firefox", "steam": "Steam",
}
_FOLDERS = {
    "проводник": "", "загрузки": "Downloads", "документы": "Documents",
    "рабочий стол": "Desktop", "изображения": "Pictures", "музыку": "Music", "видео": "Videos",
}
_PROTOCOLS = {
    "параметры windows": "ms-settings:", "настройки звука": "ms-settings:sound",
    "микшер громкости": "ms-settings:apps-volume", "настройки экрана": "ms-settings:display",
    "настройки bluetooth": "ms-settings:bluetooth", "настройки wi-fi": "ms-settings:network-wifi",
    "настройки принтеров": "ms-settings:printers", "ножницы": "ms-screenclip:",
}
_TITLES = {
    "браузер": "браузер", "браузер по умолчанию": "браузер",
    "браузеров": "браузер", "браузера": "браузер",
    "проводник": "Проводник", "папку загрузок": "загрузки",
    "загрузки": "загрузки", "документы": "документы", "блокнот": "Блокнот",
    "калькулятор": "калькулятор", "пейнт": "Paint", "paint": "Paint",
    "параметры windows": "параметры Windows", "настройки виндовс": "параметры Windows",
    "настройки windows": "параметры Windows", "настройки вай фай": "настройки Wi-Fi",
    "настройки wifi": "настройки Wi-Fi", "настройки wi-fi": "настройки Wi-Fi",
    "настройки блютуз": "настройки Bluetooth", "настройки bluetooth": "настройки Bluetooth",
    "папку музыка": "музыку", "папку видео": "видео", "папку изображения": "изображения",
    "папку документы": "документы",
    "дискорд": "discord", "discord": "discord",
    "хром": "chrome", "google chrome": "chrome", "chrome": "chrome",
    "эдж": "edge", "microsoft edge": "edge", "edge": "edge",
    "фаерфокс": "firefox", "firefox": "firefox",
    "стим": "steam", "steam": "steam",
}
_OPEN = re.compile(
    r"(?:(?:пожалуйста|пж)[, ]+)?"
    r"(?:(?:ты )?(?:можешь|можно|сможешь)[, ]+(?:(?:мне|пожалуйста)[, ]+){0,2}"
    r"(?:открыть|запустить)|открой|включи|запусти)"
    r"[, ]+(?:(?:мне|пожалуйста)[, ]+){0,2}([а-яa-z -]+?)(?:[, ]+пожалуйста)?"
)


def desktop_command(phrase: str) -> dict | None:
    # Do not interpret arbitrary paths, extra words or command-line arguments.
    line = " ".join(phrase.casefold().strip(" .!").split())
    if line.endswith("?") and re.match(r"(?:(?:пожалуйста|пж)[, ]+)?(?:ты )?(?:можешь|можно|сможешь)\b", line):
        line = line[:-1].rstrip()
    if line in {"выдели область экрана", "сделай снимок области экрана"}:
        title = "ножницы"
    else:
        match = _OPEN.fullmatch(line)
        if not match:
            return None
        title = _TITLES.get(match[1], match[1])
        if title in ("музыку", "видео") and "включи" in line.split():
            return None
        if (title != "браузер" and title.lower() not in _PROGRAMS
                and title.lower() not in _FOLDERS and title.lower() not in _PROTOCOLS
                and title.lower() not in _APP_LAUNCH):
            return None
    reply_title = _APP_LAUNCH.get(title.lower(), title)
    return dict(phrase=phrase, action="desktop", target=title.lower(), enabled=True,
                reply=f"Сейчас открою {reply_title}.")


def open_desktop(target: str) -> str:
    if target == "браузер":
        # Launch the user's HTML handler without a shell or any network request.
        from .config import UI_DIR
        path = UI_DIR / "browser_start.html"
    elif target in _APP_LAUNCH:
        from .pc_apps import find_app_executable
        cmd = find_app_executable(target)
        if not cmd:
            return "Не удалось найти приложение на компьютере."
        if len(cmd) == 1:
            os.startfile(cmd[0])
        else:
            subprocess.Popen(
                cmd,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        return "Готово."
    elif target in _FOLDERS:
        path = Path.home() / _FOLDERS[target]
    elif target in _PROGRAMS:
        path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / _PROGRAMS[target]
    elif target in _PROTOCOLS:
        os.startfile(_PROTOCOLS[target])
        return "Готово."
    else:
        raise ValueError("Неизвестная команда рабочего стола.")
    if not path.exists():
        return "Не удалось найти программу или папку в Windows."
    os.startfile(str(path))
    return "Готово."


def pc_status(line, core):
    """Read local status in the pipeline's worker, without invoking a shell."""
    if line in {"какая громкость", "какая сейчас громкость", "уровень громкости"}:
        muted = " Звук отключён." if core.get_mute() else ""
        return LocalReply(f"Громкость {core.get_volume():.0f}%.{muted}")
    if line in {"загрузка пк", "покажи нагрузку", "как загружен компьютер", "состояние компьютера",
                "какая загрузка процессора", "сколько свободно оперативной памяти"}:
        import psutil
        cpu = psutil.cpu_percent(interval=0.15)
        ram = psutil.virtual_memory()
        return LocalReply(f"Процессор загружен на {cpu:.0f}%. "
                          f"Свободно {ram.available / 2**30:.1f} из {ram.total / 2**30:.1f} ГБ оперативной памяти.")
    disk = re.fullmatch(r"сколько (?:свободного места|места|места осталось|свободно места|свободно) "
                        r"на диске(?: ([a-zс]|си|ди):?)?", line)
    if disk:
        letter = disk[1] or Path(os.getenv("SystemRoot", r"C:\Windows")).drive[:1].lower() or "c"
        letter = {"с": "c", "си": "c", "ди": "d"}.get(letter, letter).upper()
        try:
            usage = shutil.disk_usage(letter + ":\\")
        except OSError:
            return f"Диск {letter} недоступен."
        return LocalReply(f"На диске {letter} свободно {usage.free / 2**30:.1f} из {usage.total / 2**30:.1f} ГБ.")
    return None


_LOCAL_QUERY = re.compile(
    r"(?:^|\s)(?:файл(?:а|у|ы|ов|е|ах|ами)?|папк(?:а|и|у|е|ах|ами)|папок|"
    r"документ(?:а|у|ы|ов|е|ах|ами)?|у меня|на (?:диске|компьютере|пк|рабочем столе)|"
    r"(?:в|по) (?:истории|памяти|(?:моих )?чатах|(?:моим )?чатам)|"
    r"в (?:моих )?(?:загрузках|скачанных|изображениях|документах))\b"
    r"|[a-z]:[\\/]|\\\\", re.I,
)
_SEARCH = re.compile(
    r"(?:пожалуйста[, ]+)?"
    r"(?:(?:ты )?(?:можешь|можно|сможешь)[, ]+(?:(?:мне|пожалуйста)[, ]+){0,2}(?:найти|поискать)|"
    r"найди|поищи|ищи|погугли|загугли|посмотри в интернете|(?:выполни )?поиск|узнай в интернете|найти информацию)"
    r"(?:[,: ]+(?P<query>.+))?", re.I,
)
_PREFIX = re.compile(
    r"^(?:(?:пожалуйста|мне|для меня|в интернете|в сети|в гугле|в браузере|"
    r"(?:всю |подробную )?(?:информацию|инфу|сведения))(?=$|[, :])[, : ]*)+", re.I,
)


def search_query(line: str) -> str | None:
    """None is not a search. Empty requests need a topic or a previous turn."""
    line = " ".join(line.strip(" .!?").split())
    match = _SEARCH.fullmatch(line)
    if not match:
        return None
    query = (match["query"] or "").strip()
    query = _PREFIX.sub("", query)
    query = re.sub(r"^(?:о|об|про|по теме)\s+", "", query, flags=re.I).strip(" ,:")
    if _LOCAL_QUERY.search(query):
        return None
    return query


def local_search(line: str) -> bool:
    return bool(_SEARCH.fullmatch(line) and _LOCAL_QUERY.search(line))


_REFERENCE = re.compile(
    r"(?:(?:побольше|больше|подробнее|еще|дополнительно) )?"
    r"(?:(?:о|об|про|по) )?(?:это|этом|нее|него|нем|ней|них|них же|эту тему|этой теме)"
    r"(?: еще| подробнее| побольше| больше)?"
)


def resolve_topic(query: str, previous: list, addressed) -> str:
    """Resolve a reference from an explicit topic, never forward entire previous messages."""
    if not _REFERENCE.fullmatch(query.casefold().replace("ё", "е")):
        return query
    for question, _ in reversed(previous):
        _, line = addressed(question)
        prior = search_query(line)
        if prior and _REFERENCE.fullmatch(prior.casefold().replace("ё", "е")):
            continue
        if prior is None:
            subject = re.fullmatch(r"(?:кто так(?:ой|ая|ие)|что такое|расскажи (?:мне )?(?:о|об|про)) "
                                   r"([\w -]{2,100})[.!?]*", line, re.I)
            prior = subject[1] if subject else ""
        if (not prior or _LOCAL_QUERY.search(prior) or re.search(
                r"\b(?:я|мне|меня|мои|мой|моей|парол\w*|ключ\w*|токен\w*)\b|@|://", prior, re.I)):
            return ""
        return prior
    return ""
