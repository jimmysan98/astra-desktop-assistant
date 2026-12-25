"""Local, in-memory chat attachments. Never open a path supplied by the chat."""
from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from dataclasses import dataclass, replace
from functools import cache
import io
import math
from pathlib import Path
import re
import threading
import time
import uuid
from zipfile import ZipFile

MAX_BYTES = 8 * 1024 * 1024
MAX_TEXT = 16000
MAX_FILES = 4
_HANDLE_TTL = 30 * 60
_MAX_HANDLES = 12
_MAX_OCR_WORDS = 500
_capture_lock = threading.Lock()
IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
TEXT = {".txt", ".md", ".csv", ".tsv", ".log", ".json", ".xml", ".yaml", ".yml",
        ".py", ".js", ".ts", ".css", ".html", ".sql", ".ini", ".toml", ".cpp", ".cs"}


class FileError(ValueError):
    """A message safe to show in the dashboard."""


@dataclass(frozen=True)
class ScreenView:
    """One in-memory choice. Replacing it revokes captures still in preparation."""
    display_id: str = ""
    cloud: bool = False
    until: float = 0

    @property
    def remaining(self):
        return max(0, math.ceil(self.until - time.monotonic()))


@dataclass(frozen=True)
class Attachment:
    name: str
    text: str
    jpeg: bytes = b""
    note: str = ""
    description: str = ""

    def preview(self, token):
        return dict(token=token, name=self.name, text=self.text, note=self.note,
                    image=base64.b64encode(self.jpeg).decode("ascii") if self.jpeg else "")


class Attachments:
    """Short-lived handles keep file contents out of the WebSocket and history."""
    def __init__(self):
        self.items = OrderedDict()
        self.lock = threading.Lock()

    def _expire(self, now):
        # Entries are inserted in timestamp order under the same lock. Drop
        # expired images on the next access, without a background timer.
        while self.items:
            _, created, _ = next(iter(self.items.values()))
            if now - created <= _HANDLE_TTL:
                break
            self.items.popitem(last=False)

    def put(self, thread_id, file):
        token = uuid.uuid4().hex
        with self.lock:
            now = time.monotonic()
            self._expire(now)
            self.items[token] = (thread_id, now, file)
            while len(self.items) > _MAX_HANDLES:
                self.items.popitem(last=False)
        return token

    def get(self, thread_id, token):
        with self.lock:
            self._expire(time.monotonic())
            entry = self.items.get(token)
            if not entry or entry[0] != thread_id:
                raise FileError("Прикрепите файл заново.")
            return entry[2]

    def clear(self):
        with self.lock:
            self.items.clear()


def _word_centres(lines):
    # Each bounding_rect crosses the WinRT boundary. Stop reading at the
    # model's limit instead of materializing the whole window and slicing it.
    words = []
    for line in lines:
        for word in line.words:
            box = word.bounding_rect
            words.append([word.text, round(box.x + box.width / 2), round(box.y + box.height / 2)])
            if len(words) == _MAX_OCR_WORDS:
                return words
    return words


def _label_centres(lines, label):
    # Match whole words on a single line, without the cloud OCR word limit.
    # Distant controls can be recognised as one line. Never bridge a large gap.
    def token(text):
        return text.casefold().replace("ё", "е").lstrip("«„“\"'([{").rstrip(",.…:;!?»”\"')]}")

    wanted = [token(word) for word in label.split()]
    if not wanted or not all(wanted):
        return []
    centres = []
    for line in lines:
        words = list(line.words)
        tokens = [token(word.text) for word in words]
        for i in range(len(tokens) - len(wanted) + 1):
            if tokens[i:i + len(wanted)] != wanted:
                continue
            boxes = [word.bounding_rect for word in words[i:i + len(wanted)]]
            if any(b.x < a.x or b.x - a.x - a.width > max(a.height, b.height)
                   for a, b in zip(boxes, boxes[1:])):
                continue
            # Aim inside a word, never in the space between two controls.
            box = max(boxes, key=lambda rect: rect.width)
            centres.append((round(box.x + box.width / 2), round(box.y + box.height / 2)))
            if len(centres) == 2:
                return centres
    return centres


@cache
def _ocr_bindings():
    # On Windows the first import of ONNX Runtime 1.22.1 can fail after WinRT
    # OCR initialises. Load the voice binding lazily, before the first OCR call.
    # No VAD session or audio device is opened, and OCR works without the binding.
    try:
        import onnxruntime  # noqa: F401
    except (ImportError, OSError):
        pass
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter
    return Language, BitmapPixelFormat, SoftwareBitmap, OcrEngine, DataWriter


def prepare_ocr():
    """Import only. Don't create WinRT objects, read windows or open devices."""
    try:
        _ocr_bindings()
    except Exception:
        # Optional components can be unavailable. The actual operation will
        # retry the import and report the usual user-facing error.
        pass


async def _ocr(image, *, positions=False, label=None):
    Language, BitmapPixelFormat, SoftwareBitmap, OcrEngine, DataWriter = _ocr_bindings()
    engine = OcrEngine.try_create_from_language(Language("ru")) or OcrEngine.try_create_from_user_profile_languages()
    if not engine:
        return ""
    writer = DataWriter()
    writer.write_bytes(image.convert("L").tobytes())
    with SoftwareBitmap(BitmapPixelFormat.GRAY8, *image.size) as bitmap:
        bitmap.copy_from_buffer(writer.detach_buffer())
        result = await engine.recognize_async(bitmap)
        if label is not None:
            return _label_centres(result.lines, label)
        if positions:
            # Text-only models need word centres in the same pixel grid as the preview.
            return _word_centres(result.lines)
        return "\n".join(line.text for line in result.lines)


def _image(name, image):
    from PIL import Image, ImageOps
    if image.width * image.height > 25_000_000:
        raise FileError("Слишком большое разрешение. Уменьшите изображение до 25 Мп.")
    # Both callers own the temporary image. Avoid copying a full desktop just
    # to discover that there is no EXIF rotation or colour conversion to do.
    ImageOps.exif_transpose(image, in_place=True)
    image.thumbnail((1920, 1920))
    if image.has_transparency_data:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", image.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
    elif image.mode != "RGB":
        image = image.convert("RGB")
    try:
        text = asyncio.run(_ocr(image)).strip()
    except Exception:
        text = ""
    data = io.BytesIO()
    image.save(data, "JPEG", quality=87)
    note = ""
    if len(text) > MAX_TEXT:
        note = "Показаны первые 16 000 знаков."
    return Attachment(name, text[:MAX_TEXT], data.getvalue(), note)


def _wait_for_hide(window):
    """WinForms hides synchronously. Allow the compositor to present that change."""
    handle = 0
    try:
        import ctypes
        import win32gui
        from .window_manager import Win32Utils

        handle = Win32Utils.get_hwnd(window)
        if handle and win32gui.IsWindow(handle) and not win32gui.IsWindowVisible(handle):
            if ctypes.windll.dwmapi.DwmFlush() == 0:
                return
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        pass
    # Retain the previous delay for hosts without a native handle or DWM.
    time.sleep(.18)
    if handle and win32gui.IsWindowVisible(handle):
        raise FileError("Не удалось скрыть окно Астры перед снимком.")


def _visible_dashboard(window):
    """Voice requests must leave a minimized or hidden dashboard as it was."""
    import win32gui
    from .window_manager import Win32Utils
    handle = Win32Utils.get_hwnd(window)
    if handle and win32gui.IsWindowVisible(handle) and not win32gui.IsIconic(handle):
        return window
    return None


def screenshot(window=None, *, display_id="", automatic=False):
    from PIL import ImageGrab
    from . import displays
    # Serialize the short hide/grab/show sequence. OCR can take much longer.
    with _capture_lock:
        if automatic and window:
            window = _visible_dashboard(window)
        if window:
            window.hide()
        try:
            if window:
                _wait_for_hide(window)
            image = displays.grab(display_id) if display_id else ImageGrab.grab()
        finally:
            if window:
                window.show()
    with image:
        return _image("Снимок экрана.jpg", image)


def _docx(data):
    from defusedxml import ElementTree
    with ZipFile(io.BytesIO(data)) as doc:
        with doc.open("word/document.xml") as stream:
            xml = stream.read(4_000_001)
        if len(xml) > 4_000_000:
            raise FileError("Документ слишком большой.")
    root = ElementTree.fromstring(xml)
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    return "\n".join("".join(t.text or "" for t in p.iter(ns+"t")) for p in root.iter(ns+"p"))


def prepare(name, encoded):
    if not isinstance(name, str) or not isinstance(encoded, str) or len(encoded) > (MAX_BYTES+2)//3*4:
        raise FileError("Допустимый размер файла до 8 МБ.")
    name = re.sub(r"[\x00-\x1f]", "", re.split(r"[/\\]", name)[-1])[-160:]
    ext = Path(name).suffix.lower()
    data = base64.b64decode(encoded, validate=True)
    if not data or len(data) > MAX_BYTES:
        raise FileError("Файл пуст или больше 8 МБ.")
    note = ""
    if ext in IMAGE:
        from PIL import Image
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "BMP")) as image:
            return _image(name, image)
    if ext in TEXT:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        elif b"\0" in data:
            raise FileError("Нужен текстовый файл.")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1251")
    elif ext == ".docx":
        text = _docx(data)
    elif ext == ".pdf":
        from pypdf import PdfReader
        doc = PdfReader(io.BytesIO(data))
        if doc.is_encrypted:
            raise FileError("Сначала снимите пароль с PDF.")
        pages = []
        count = 0
        for page in doc.pages:
            if len(pages) == 20 or count >= MAX_TEXT:
                note = "Взят только начальный фрагмент PDF."
                break
            part = page.extract_text() or ""
            pages.append(part)
            count += len(part)
        text = "\n".join(pages)
    else:
        raise FileError("Поддерживаются фото, PDF, DOCX, текст, таблицы CSV и код.")
    text = text.strip()
    if not text:
        raise FileError("Нет доступного текста. Для скана прикрепите фото страницы.")
    if len(text) > MAX_TEXT:
        note = "Взяты первые 16 000 знаков."
    return Attachment(name, text[:MAX_TEXT], note=note)


def screen_request(line):
    line = " ".join(line.lower().replace("ё", "е").split()).strip(" .!?")
    # Match a direct request, never a quote, negation or how-to question.
    line = re.sub(r"^(?:пожалуйста|пж)[, ]+", "", line)
    line = re.sub(r"^(?:пк|на пк|на компьютере|управление пк)[,: ]+", "", line)
    if re.fullmatch(r"(?:(?:снимок|скрин(?: ?шот)?) (?:всего |моего )?экрана|покажи (?:весь )?(?:мой )?экран)", line):
        return True
    if re.fullmatch(
        r"(?:(?:ты )?(?:можешь|сможешь|можно)[, ]+(?:(?:мне|пожалуйста)[, ]+)?сделать|сделай)"
        r"[, ]+(?:(?:мне|пожалуйста|пж)[, ]+){0,2}"
        r"(?:скрин(?: ?шот)?(?: (?:всего |моего )?экрана)?|снимок (?:всего |моего )?экрана)"
        r"(?:[, ]+(?:пожалуйста|пж|сейчас|в чат|и (?:пришли|отправь|покажи|скинь)(?: его)?(?: мне)?(?: в чат)?))*",
        line):
        return True
    return bool(re.fullmatch(
        r"(?:(?:(?:посмотри|глянь|скажи|опиши)[, ]+)?"
        r"(?:что|что за ошибка|какая ошибка)(?: (?:сейчас|у меня|(?:ты )?видишь|видно|происходит|написано|открыто|изображено)){0,3}"
        r" на (?:моем |всем )?экране"
        r"|(?:посмотри(?: на)?|взгляни на|глянь на|проанализируй|опиши|проверь|прочитай)"
        r" (?:весь )?(?:мой )?экран(?: целиком)?"
        r"|(?:(?:сделай|(?:ты )?(?:можешь|сможешь) сделать) (?:скрин(?: ?шот)?|снимок)(?: экрана)?"
        r" и (?:проанализируй|проанализировать|опиши|объясни|разбери|прочитай|скажи)))"
        r"(?:[,:.?! ]+.+)?", line))


def describe_files(files):
    """Run on a worker for local or text-only analysis. Never upload the pixels."""
    from .local_vision import describe_image
    return tuple(replace(f, description=describe_image(f.jpeg)) if f.jpeg and not f.description else f
                 for f in files)


def screen_summary(file):
    """Prioritize a visible error over unrelated menu text in the local reply."""
    lines = [s.strip() for s in file.text.splitlines() if len(s.strip()) > 3 and not re.search(
        r"парол|ключ|секрет|код (?:входа|подтверждения)|password|token|api.key|secret|[A-Za-z0-9_-]{30,}",
        s, re.I)]
    if not lines:
        return file.description or "Не удалось выделить читаемый текст на экране."
    for i, line in enumerate(lines):
        if re.search(r"\b(?:ошибк\w*|сбой|не удалось|недоступ\w*|error|failed|exception|warning)\b", line, re.I):
            return "На экране есть сообщение: " + " ".join(lines[i:i+2])[:220]
    return ("На экране вижу текст: " + " · ".join(lines[:5])[:220]
            + (" " + file.description if file.description else ""))


def local_summary(files):
    parts = []
    for file in files:
        text = file.text[:350] + ("…" if len(file.text) > 350 else "")
        detail = " ".join(filter(None, [file.description, text]))
        parts.append(file.name + " — " + (detail or "Не удалось разобрать содержимое."))
    return "Локальный просмотр. " + "\n".join(parts) + "\nНажмите на вложение для просмотра."
