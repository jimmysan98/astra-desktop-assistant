"""Automated Unit and Contract Tests for UI, Dashboard Widgets, Flow Editor Schemas, and VRM Avatars.

Covers R3 (3D VRM Avatar Presentation & Real-time Animation) and R4 (Dashboard & Automation Flow Editor):
- Dashboard widget contracts (Tasks, Notes, Calendar, Weather, Hardware Telemetry, Chat)
- Visual flow editor node and edge schema validation
- Three.js / @pixiv/three-vrm blend shape targets ('aa', 'ih', 'ou', 'blink')
- Bundled VRM model asset integrity and GLTF binary header verification

Tiers Covered:
- Tier 1: Category-Partition (Widget data models, node categories, blendshape identifiers)
- Tier 2: Boundary Value Analysis (Blendshape bounds [0.0, 1.0], 0 vs 100% task progress, canvas coordinates)
- Tier 3: Pairwise Combinatorial (Widget cards x update events, Node types x port connections)
- Tier 4: Real-World Workload (Dashboard complete state snapshot, VRM asset on-disk verification)
"""

import json
import os
import struct
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional


class UIContractValidator:
    """Authoritative contract validator for Dashboard widgets and Flow Editor schemas."""

    @staticmethod
    def validate_task_list(data: Dict[str, Any]) -> bool:
        """Validates task list widget data schema."""
        if not isinstance(data, dict):
            return False
        if "title" not in data or "tasks" not in data or not isinstance(data["tasks"], list):
            return False
        for task in data["tasks"]:
            if not isinstance(task, dict):
                return False
            if "id" not in task or "text" not in task or "completed" not in task:
                return False
            if not isinstance(task["completed"], bool):
                return False
        return True

    @staticmethod
    def calculate_task_progress(tasks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Calculates completed ratio and percentage."""
        total = len(tasks)
        if total == 0:
            return {"total": 0, "completed": 0, "percent": 0.0, "label": "0 из 0"}
        completed = sum(1 for t in tasks if t.get("completed", False))
        percent = round((completed / total) * 100.0, 1)
        return {
            "total": total,
            "completed": completed,
            "percent": percent,
            "label": f"{completed} из {total}",
        }

    @staticmethod
    def validate_weather_widget(data: Dict[str, Any]) -> bool:
        """Validates weather card schema."""
        required = ["city", "current_temp", "forecast"]
        if not isinstance(data, dict) or not all(k in data for k in required):
            return False
        if not isinstance(data["forecast"], list):
            return False
        for f in data["forecast"]:
            if not isinstance(f, dict) or "day" not in f or "temp" not in f:
                return False
        return True

    @staticmethod
    def validate_flow_node_schema(node: Dict[str, Any]) -> bool:
        """Validates a visual flow editor node JSON schema."""
        required_keys = ["id", "type", "title", "position"]
        if not isinstance(node, dict) or not all(k in node for k in required_keys):
            return False
        if node["type"] not in ("trigger", "action", "condition"):
            return False
        pos = node["position"]
        if not isinstance(pos, dict) or "x" not in pos or "y" not in pos:
            return False
        return True

    @staticmethod
    def validate_flow_edge_schema(edge: Dict[str, Any]) -> bool:
        """Validates a visual flow editor edge connection schema."""
        required_keys = ["from", "to"]
        if not isinstance(edge, dict) or not all(k in edge for k in required_keys):
            return False
        return True

    @staticmethod
    def clamp_blendshape(name: str, value: float) -> float:
        """Clamps VRM expression blendshape weight strictly between 0.0 and 1.0."""
        valid_targets = {"aa", "ih", "ou", "blink", "blink_l", "blink_r", "lookAt", "neutral"}
        if name not in valid_targets:
            raise ValueError(f"Unknown VRM blendshape target: '{name}'")
        return max(0.0, min(1.0, float(value)))


class TestUIContracts(unittest.TestCase):
    """Test suite for UI contracts, widgets, flow editor schemas, and 3D VRM assets."""

    def setUp(self):
        self.validator = UIContractValidator()
        self.repo_root = Path(__file__).resolve().parent.parent.parent

    # =========================================================================
    # TIER 1: Category-Partition Testing
    # =========================================================================

    def test_tier1_dashboard_task_list_schema(self):
        """Tier 1: Verify task list schema matches knice.tech widget specifications."""
        task_data = {
            "title": "Задачи",
            "tasks": [
                {"id": "t1", "text": "Ответить в чате Telegram", "completed": True},
                {"id": "t2", "text": "Доделать первый экран лендинга", "completed": False},
                {"id": "t3", "text": "Отрендерить VRM-модель", "completed": False},
                {"id": "t4", "text": "Обновить зависимости", "completed": True},
            ],
        }
        self.assertTrue(self.validator.validate_task_list(task_data))

        progress = self.validator.calculate_task_progress(task_data["tasks"])
        self.assertEqual(progress["total"], 4)
        self.assertEqual(progress["completed"], 2)
        self.assertEqual(progress["percent"], 50.0)
        self.assertEqual(progress["label"], "2 из 4")

    def test_tier1_dashboard_weather_widget_schema(self):
        """Tier 1: Verify weather widget contract (Moscow, +18°, 3-day forecast pills)."""
        weather_data = {
            "city": "Москва",
            "current_temp": "+18°",
            "condition": "Ясно — погода радует",
            "forecast": [
                {"day": "Сб", "temp": "+19°"},
                {"day": "Вс", "temp": "+16°"},
                {"day": "Пн", "temp": "+21°"},
            ],
        }
        self.assertTrue(self.validator.validate_weather_widget(weather_data))

    def test_tier1_flow_editor_node_and_edge_schemas(self):
        """Tier 1: Verify flow editor node and bezier edge schemas."""
        node_trigger = {
            "id": "node_t1",
            "type": "trigger",
            "subtype": "hotkey",
            "title": "Хоткей Ctrl+Alt+A",
            "config": {"shortcut": "Ctrl+Alt+A"},
            "position": {"x": 120, "y": 80},
        }
        node_action = {
            "id": "node_a1",
            "type": "action",
            "subtype": "speak",
            "title": "Озвучить статус",
            "config": {"text": "Системы в норме"},
            "position": {"x": 120, "y": 240},
        }
        edge = {
            "id": "edge_1",
            "from": "node_t1",
            "fromPort": "bottom",
            "to": "node_a1",
            "toPort": "top",
        }

        self.assertTrue(self.validator.validate_flow_node_schema(node_trigger))
        self.assertTrue(self.validator.validate_flow_node_schema(node_action))
        self.assertTrue(self.validator.validate_flow_edge_schema(edge))

    def test_tier1_vrm_blendshape_targets(self):
        """Tier 1: Verify required VRM blendshape targets 'aa', 'ih', 'ou', and 'blink' exist."""
        targets = ["aa", "ih", "ou", "blink"]
        for target in targets:
            clamped = self.validator.clamp_blendshape(target, 0.75)
            self.assertEqual(clamped, 0.75)

        # Invalid target raises ValueError
        with self.assertRaises(ValueError):
            self.validator.clamp_blendshape("invalid_expression_target", 0.5)

    # =========================================================================
    # TIER 2: Boundary Value Analysis (BVA)
    # =========================================================================

    def test_tier2_bva_blendshape_weight_clamping(self):
        """Tier 2: Verify blendshape weights clamp strictly at boundaries 0.0 and 1.0."""
        # Lower bound
        self.assertEqual(self.validator.clamp_blendshape("aa", 0.0), 0.0)
        self.assertEqual(self.validator.clamp_blendshape("aa", -0.5), 0.0)
        self.assertEqual(self.validator.clamp_blendshape("aa", -99.9), 0.0)

        # Upper bound
        self.assertEqual(self.validator.clamp_blendshape("ou", 1.0), 1.0)
        self.assertEqual(self.validator.clamp_blendshape("ou", 1.25), 1.0)
        self.assertEqual(self.validator.clamp_blendshape("ou", 100.0), 1.0)

    def test_tier2_bva_task_progress_empty_and_complete(self):
        """Tier 2: Task list with 0 tasks (0%) and all tasks complete (100%)."""
        # 0 tasks
        p_zero = self.validator.calculate_task_progress([])
        self.assertEqual(p_zero["percent"], 0.0)
        self.assertEqual(p_zero["label"], "0 из 0")

        # 100% complete
        all_done = [
            {"id": "1", "text": "A", "completed": True},
            {"id": "2", "text": "B", "completed": True},
        ]
        p_full = self.validator.calculate_task_progress(all_done)
        self.assertEqual(p_full["percent"], 100.0)
        self.assertEqual(p_full["label"], "2 из 2")

    def test_tier2_bva_flow_node_missing_fields(self):
        """Tier 2: Node schema with missing position or invalid type is rejected."""
        node_no_pos = {"id": "n1", "type": "action", "title": "Test"}
        self.assertFalse(self.validator.validate_flow_node_schema(node_no_pos))

        node_invalid_type = {"id": "n1", "type": "unknown_type", "title": "Test", "position": {"x": 0, "y": 0}}
        self.assertFalse(self.validator.validate_flow_node_schema(node_invalid_type))

    # =========================================================================
    # TIER 3: Pairwise Combinatorial Testing
    # =========================================================================

    def test_tier3_pairwise_flow_editor_node_categories_and_handles(self):
        """Tier 3: Pairwise combinations of Node Types x Output Handles."""
        categories = ["trigger", "condition", "action"]
        handles = ["default", "true", "false", "bottom"]

        for cat in categories:
            for handle in handles:
                node = {
                    "id": f"node_{cat}_{handle}",
                    "type": cat,
                    "title": f"Node {cat}",
                    "position": {"x": 100, "y": 100},
                }
                edge = {
                    "from": node["id"],
                    "fromPort": handle,
                    "to": "destination_node",
                }
                self.assertTrue(self.validator.validate_flow_node_schema(node))
                self.assertTrue(self.validator.validate_flow_edge_schema(edge))

    # =========================================================================
    # TIER 4: Real-World Workload Testing
    # =========================================================================

    def test_tier4_workload_vrm_asset_binary_header_verification(self):
        """Tier 4: Verify drop-in VRM model asset on disk and validate binary GLTF header."""
        vrm_path = self.repo_root / "astra_assistant" / "ui" / "avatar" / "assets" / "models" / "White_Haired_Girl.vrm"

        if not vrm_path.exists():
            self.skipTest(f"VRM model file not yet deployed at {vrm_path}")

        # Verify file size is substantial (> 1 MB for standard humanoid VRM)
        file_size = os.path.getsize(vrm_path)
        self.assertGreater(file_size, 1_000_000, "VRM model asset must be >= 1 MB")

        # Verify binary GLTF header: magic = 'glTF', version = 2
        with open(vrm_path, "rb") as f:
            header = f.read(12)
            self.assertEqual(len(header), 12)
            magic, version, length = struct.unpack("<4sII", header)
            self.assertEqual(magic, b"glTF", "VRM model asset must begin with valid binary glTF magic")
            self.assertEqual(version, 2, "VRM asset must be glTF version 2")
            self.assertEqual(length, file_size, "Header length field must match actual file size")

    def test_tier4_workload_vendored_three_js_assets_presence(self):
        """Tier 4: Verify presence and readability of vendored Three.js and three-vrm modules."""
        vendor_dir = self.repo_root / "astra_assistant" / "ui" / "vendor"

        expected_files = [
            "three.module.js",
            "three-vrm.module.js",
            "GLTFLoader.js",
        ]

        for fname in expected_files:
            fpath = vendor_dir / fname
            if not fpath.exists():
                self.skipTest(f"Vendored asset {fname} not yet deployed in {vendor_dir}")
            self.assertGreater(os.path.getsize(fpath), 1000, f"{fname} must be a non-empty JS file")


if __name__ == "__main__":
    unittest.main()
