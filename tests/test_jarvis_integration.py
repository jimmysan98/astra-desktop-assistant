"""Astra Desktop Assistant — Tests for Jarvis Offline Engine Integration."""

import os
import sys
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

# Add project root to sys.path
PROJECT_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = PROJECT_DIR.parent
if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from astra_assistant.app.jarvis_engine import (
    JarvisCommandExecutor,
    JarvisEngine,
    JarvisIntentClassifier,
    JarvisSoundManager,
)
from astra_assistant.app.bridge import AstraBridge


class MockWindow:
    def __init__(self, name: str) -> None:
        self.name = name
        self.evaluated_scripts = []

    def evaluate_js(self, script: str) -> None:
        self.evaluated_scripts.append(script)


class TestJarvisIntegration(unittest.TestCase):
    """Test suite covering Jarvis sound manager, commands, intent matcher, and bridge."""

    @classmethod
    def setUpClass(cls):
        # These cases exercise the parser. Never issue workstation, audio,
        # screenshot or recycle-bin commands on the machine running pytest.
        for action in ("mute_volume", "volume_up", "volume_down", "set_volume_approx",
                       "lock_workstation", "empty_recycle_bin", "open_task_manager", "take_screenshot"):
            cls.enterClassContext(patch.object(JarvisCommandExecutor, action, autospec=True,
                                               return_value={"action": action}))
        cls.enterClassContext(patch.object(JarvisSoundManager, "play_native", return_value=True))
        cls.engine = JarvisEngine()
        cls.mock_avatar = MockWindow("avatar")
        cls.mock_dashboard = MockWindow("dashboard")
        cls.bridge = AstraBridge(cls.mock_avatar, cls.mock_dashboard)

    def test_voice_packs_discovery(self):
        """Verify that authentic Jarvis voice packs are discovered in resources."""
        packs = self.engine.sound.available_packs
        self.assertIsInstance(packs, list)
        self.assertIn("jarvis-howdy", packs)

    def test_sound_file_resolution_and_data_uri(self):
        """Verify audio file resolution and base64 Data URI formatting."""
        uri = self.engine.sound.get_sound_data_uri("ok1")
        if uri:
            self.assertTrue(uri.startswith("data:audio/"))
            self.assertIn(";base64,", uri)

    def test_sound_random_aliases(self):
        """Verify random aliases 'ok', 'reply', 'joke', 'greet' resolve."""
        for alias in ("ok", "reply", "joke", "greet"):
            fpath = self.engine.sound.find_sound_file(alias)
            self.assertIsNotNone(fpath, f"Alias {alias} should resolve to an audio file")
            self.assertTrue(fpath.exists())

    def test_command_catalog(self):
        """Verify that the command catalog returns well-formed items."""
        cat = self.engine.get_catalog()
        self.assertGreaterEqual(len(cat), 10)
        item = cat[0]
        self.assertIn("id", item)
        self.assertIn("title", item)
        self.assertIn("category", item)
        self.assertIn("icon", item)

    def test_intent_matching_volume(self):
        """Verify natural language phrases map to volume commands."""
        for phrase in ("выключи звук", "беззвучный режим", "отключи звук"):
            res = self.engine.process_text_input(phrase)
            self.assertIsNotNone(res)
            self.assertEqual(res["action"], "mute_volume")

        res_up = self.engine.process_text_input("сделай погромче пожалуйста")
        self.assertIsNotNone(res_up)
        self.assertEqual(res_up["action"], "volume_up")

        res_down = self.engine.process_text_input("потише сделай")
        self.assertIsNotNone(res_down)
        self.assertEqual(res_down["action"], "volume_down")

    def test_intent_matching_windows_controls(self):
        """Verify system control phrases map to appropriate actions."""
        res_lock = self.engine.process_text_input("джарвис, заблокируй экран")
        self.assertIsNotNone(res_lock)
        self.assertEqual(res_lock["action"], "lock_workstation")

        res_taskmgr = self.engine.process_text_input("открой диспетчер задач")
        self.assertIsNotNone(res_taskmgr)
        self.assertEqual(res_taskmgr["action"], "open_task_manager")

        res_screen = self.engine.process_text_input("сделай скриншот")
        self.assertIsNotNone(res_screen)
        self.assertEqual(res_screen["action"], "take_screenshot")

        res_trash = self.engine.process_text_input("очисти корзину")
        self.assertIsNotNone(res_trash)
        self.assertEqual(res_trash["action"], "empty_recycle_bin")

    def test_intent_matching_jokes_and_greetings(self):
        """Verify jokes and greeting intent parsing."""
        res_joke = self.engine.process_text_input("расскажи шутку")
        self.assertIsNotNone(res_joke)
        self.assertEqual(res_joke["action"], "tell_joke")
        self.assertIn("message", res_joke)

        res_greet = self.engine.process_text_input("привет")
        self.assertIsNotNone(res_greet)
        self.assertEqual(res_greet["action"], "greeting")

    def test_bridge_process_user_message(self):
        """Chat goes to the runtime queue. The bridge must not execute it as a system command."""
        runtime = Mock()
        runtime.submit.return_value = {"queued": True}
        with patch.object(self.bridge, "_runtime", runtime):
            res = self.bridge.process_user_message("выключи звук")
        self.assertTrue(res.get("handled"))
        runtime.submit.assert_called_once_with("выключи звук")

    def test_bridge_execute_jarvis_action(self):
        """Verify direct execution of Jarvis actions via Bridge API."""
        res = self.bridge.execute_jarvis_action("tell_joke")
        self.assertTrue(res.get("success"))
        self.assertIn("message", res.get("result", {}))

    def test_bridge_persona_toggle(self):
        """Verify switching between Astra, Jarvis, and Hybrid personas."""
        self.assertEqual(self.bridge.set_assistant_persona("jarvis"), "jarvis")
        self.assertEqual(self.bridge.get_assistant_persona(), "jarvis")

        self.assertEqual(self.bridge.set_assistant_persona("hybrid"), "hybrid")
        self.assertEqual(self.bridge.get_assistant_persona(), "hybrid")

    def test_vosk_model_readiness(self):
        """Verify that Vosk Russian model loads properly."""
        loaded = self.engine.stt.load_model()
        self.assertTrue(loaded)
        self.assertTrue(self.engine.stt.is_ready)


if __name__ == "__main__":
    unittest.main()
