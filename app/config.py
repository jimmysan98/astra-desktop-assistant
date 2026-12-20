"""Astra Desktop Assistant — Application Configuration & Paths.

Module: astra_assistant.app.config
Reference Specification: ORIGINAL_REQUEST.md (R2), PROJECT.md (Feature 7, Feature 8, Feature 10)
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Directory & Asset Paths
# ---------------------------------------------------------------------------
import sys

if getattr(sys, "frozen", False):
    bundle_dir = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    if (bundle_dir / "ui").exists():
        PROJECT_ROOT = bundle_dir
    elif (bundle_dir / "astra_assistant" / "ui").exists():
        PROJECT_ROOT = bundle_dir / "astra_assistant"
    elif (Path(sys.executable).parent / "ui").exists():
        PROJECT_ROOT = Path(sys.executable).parent
    else:
        PROJECT_ROOT = bundle_dir
    APP_DIR = PROJECT_ROOT / "app"
    WORKSPACE_ROOT = PROJECT_ROOT.parent
else:
    APP_DIR = Path(__file__).resolve().parent
    PROJECT_ROOT = APP_DIR.parent
    WORKSPACE_ROOT = PROJECT_ROOT.parent

UI_DIR = PROJECT_ROOT / "ui"
AVATAR_DIR = UI_DIR / "avatar"
DASHBOARD_DIR = UI_DIR / "dashboard"
VENDOR_DIR = UI_DIR / "vendor"

AVATAR_HTML = AVATAR_DIR / "avatar.html"
DASHBOARD_HTML = DASHBOARD_DIR / "dashboard.html"
FLOW_EDITOR_HTML = DASHBOARD_DIR / "flow_editor.html"

MODELS_DIR = AVATAR_DIR / "assets" / "models"
AVATAR_VRM = MODELS_DIR / "White_Haired_Girl.vrm"

RESOURCES_DIR = PROJECT_ROOT / "resources"
VOICES_DIR = RESOURCES_DIR / "voices"
COMMANDS_DIR = RESOURCES_DIR / "commands"
VOSK_DIR = RESOURCES_DIR / "vosk" / "vosk-model-small-ru-0.22"

USER_CONFIG_FILE = Path.home() / ".astra_assistant" / "config.json"


# ---------------------------------------------------------------------------
# Default Hotkey Definitions (Win32 Virtual Key & Modifiers)
# ---------------------------------------------------------------------------
# Win32 Modifier bitmasks:
# MOD_ALT = 0x0001, MOD_CONTROL = 0x0002, MOD_SHIFT = 0x0004, MOD_WIN = 0x0008, MOD_NOREPEAT = 0x4000
MOD_ALT: int = 0x0001
MOD_CONTROL: int = 0x0002
MOD_SHIFT: int = 0x0004
MOD_WIN: int = 0x0008
MOD_NOREPEAT: int = 0x4000

# Default toggle hotkey: Ctrl + Alt + A
DEFAULT_HOTKEY_MODIFIERS: int = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT  # 0x4003
DEFAULT_HOTKEY_VK: int = 0x41  # 'A'
DEFAULT_HOTKEY_STRING: str = "Ctrl+Alt+A"


# ---------------------------------------------------------------------------
# Window Configuration Settings
# ---------------------------------------------------------------------------
@dataclass
class WindowSettings:
    """Window dimensions, styling, and behavior parameters."""
    title: str
    width: int
    height: int
    min_size: Tuple[int, int]
    frameless: bool
    transparent: bool
    on_top: bool
    resizable: bool
    easy_drag: bool = True


DEFAULT_AVATAR_WINDOW = WindowSettings(
    title="Astra - Avatar Overlay",
    width=420,
    height=600,
    min_size=(48, 64),
    frameless=True,
    transparent=True,
    on_top=True,
    resizable=False,
    easy_drag=True,
)

DEFAULT_DASHBOARD_WINDOW = WindowSettings(
    title="Astra - Control Center & Flow Editor",
    width=1080,
    height=720,
    min_size=(940, 620),
    frameless=True,
    transparent=False,
    on_top=False,
    resizable=True,
    easy_drag=False,
)


# ---------------------------------------------------------------------------
# Pre-configured Default Automation Workflows (DAGs)
# ---------------------------------------------------------------------------
DEFAULT_WORKFLOWS: List[Dict[str, Any]] = [
    {
        "id": "scenario_morning",
        "name": "Morning Briefing",
        "group": "Продуктивность",
        "enabled": True,
        "nodes": [
            {
                "id": "node_1",
                "type": "trigger",
                "category": "system",
                "action": "on_hotkey",
                "params": {"shortcut": "Ctrl+Alt+A"},
                "position": {"x": 160, "y": 40},
            },
            {
                "id": "node_2",
                "type": "action",
                "category": "telemetry",
                "action": "check_hardware",
                "params": {"metrics": ["cpu", "ram", "gpu"]},
                "position": {"x": 160, "y": 160},
            },
            {
                "id": "node_3",
                "type": "action",
                "category": "speech",
                "action": "speak",
                "params": {"text": "Доброе утро! Все системы работают в штатном режиме."},
                "position": {"x": 160, "y": 280},
            },
        ],
        "edges": [
            {"id": "edge_1_2", "from": "node_1", "to": "node_2", "handle": "default"},
            {"id": "edge_2_3", "from": "node_2", "to": "node_3", "handle": "default"},
        ],
    },
    {
        "id": "scenario_hardware_alert",
        "name": "Hardware Alert",
        "group": "Мониторинг",
        "enabled": True,
        "nodes": [
            {
                "id": "t1",
                "type": "trigger",
                "category": "telemetry",
                "action": "check_hardware",
                "params": {"metric": "cpu", "threshold": 85.0},
                "position": {"x": 160, "y": 40},
            },
            {
                "id": "c1",
                "type": "condition",
                "category": "system",
                "action": "variable_equals",
                "params": {"var_name": "cpu_high", "expected": True},
                "position": {"x": 160, "y": 160},
            },
            {
                "id": "a_warn",
                "type": "action",
                "category": "speech",
                "action": "speak",
                "params": {"text": "Внимание! Обнаружена повышенная нагрузка на процессор."},
                "position": {"x": 40, "y": 280},
            },
            {
                "id": "a_notify",
                "type": "action",
                "category": "system",
                "action": "notification",
                "params": {"title": "Astra Telemetry", "message": "Зафиксирован скачок нагрузки CPU выше 85%."},
                "position": {"x": 280, "y": 280},
            },
        ],
        "edges": [
            {"id": "e1", "from": "t1", "to": "c1", "handle": "default"},
            {"id": "e2", "from": "c1", "to": "a_warn", "handle": "true"},
            {"id": "e3", "from": "c1", "to": "a_notify", "handle": "true"},
        ],
    },
    {
        "id": "scenario_focus_mode",
        "name": "Focus Mode",
        "group": "Продуктивность",
        "enabled": True,
        "nodes": [
            {
                "id": "t1",
                "type": "trigger",
                "category": "system",
                "action": "on_hotkey",
                "params": {"shortcut": "Ctrl+Shift+F"},
                "position": {"x": 160, "y": 40},
            },
            {
                "id": "a1",
                "type": "action",
                "category": "system",
                "action": "notification",
                "params": {
                    "title": "Astra",
                    "message": "Режим фокуса активирован. Фоновые уведомления приглушены.",
                },
                "position": {"x": 160, "y": 160},
            },
            {
                "id": "a2",
                "type": "action",
                "category": "speech",
                "action": "speak",
                "params": {"text": "Режим фокуса включен. Желаю продуктивной работы!"},
                "position": {"x": 160, "y": 280},
            },
        ],
        "edges": [
            {"id": "e1", "from": "t1", "to": "a1", "handle": "default"},
            {"id": "e2", "from": "a1", "to": "a2", "handle": "default"},
        ],
    },
]


# ---------------------------------------------------------------------------
# Global Application Configuration Class
# ---------------------------------------------------------------------------
@dataclass
class AppConfig:
    """Master application configuration dataclass."""
    app_name: str = "Astra Desktop Assistant"
    version: str = "0.1.0"
    hotkey_shortcut: str = DEFAULT_HOTKEY_STRING
    DEFAULT_HOTKEY_MODIFIERS: int = DEFAULT_HOTKEY_MODIFIERS
    DEFAULT_HOTKEY_VK: int = DEFAULT_HOTKEY_VK
    hotkey_modifiers: int = DEFAULT_HOTKEY_MODIFIERS
    hotkey_vk: int = DEFAULT_HOTKEY_VK
    click_through_on_start: bool = False
    telemetry_interval_ms: int = 1000
    voice_id: str = "xenia"
    mode: str = "chat"
    theme: str = "obsidian"
    tts_rate: float = 1.0
    vrm_model_path: str = str(AVATAR_VRM)
    assistant_persona: str = "hybrid"  # "astra" | "jarvis" | "hybrid"
    jarvis_voice_pack: str = "jarvis-howdy"
    offline_stt_enabled: bool = False
    vosk_model_path: str = str(VOSK_DIR)
    avatar_window: WindowSettings = field(default_factory=lambda: DEFAULT_AVATAR_WINDOW)
    dashboard_window: WindowSettings = field(default_factory=lambda: DEFAULT_DASHBOARD_WINDOW)
    workflows: List[Dict[str, Any]] = field(default_factory=lambda: list(DEFAULT_WORKFLOWS))

    def to_dict(self) -> Dict[str, Any]:
        """Serialize configuration to standard dictionary."""
        data = asdict(self)
        data["avatar_window"] = asdict(self.avatar_window)
        data["dashboard_window"] = asdict(self.dashboard_window)
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> AppConfig:
        """Construct AppConfig from dictionary."""
        cfg = cls()
        if not data or not isinstance(data, dict):
            return cfg

        for key, val in data.items():
            if key == "avatar_window" and isinstance(val, dict):
                cfg.avatar_window = WindowSettings(**val)
            elif key == "dashboard_window" and isinstance(val, dict):
                cfg.dashboard_window = WindowSettings(**val)
            elif hasattr(cfg, key):
                setattr(cfg, key, val)
        return cfg

    def save(self, target_path: Optional[Path] = None) -> None:
        """Persist configuration to JSON file."""
        path = target_path or USER_CONFIG_FILE
        from tempfile import NamedTemporaryFile
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as stream:
            tmp = Path(stream.name)
            json.dump(self.to_dict(), stream, ensure_ascii=False, indent=2)
        try:
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)

    @classmethod
    def load(cls, target_path: Optional[Path] = None) -> AppConfig:
        """Load configuration from JSON file or fall back to defaults."""
        path = target_path or USER_CONFIG_FILE
        if path.exists() and path.is_file():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return cls.from_dict(data)
            except Exception as e:
                print(f"[AstraConfig] Warning: Failed to load config from {path}: {e}")
        return cls()


# Default singleton instance
config = AppConfig.load()
