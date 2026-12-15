"""Automated Unit and Integration Tests for Python-JS Message Bridge.

Covers R2 (Application Shell & Window Orchestration) and Interface Contracts:
- Bidirectional JS-Python RPC bridge (pywebview api methods)
- JSON serialization and response contracts
- Telemetry event pushes (CustomEvent 'astra-telemetry')
- Hotkey event pushes (CustomEvent 'astra-hotkey')
- Window management commands (click-through toggle, window visibility)

Tiers Covered:
- Tier 1: Category-Partition (RPC method schemas, event formats)
- Tier 2: Boundary Value Analysis (Empty payloads, malformed inputs, unknown windows)
- Tier 3: Pairwise Combinatorial (Event types x target windows x payloads)
- Tier 4: Real-World Workload (High-frequency telemetry stream, multi-window event exchange)
"""

import json
import unittest
from typing import Any, Callable, Dict, List, Optional

from pathlib import Path
from unittest.mock import Mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import astra_assistant.app.bridge as real_bridge


class MockWebviewWindow:
    """Mock pywebview window capturing evaluate_js calls and window events."""

    def __init__(self, name: str):
        self.name = name
        self.evaluated_scripts: List[str] = []
        self.visible = True
        self.click_through = False

    def evaluate_js(self, script: str) -> None:
        self.evaluated_scripts.append(script)

    def show(self) -> None:
        self.visible = True

    def hide(self) -> None:
        self.visible = False

    def restore(self) -> None:
        self.visible = True

    def minimize(self) -> None:
        self.visible = False


class TestBridge(unittest.TestCase):
    """Test suite verifying the JS-Python bridge communication contracts."""

    def setUp(self):
        self.avatar_win = MockWebviewWindow("avatar")
        self.dashboard_win = MockWebviewWindow("dashboard")

        self.bridge = real_bridge.BridgeAPI(self.avatar_win, self.dashboard_win)
        self.bridge._runtime = Mock()
        self.bridge._runtime.submit.return_value = {"queued": True, "id": "mock-turn"}
        self.bridge.metrics_source = lambda: {"cpu":1, "ram":2, "gpu":3}

    # =========================================================================
    # TIER 1: Category-Partition Testing
    # =========================================================================

    def test_tier1_get_system_metrics_contract(self):
        """Tier 1: Verify get_system_metrics returns {cpu, ram, gpu} with float types."""
        metrics = self.bridge.get_system_metrics()
        self.assertIsInstance(metrics, dict)
        self.assertIn("cpu", metrics)
        self.assertIn("ram", metrics)
        self.assertIn("gpu", metrics)
        self.assertIsInstance(metrics["cpu"], float)
        self.assertIsInstance(metrics["ram"], float)
        self.assertIsInstance(metrics["gpu"], float)

    def test_tier1_toggle_click_through(self):
        """Tier 1: Verify toggling click-through updates state and returns bool."""
        res_enable = self.bridge.toggle_click_through(True)
        self.assertTrue(res_enable)
        self.assertTrue(self.avatar_win.click_through)

        res_disable = self.bridge.toggle_click_through(False)
        self.assertFalse(res_disable)
        self.assertFalse(self.avatar_win.click_through)

    def test_tier1_speak_text_contract(self):
        result = self.bridge.speak_text("Привет, я Астра!", voice_id=None)
        self.bridge._runtime.submit.assert_called_once_with("Привет, я Астра!", None, speak_only=True)
        self.assertEqual(result, {"queued": True, "id": "mock-turn"})
        self.assertEqual(self.avatar_win.evaluated_scripts, [])
        self.assertEqual(self.dashboard_win.evaluated_scripts, [])

    def test_tier1_execute_flow_contract(self):
        """Tier 1: Verify execute_flow returns success boolean and execution log."""
        flow = {
            "id": "scenario_test",
            "name": "Test Scenario",
            "nodes": [{"id": "n1", "type": "trigger"}],
            "edges": [],
        }
        res = self.bridge.execute_flow(flow)
        self.assertIsInstance(res, dict)
        self.assertIn("success", res)
        self.assertTrue(res["success"])
        self.assertIn("log", res)
        self.assertIsInstance(res["log"], list)

    def test_stopped_runtime_reports_queue_refusal(self):
        self.bridge._runtime.submit.side_effect = RuntimeError("Event loop is closed")
        self.assertEqual(self.bridge.speak_text("Тест"),
                         {"queued": False, "error": "Голосовой сервис недоступен"})
        self.assertFalse(self.bridge.process_user_message("Тест")["handled"])

    def test_tier1_telemetry_push_event_dispatch(self):
        """Tier 1: Verify push_telemetry emits correct window CustomEvent JavaScript."""
        self.bridge.push_telemetry({"cpu": 20.5, "ram": 55.0, "gpu": 12.0})

        self.assertGreater(len(self.dashboard_win.evaluated_scripts), 0)
        script = self.dashboard_win.evaluated_scripts[-1]
        self.assertIn("astra-telemetry", script)
        self.assertIn("CustomEvent", script)
        self.assertIn("20.5", script)

    def test_tier1_hotkey_push_event_dispatch(self):
        """Tier 1: Verify push_hotkey emits 'astra-hotkey' CustomEvent."""
        self.bridge.push_hotkey("toggle")

        self.assertGreater(len(self.dashboard_win.evaluated_scripts), 0)
        script = self.dashboard_win.evaluated_scripts[-1]
        self.assertIn("astra-hotkey", script)
        self.assertIn('"action": "toggle"', script)

    # =========================================================================
    # TIER 2: Boundary Value Analysis (BVA)
    # =========================================================================

    def test_tier2_bva_speak_empty_text_raises_error(self):
        """Tier 2: Empty or None text must raise ValueError; non-string inputs are safely coerced."""
        with self.assertRaises(ValueError):
            self.bridge.speak_text("")
        with self.assertRaises(ValueError):
            self.bridge.speak_text(None)
        with self.assertRaises(ValueError):
            self.bridge.speak_text("   \t  ")

        # Non-string input (integer / numeric) is safely coerced to string
        res = self.bridge.speak_text(12345)
        self.assertIsInstance(res, dict)
        self.assertTrue(res["queued"])

    def test_tier2_bva_execute_empty_flow(self):
        """Tier 2: Empty flow dictionary or invalid type returns failure status."""
        res_empty = self.bridge.execute_flow({})
        self.assertFalse(res_empty.get("success", False))

        res_none = self.bridge.execute_flow(None)
        self.assertFalse(res_none.get("success", False))

    def test_tier2_bva_toggle_window_invalid_name(self):
        """Tier 2: Toggling unknown window name should be handled gracefully without exception."""
        try:
            self.bridge.toggle_window("non_existent_window")
        except Exception as e:
            self.fail(f"toggle_window raised unexpected exception for invalid window: {e}")

    # =========================================================================
    # TIER 3: Pairwise Combinatorial Testing
    # =========================================================================

    def test_tier3_pairwise_window_toggle_states(self):
        """Tier 3: Pairwise toggling across both windows: Avatar x Dashboard."""
        self.assertTrue(self.avatar_win.visible)
        self.assertTrue(self.dashboard_win.visible)

        # Toggle avatar
        self.bridge.toggle_window("avatar")
        self.assertFalse(self.avatar_win.visible)
        self.assertTrue(self.dashboard_win.visible)

        # Toggle dashboard
        self.bridge.toggle_window("dashboard")
        self.assertFalse(self.avatar_win.visible)
        self.assertFalse(self.dashboard_win.visible)

        # Restore both
        self.bridge.toggle_window("avatar")
        self.bridge.toggle_window("dashboard")
        self.assertTrue(self.avatar_win.visible)
        self.assertTrue(self.dashboard_win.visible)

    def test_tier3_pairwise_telemetry_serialization_variations(self):
        """Tier 3: Test various telemetry payloads (zero, fractional, max)."""
        payloads = [
            {"cpu": 0.0, "ram": 0.0, "gpu": 0.0},
            {"cpu": 99.9, "ram": 100.0, "gpu": 45.333},
            {"cpu": 50.0, "ram": 50.0, "gpu": 50.0},
        ]
        for p in payloads:
            self.bridge.push_telemetry(p)
            last_script = self.dashboard_win.evaluated_scripts[-1]
            self.assertIn(str(p["cpu"]), last_script)
            self.assertIn(str(p["ram"]), last_script)

    # =========================================================================
    # TIER 4: Real-World Workload Testing
    # =========================================================================

    def test_tier4_workload_high_frequency_telemetry_stream(self):
        """Tier 4: Simulate continuous 60 FPS / 60-event telemetry push stream."""
        for i in range(60):
            self.bridge.push_telemetry({"cpu": float(i % 100), "ram": 50.0, "gpu": 10.0})

        self.assertEqual(len(self.dashboard_win.evaluated_scripts), 60)
        self.assertEqual(len(self.avatar_win.evaluated_scripts), 60)

    def test_tier4_workload_inter_window_flow_execution_workflow(self):
        """Tier 4: Full flow execution workflow initiated from dashboard and notifying avatar."""
        flow = {
            "id": "morning_briefing",
            "name": "Morning Briefing",
            "nodes": [
                {"id": "t1", "type": "trigger", "action": "on_hotkey"},
                {"id": "a1", "type": "action", "action": "speak", "params": {"text": "Доброе утро!"}},
            ],
            "edges": [{"from": "t1", "to": "a1"}],
        }

        # 1. Execute flow via bridge
        result = self.bridge.execute_flow(flow)
        self.assertTrue(result["success"])

        # 2. Trigger speech
        speech_result = self.bridge.speak_text("Доброе утро!")
        self.assertTrue(speech_result["queued"])

        # 3. Push hotkey event to UI
        self.bridge.push_hotkey("toggle")
        self.assertIn("astra-hotkey", self.dashboard_win.evaluated_scripts[-1])


if __name__ == "__main__":
    unittest.main()
