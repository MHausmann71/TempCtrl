import sys
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tempctrl.tctrlmain import load_button_config, make_button, make_hardware_input_adapter, default_hardware_config_path


class ButtonConfigTests(unittest.TestCase):
    def test_project_config_preserves_pi_and_simulation_polarity(self):
        pi = load_button_config()
        self.assertFalse(pi.active_high)
        self.assertTrue(load_button_config(simulation=True).active_high)
        self.assertTrue(load_button_config(active_high=True).active_high)

    def test_rotary_pins_come_from_hardware_and_cannot_overlap_outputs(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "hardware.yaml"
            board = default_hardware_config_path().read_text(encoding="utf-8")
            path.write_text(board.replace("GPIO13", "GPIO23").replace("GPIO19", "GPIO24"), encoding="utf-8")
            module = Mock()
            with patch("tempctrl.tctrlmain.default_hardware_config_path", return_value=path):
                adapter = make_hardware_input_adapter(simulation=False)
                events = Queue()
                with patch.dict(sys.modules, {"Tools.RotarySwitch.RotarySwitch": module}):
                    adapter._rotary_factory(events)
                module.RotarySwitch.assert_called_once_with(A="GPIO23", B="GPIO24", Queue2Main=events)
                path.write_text(board.replace("GPIO13", "GPIO17"), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "distinct"):
                    make_hardware_input_adapter(simulation=False)

    def test_configured_values_reach_button_handler(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "setup.yaml"
            path.write_text(
                "button:\n"
                "  gpio: GPIO23\n"
                "  active_high: true\n"
                "  scan_rate_ms: 10\n"
                "  debounce_ms: 40\n"
                "  doubleclick_ms: 400\n"
                "  longclick_ms: 900\n"
                "  extralongclick_ms: 3500\n",
                encoding="utf-8",
            )
            self.assertFalse(load_button_config(path, active_high=False).active_high)
            config = load_button_config(path)
            self.assertTrue(config.active_high)
            module = Mock()
            events = Queue()
            with patch.dict(sys.modules, {"Tools.Buttons.ButtonHandler": module}):
                button = make_button(events, config)
            module.ButtonHandler.assert_called_once_with(queue2Main=events, scanRate_ms=10)
            button.add_button.assert_called_once_with(
                name="EncoderButton", gpio="GPIO23", polarity=True,
                debounce_ms=40, doubleclick_ms=400, longclick_ms=900, extralongclick_ms=3500,
            )
            path.write_text(path.read_text().replace("3500", "900"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "extra long click"):
                load_button_config(path)
