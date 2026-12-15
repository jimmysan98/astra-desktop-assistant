"""
Tests for System Tray integration, holographic logo assets, and modern UI enhancements.
"""
import struct
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

# Setup path and module mapping
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "astra_assistant" not in sys.modules:
    pkg = types.ModuleType("astra_assistant")
    pkg.__path__ = [str(ROOT)]
    sys.modules["astra_assistant"] = pkg

from astra_assistant.app import core_ffi
from astra_assistant.app.bridge import AstraBridge


class TestTrayAndAssets(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent.parent

    def test_logo_assets_exist(self):
        """Verify vector SVG, PNG and Windows multi-resolution ICO files exist."""
        svg_path = self.root / "ui" / "assets" / "logo.svg"
        png_path = self.root / "resources" / "icons" / "astra.png"
        ico_path = self.root / "resources" / "icons" / "astra.ico"

        self.assertTrue(svg_path.exists(), f"Missing {svg_path}")
        self.assertTrue(png_path.exists(), f"Missing {png_path}")
        self.assertTrue(ico_path.exists(), f"Missing {ico_path}")

        # Check SVG has logo elements
        svg_content = svg_path.read_text(encoding="utf-8")
        self.assertIn("astra-cyan-grad", svg_content)
        self.assertIn("jarvis-core-grad", svg_content)

        # Check ICO file header
        with open(ico_path, "rb") as f:
            reserved, ico_type, count = struct.unpack("<HHH", f.read(6))
            self.assertEqual(reserved, 0)
            self.assertEqual(ico_type, 1)  # 1 = ICO format
            self.assertGreaterEqual(count, 1)  # Contains multi-res icon entries

    def test_tray_setup_with_custom_icon(self):
        """Verify setup_tray succeeds when provided with custom icon path."""
        ico_path = self.root / "resources" / "icons" / "astra.ico"
        success = core_ffi.setup_tray("Astra Test Tray", str(ico_path))
        self.assertTrue(success)

    def test_tray_event_handlers_in_bridge(self):
        """Verify that tray events toggle persona, mute, and windows in bridge."""
        bridge = AstraBridge()
        bridge.window_manager = MagicMock()
        bridge.jarvis = MagicMock()
        bridge.jarvis.persona = "hybrid"
        bridge.jarvis.executor.mute_volume.return_value = {
            "status": "ok",
            "muted": True,
            "message": "Звук переключен",
            "sound": "ok",
        }
        bridge.jarvis.sound.get_sound_data_uri.return_value = None

        # Test toggle_persona
        bridge.set_persona("astra")
        bridge.set_persona("jarvis")
        self.assertEqual(bridge.get_persona(), "jarvis")

        # Test toggle_mute
        res = bridge.toggle_mute()
        self.assertIsNotNone(res)
        self.assertTrue(res.get("success"))

        # Test toggle windows via bridge
        bridge.toggle_window("avatar")
        bridge.window_manager.toggle_window.assert_called_with("avatar")

        bridge.toggle_window("dashboard")
        bridge.window_manager.toggle_window.assert_called_with("dashboard")

    def test_dashboard_html_branding_and_animations(self):
        """Verify dashboard.html embeds animated SVG logo and favicon."""
        dash_path = self.root / "ui" / "dashboard" / "dashboard.html"
        self.assertTrue(dash_path.exists())
        content = dash_path.read_text(encoding="utf-8")

        self.assertIn("astra.ico", content)
        self.assertIn("brand-logo-svg", content)
        self.assertIn("titlebar-audio-wave", content)
        self.assertIn("Jarvis AI Edition", content)

    def test_style_css_individual_transform_properties(self):
        """Verify style.css follows modern individual transform properties rule."""
        style_path = self.root / "ui" / "dashboard" / "style.css"
        self.assertTrue(style_path.exists())
        content = style_path.read_text(encoding="utf-8")

        # Must declare identity transforms
        self.assertIn("translate: 0 0;", content)
        self.assertIn("scale: 1;", content)
        self.assertIn("rotate: 0deg;", content)
        self.assertIn("astra-logo-spin", content)
        self.assertIn("titlebar-audio-wave", content)


if __name__ == "__main__":
    unittest.main()
