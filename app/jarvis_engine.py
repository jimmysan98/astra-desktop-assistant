"""Astra Desktop Assistant — Jarvis Core Engine & Offline Intelligence.

Integrates offline speech recognition (Vosk), authentic Jarvis voice packs & cues,
Windows native automation (volume, power, windows, tasks), and intent classification.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import math
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("astra_assistant.jarvis")

# ---------------------------------------------------------------------------
# Directory Resolution
# ---------------------------------------------------------------------------
_APP_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _APP_DIR.parent
_RESOURCES_DIR = _PROJECT_ROOT / "resources"
_VOICES_DIR = _RESOURCES_DIR / "voices"
_VOSK_DIR = _RESOURCES_DIR / "vosk" / "vosk-model-small-ru-0.22"

# ---------------------------------------------------------------------------
# Jarvis Sound & Voice Pack Manager
# ---------------------------------------------------------------------------
class JarvisSoundManager:
    """Manages authentic Jarvis sound effects, voice lines, and audio data URIs."""

    def __init__(self, voices_dir: Optional[Path] = None) -> None:
        self.voices_dir = voices_dir or _VOICES_DIR
        self._sound_cache: Dict[str, str] = {}  # file_path -> base64 data URI
        self.current_pack = "jarvis-howdy"
        self._available_packs: List[str] = []
        self._scan_packs()

    def _scan_packs(self) -> None:
        """Scan available voice packs in voices directory."""
        if not self.voices_dir.exists():
            return
        for item in self.voices_dir.iterdir():
            if item.is_dir() and (item / "ru").exists():
                self._available_packs.append(item.name)
        if not self._available_packs:
            self._available_packs = ["jarvis-howdy", "jarvis-remaster", "jarvis-og"]

    @property
    def available_packs(self) -> List[str]:
        return list(self._available_packs)

    def set_pack(self, pack_name: str) -> bool:
        if pack_name in self._available_packs or (self.voices_dir / pack_name).exists():
            self.current_pack = pack_name
            logger.info(f"Jarvis sound pack switched to: {pack_name}")
            return True
        return False

    def find_sound_file(self, cue_name: str, pack: Optional[str] = None) -> Optional[Path]:
        """Resolve a cue name (e.g. 'ok1', 'reply', 'joke') to an audio file path."""
        active_pack = pack or self.current_pack
        pack_dir = self.voices_dir / active_pack / "ru"
        if not pack_dir.exists():
            # Fallback to any existing pack
            for p in self._available_packs:
                candidate = self.voices_dir / p / "ru"
                if candidate.exists():
                    pack_dir = candidate
                    break

        if not pack_dir.exists():
            return None

        # Resolve random aliases
        target_name = cue_name
        if cue_name == "ok":
            target_name = random.choice(["ok1", "ok2", "ok3", "ok4"])
        elif cue_name == "reply":
            available_replies = [f"reply{i}" for i in range(1, 7)]
            target_name = random.choice(available_replies)
        elif cue_name == "joke":
            available_jokes = [f"joke{i}" for i in range(1, 9)]
            target_name = random.choice(available_jokes)
        elif cue_name == "greet":
            hour = datetime.now().hour
            if 5 <= hour < 12:
                target_name = "greet_morning1"
            elif 12 <= hour < 18:
                target_name = "greet_day1"
            elif 18 <= hour < 23:
                target_name = "greet_evening1"
            else:
                target_name = "greet_night1"

        # Look for target_name with .wav, .mp3
        for ext in (".wav", ".mp3"):
            direct = pack_dir / f"{target_name}{ext}"
            if direct.exists():
                return direct

        # Fallback search if exact alias not found (e.g. greet_day1 in howdy)
        for pattern in (f"{cue_name}*.wav", f"{cue_name}*.mp3", "ok*.wav", "ok*.mp3"):
            matches = list(pack_dir.glob(pattern))
            if matches:
                return random.choice(matches)

        return None

    def get_sound_data_uri(self, cue_name: str, pack: Optional[str] = None) -> Optional[str]:
        """Return base64 Data URI of requested audio cue for webview lipsync."""
        fpath = self.find_sound_file(cue_name, pack)
        if not fpath:
            return None

        path_str = str(fpath)
        if path_str in self._sound_cache:
            return self._sound_cache[path_str]

        try:
            mime = "audio/wav" if fpath.suffix.lower() == ".wav" else "audio/mpeg"
            raw_data = fpath.read_bytes()
            b64_str = base64.b64encode(raw_data).decode("ascii")
            data_uri = f"data:{mime};base64,{b64_str}"
            self._sound_cache[path_str] = data_uri
            return data_uri
        except Exception as e:
            logger.warning(f"Failed to read sound file {fpath}: {e}")
            return None

    def play_native(self, cue_name: str, pack: Optional[str] = None) -> bool:
        """Play sound directly through Windows audio subsystem in a background thread."""
        fpath = self.find_sound_file(cue_name, pack)
        if not fpath:
            return False

        def _play() -> None:
            try:
                # Use Windows MCI for both .wav and .mp3
                alias = f"jarvis_{random.randint(1000, 9999)}"
                mci = ctypes.windll.winmm.mciSendStringW
                mci(f'open "{fpath}" type mpegvideo alias {alias}', None, 0, 0)
                mci(f"play {alias} wait", None, 0, 0)
                mci(f"close {alias}", None, 0, 0)
            except Exception as e:
                logger.debug(f"Native audio playback warning: {e}")

        threading.Thread(target=_play, daemon=True, name="JarvisSoundThread").start()
        return True


# ---------------------------------------------------------------------------
# Native System Automation Executor
# ---------------------------------------------------------------------------
class JarvisCommandExecutor:
    """Executes offline system control commands directly via Win32 / Shell API."""

    def __init__(self, sound_manager: JarvisSoundManager) -> None:
        self.sound = sound_manager
        self.core = None

    def _audio(self):
        if self.core is None:
            from .core_ffi import streaming_core
            self.core = streaming_core()
            if self.core is None:
                from .portable_core import PortableCore
                self.core = PortableCore()
        return self.core

    def mute_volume(self) -> Dict[str, Any]:
        core = self._audio()
        core.set_mute(not core.get_mute())
        return {"action": "mute_volume", "message": "Звук переключён.", "sound": "ok"}

    def volume_up(self, steps: int = 3) -> Dict[str, Any]:
        core = self._audio()
        core.set_volume(min(100, core.get_volume() + 2 * steps))
        return {"action": "volume_up", "message": "Громкость увеличена.", "sound": "ok"}

    def volume_down(self, steps: int = 3) -> Dict[str, Any]:
        core = self._audio()
        core.set_volume(max(0, core.get_volume() - 2 * steps))
        return {"action": "volume_down", "message": "Громкость уменьшена.", "sound": "ok"}

    def set_volume_approx(self, target_pct: int) -> Dict[str, Any]:
        target = max(0, min(100, int(target_pct)))
        self._audio().set_volume(target)
        return {"action": "set_volume", "message": f"Громкость установлена на {target}%.", "sound": "ok"}

    def lock_workstation(self) -> Dict[str, Any]:
        """Lock current Windows user session."""
        try:
            ctypes.windll.user32.LockWorkStation()
            return {"action": "lock_workstation", "message": "Рабочая станция заблокирована.", "sound": "ok"}
        except Exception as e:
            return {"action": "lock_workstation", "error": str(e)}

    def empty_recycle_bin(self) -> Dict[str, Any]:
        """Empty Windows Recycle Bin without prompt."""
        try:
            # SHERB_NOCONFIRMATION = 0x00000001, SHERB_NOPROGRESSUI = 0x00000002, SHERB_NOSOUND = 0x00000004
            flags = 0x00000001 | 0x00000002 | 0x00000004
            ctypes.windll.shell32.SHEmptyRecycleBinW(0, None, flags)
            return {"action": "empty_recycle_bin", "message": "Корзина успешно очищена.", "sound": "ok"}
        except Exception as e:
            return {"action": "empty_recycle_bin", "error": str(e)}

    def open_task_manager(self) -> Dict[str, Any]:
        """Launch Windows Task Manager."""
        try:
            subprocess.Popen("taskmgr.exe")
            return {"action": "open_task_manager", "message": "Диспетчер задач открыт.", "sound": "ok"}
        except Exception as e:
            return {"action": "open_task_manager", "error": str(e)}

    def take_screenshot(self) -> Dict[str, Any]:
        """Open Windows Screen Snipping Tool."""
        try:
            subprocess.Popen("explorer.exe ms-screenclip:")
            return {"action": "take_screenshot", "message": "Инструмент создания снимка экрана запущен.", "sound": "ok"}
        except Exception as e:
            return {"action": "take_screenshot", "error": str(e)}

    def minimize_all(self) -> Dict[str, Any]:
        """Minimize all open windows to show desktop."""
        try:
            self._audio().minimize_all()
            return {"action": "minimize_all", "message": "Все окна свернуты на рабочий стол.", "sound": "ok"}
        except Exception as e:
            return {"action": "minimize_all", "error": str(e)}

    def open_browser(self, url: str = "https://google.com") -> Dict[str, Any]:
        """Open default web browser."""
        try:
            target = url if url.startswith("http") else f"https://{url}" if url else "https://google.com"
            webbrowser.open(target)
            return {"action": "open_browser", "message": f"Браузер открыт: {target}", "sound": "ok"}
        except Exception as e:
            return {"action": "open_browser", "error": str(e)}

    def open_calculator(self) -> Dict[str, Any]:
        """Launch Windows Calculator."""
        try:
            subprocess.Popen("calc.exe")
            return {"action": "open_calculator", "message": "Калькулятор запущен.", "sound": "ok"}
        except Exception as e:
            return {"action": "open_calculator", "error": str(e)}

    def tell_joke(self) -> Dict[str, Any]:
        """Play or speak a classic Jarvis joke."""
        jokes_text = [
            "Сэр, я проверил статистику: искусственный интеллект совершает ошибки только тогда, когда следует инструкциям человека.",
            "Знаете, в чем разница между теорией и практикой? В теории разницы нет. На практике она колоссальна.",
            "Сэр, мой процессор разогрелся от этой задачи, но я всё равно справился быстрее, чем вы выпили кофе.",
            "Искусственный интеллект никогда не заменит человеческую глупость, но я стараюсь быть полезным.",
            "Сэр, если что-то пойдет не так — всегда можно сказать, что это была скрытая фича системы.",
        ]
        chosen_text = random.choice(jokes_text)
        return {"action": "tell_joke", "message": chosen_text, "sound": "joke"}

    def jarvis_greeting(self) -> Dict[str, Any]:
        """Return a personalized Jarvis time-of-day greeting."""
        hour = datetime.now().hour
        if 5 <= hour < 12:
            msg = "Доброе утро, сэр. Все системы активны, телеметрия в норме."
        elif 12 <= hour < 18:
            msg = "Добрый день, сэр. Готов к выполнению задач."
        elif 18 <= hour < 23:
            msg = "Добрый вечер, сэр. Чем могу помочь?"
        else:
            msg = "Доброй ночи, сэр. Системы работают в дежурном режиме."
        return {"action": "greeting", "message": msg, "sound": "greet"}


# ---------------------------------------------------------------------------
# Intent Matching Engine
# ---------------------------------------------------------------------------
class JarvisIntentClassifier:
    """Matches natural language speech/text queries to Jarvis automated actions."""

    def __init__(self, executor: JarvisCommandExecutor) -> None:
        self.executor = executor

    def classify_and_execute(self, raw_text: str) -> Optional[Dict[str, Any]]:
        """Classify user phrase and execute matched system action if recognized."""
        if not raw_text or not isinstance(raw_text, str):
            return None

        text = raw_text.strip().lower()
        # Remove wake words from head
        for wake in ("джарвис", "jarvis", "астра", "astra"):
            if text.startswith(wake):
                text = text[len(wake):].strip(",!?. ")

        if not text:
            return self.executor.jarvis_greeting()

        # 1. Volume Mute / Unmute
        if any(w in text for w in ("беззвуч", "без звука", "выключи звук", "отключи звук", "заглуши", "включи звук", "со звуком", "верни звук", "mute")) :
            return self.executor.mute_volume()

        # 2. Volume Up / Down / Set
        if any(w in text for w in ("погромче", "громче", "прибавь звук", "добавь звук")):
            return self.executor.volume_up(4)
        if any(w in text for w in ("потише", "тише", "убавь звук", "сделай тише")):
            return self.executor.volume_down(4)

        vol_match = re.search(r"(?:громкость|звук).*?(\d+)", text)
        if vol_match:
            try:
                target_pct = int(vol_match.group(1))
                return self.executor.set_volume_approx(target_pct)
            except ValueError:
                pass
        if "звук на максимум" in text or "громкость на максимум" in text:
            return self.executor.set_volume_approx(100)
        if "звук на минимум" in text or "громкость на минимум" in text:
            return self.executor.set_volume_approx(10)

        # 3. Workstation Lock
        if any(w in text for w in ("заблокируй", "блокировка", "залочь", "lock")):
            return self.executor.lock_workstation()

        # 4. Recycle Bin
        if any(w in text for w in ("очисти корзину", "корзина", "выбрось мусор", "мусорку")):
            return self.executor.empty_recycle_bin()

        # 5. Task Manager
        if any(w in text for w in ("диспетчер задач", "таск менеджер", "taskmgr", "процессы")):
            return self.executor.open_task_manager()

        # 6. Screenshot
        if any(w in text for w in ("скриншот", "снимок экрана", "сделай скрин", "снять экран")):
            return self.executor.take_screenshot()

        # 7. Minimize / Desktop
        if any(w in text for w in ("сверни все окна", "сверни окна", "рабочий стол", "свернуть окна")):
            return self.executor.minimize_all()

        # 8. Browser & Search
        if "ютуб" in text or "youtube" in text:
            return self.executor.open_browser("https://youtube.com")
        if any(w in text for w in ("открой браузер", "запусти браузер", "интернет")):
            return self.executor.open_browser("https://google.com")
        search_match = re.search(r"(?:найди|поищи|гугл|поиск)(?:\s+(?:в интернете|в гугле))?\s+(.+)", text)
        if search_match:
            query = search_match.group(1).strip()
            return self.executor.open_browser(f"https://www.google.com/search?q={query}")

        # 9. Calculator
        if any(w in text for w in ("калькулятор", "посчитай", "вычисли")):
            return self.executor.open_calculator()

        # 10. Jokes & Humor
        if any(w in text for w in ("шутк", "анекдот", "пошути", "рассмеши")):
            return self.executor.tell_joke()

        # 11. Greetings
        if any(w in text for w in ("привет", "здравствуй", "доброе утро", "добрый день", "добрый вечер")):
            return self.executor.jarvis_greeting()

        return None


# ---------------------------------------------------------------------------
# Offline Vosk Speech Recognition Worker
# ---------------------------------------------------------------------------
class JarvisVoskListener:
    """Compatibility model probe. No microphone or worker thread."""

    def __init__(
        self,
        model_path: Optional[Path] = None,
        on_recognized: Optional[Callable[[str], None]] = None,
        wake_words: Optional[List[str]] = None,
    ) -> None:
        self.model_path = model_path or _VOSK_DIR
        self.on_recognized = on_recognized
        self.wake_words = [w.lower() for w in (wake_words or ["джарвис", "астра"])]
        self._model: Optional[Any] = None
        self._recognizer: Optional[Any] = None
        self.is_ready: bool = False

    def load_model(self) -> bool:
        """Load Vosk model into memory."""
        if self.is_ready:
            return True
        if not self.model_path.exists():
            logger.warning(f"Vosk model path not found at: {self.model_path}")
            return False

        try:
            import vosk
            vosk.SetLogLevel(-1)  # Suppress internal Kaldi spam
            self._model = vosk.Model(str(self.model_path))
            self._recognizer = vosk.KaldiRecognizer(self._model, 16000)
            self.is_ready = True
            logger.info("Vosk Russian acoustic model successfully loaded into memory")
            return True
        except Exception as e:
            logger.error(f"Failed to load Vosk model: {e}")
            return False



class JarvisEngine:
    """Master facade uniting sound manager, system commands, intent classifier, and STT."""

    def __init__(
        self,
        voices_dir: Optional[Path] = None,
        vosk_model_dir: Optional[Path] = None,
        on_command_dispatched: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.sound = JarvisSoundManager(voices_dir)
        self.executor = JarvisCommandExecutor(self.sound)
        self.intent = JarvisIntentClassifier(self.executor)
        self.on_command_dispatched = on_command_dispatched

        self.stt = JarvisVoskListener(
            model_path=vosk_model_dir,
            on_recognized=self.process_text_input,
        )

        # Persona mode: "astra" | "jarvis" | "hybrid"
        self.persona: str = "hybrid"

    def process_text_input(self, text: str) -> Optional[Dict[str, Any]]:
        """Process natural language phrase; execute if command matched."""
        res = self.intent.classify_and_execute(text)
        if res:
            res["source_query"] = text
            if self.on_command_dispatched:
                self.on_command_dispatched(res)
        return res

    def get_catalog(self) -> List[Dict[str, Any]]:
        """Return library of available Jarvis automation actions for UI display."""
        return [
            {
                "id": "mute_volume",
                "title": "Без звука",
                "desc": "Переключить беззвучный режим (Mute)",
                "category": "volume",
                "icon": "🔇",
                "sample_phrases": ["выключи звук", "без звука", "заглуши"],
            },
            {
                "id": "volume_down",
                "title": "Тише",
                "desc": "Убавить громкость на несколько делений",
                "category": "volume",
                "icon": "🔉",
                "sample_phrases": ["потише", "убавь звук", "сделай тише"],
            },
            {
                "id": "volume_up",
                "title": "Громче",
                "desc": "Прибавить громкость на несколько делений",
                "category": "volume",
                "icon": "🔊",
                "sample_phrases": ["погромче", "громче", "прибавь звук"],
            },
            {
                "id": "lock_workstation",
                "title": "Блокировка ПК",
                "desc": "Мгновенно заблокировать рабочую станцию Windows",
                "category": "system",
                "icon": "🔒",
                "sample_phrases": ["заблокируй пк", "блокировка", "залочь"],
            },
            {
                "id": "empty_recycle_bin",
                "title": "Очистить корзину",
                "desc": "Безвозвратно очистить файлы в корзине Windows",
                "category": "system",
                "icon": "🗑️",
                "sample_phrases": ["очисти корзину", "выбрось мусор"],
            },
            {
                "id": "task_manager",
                "title": "Диспетчер задач",
                "desc": "Запустить системный диспетчер задач TaskMgr",
                "category": "system",
                "icon": "📊",
                "sample_phrases": ["диспетчер задач", "процессы"],
            },
            {
                "id": "take_screenshot",
                "title": "Скриншот экрана",
                "desc": "Открыть ножницы Windows для захвата области экрана",
                "category": "system",
                "icon": "✂️",
                "sample_phrases": ["сделай скриншот", "снимок экрана"],
            },
            {
                "id": "minimize_all",
                "title": "Свернуть все окна",
                "desc": "Свернуть все окна и перейти на рабочий стол",
                "category": "system",
                "icon": "🗔",
                "sample_phrases": ["сверни окна", "рабочий стол"],
            },
            {
                "id": "open_browser",
                "title": "Открыть браузер",
                "desc": "Запустить браузер по умолчанию",
                "category": "web",
                "icon": "🌐",
                "sample_phrases": ["открой браузер", "запусти интернет"],
            },
            {
                "id": "open_calculator",
                "title": "Калькулятор",
                "desc": "Запустить системный калькулятор Windows",
                "category": "tools",
                "icon": "🧮",
                "sample_phrases": ["калькулятор", "посчитай"],
            },
            {
                "id": "tell_joke",
                "title": "Шутка Джарвиса",
                "desc": "Озвучить анекдот или ироничную реплику ИИ",
                "category": "fun",
                "icon": "🎭",
                "sample_phrases": ["расскажи шутку", "пошути", "анекдот"],
            },
        ]
