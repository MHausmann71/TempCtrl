"""Tests for matrix-based operating mode configuration."""

from pathlib import Path
import tempfile
import unittest

from tempctrl.opmode_config import OpModeConfig


EXAMPLE = Path(__file__).resolve().parents[1] / "sim_config" / "opmodes.example.yaml"


class OpModeConfigTests(unittest.TestCase):
    def load_yaml(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(text, encoding="utf-8")
            return OpModeConfig.from_file(path)

    def test_example_lookups_and_order(self):
        config = OpModeConfig.from_file(EXAMPLE)
        self.assertEqual(config.initial_mode, "STANDBY")
        self.assertEqual(config.opmodes, ("STANDBY", "HEATING", "SETTINGS", "ERROR"))
        self.assertEqual(config.worker_ids, ("temperature", "heating"))
        self.assertEqual(config.active_workers("HEATING"), ("temperature", "heating"))
        self.assertEqual(config.active_workers("STANDBY"), ("temperature",))
        self.assertEqual(config.active_workers("SETTINGS"), ())
        self.assertEqual(config.target_mode("STANDBY", "BUTTON_START"), "HEATING")
        self.assertEqual(config.target_mode("HEATING", "BUTTON_STOP"), "STANDBY")
        self.assertEqual(config.target_mode("HEATING", "TEMP_LIMIT"), "ERROR")
        self.assertIsNone(config.target_mode("ERROR", "TEMP_LIMIT"))
        self.assertIsNone(config.target_mode("STANDBY", "MISSING"))
        with self.assertRaisesRegex(ValueError, "UNKNOWN"):
            config.target_mode("UNKNOWN", "MISSING")
        with self.assertRaisesRegex(ValueError, "UNKNOWN"):
            config.active_workers("UNKNOWN")
        with self.assertRaises(AttributeError):
            config.initial_mode = "ERROR"

    def test_columns_and_worker_order_are_not_sorted(self):
        config = self.load_yaml("""
initial_mode: Z
opmodes: [Z, A]
workers:
  zebra: [0, 1]
  alpha: [1, 1]
transitions:
  CHANGE: [A, Z]
""")
        self.assertEqual(config.opmodes, ("Z", "A"))
        self.assertEqual(config.worker_ids, ("zebra", "alpha"))
        self.assertEqual(config.active_workers("A"), ("zebra", "alpha"))
        self.assertEqual(config.active_workers("Z"), ("alpha",))
        self.assertEqual(config.target_mode("Z", "CHANGE"), "A")
        self.assertEqual(config.target_mode("A", "CHANGE"), "Z")

    def test_invalid_mode_declarations(self):
        for modes, initial, message in (
            ("[]", "A", "opmodes"),
            ("[A, A]", "A", "duplicate"),
            ("[A, '']", "A", "column 1"),
            ("[A, 42]", "A", "column 1"),
            ("[A, B]", "C", "initial_mode"),
            ("[A, B]", "null", "initial_mode"),
        ):
            with self.subTest(modes=modes, initial=initial):
                with self.assertRaisesRegex(ValueError, message):
                    self.load_yaml(
                        f"initial_mode: {initial}\nopmodes: {modes}\n"
                        "workers: {}\ntransitions: {}\n"
                    )

    def test_invalid_rows_and_mappings(self):
        cases = (
            ("workers: []\ntransitions: {}", "workers"),
            ("workers: {bad: [1]}\ntransitions: {}", "workers row 'bad'"),
            ("workers: {bad: text}\ntransitions: {}", "workers row 'bad'"),
            ("workers: {'': [0, 1]}\ntransitions: {}", "workers row key"),
            ("workers: {true: [0, 1]}\ntransitions: {}", "workers row key"),
            ("workers: {}\ntransitions: []", "transitions"),
            ("workers: {}\ntransitions: {EV: [A]}", "transitions row 'EV'"),
            ("workers: {}\ntransitions: {EV: {}}", "transitions row 'EV'"),
            ("workers: {}\ntransitions: {'': [A, B]}", "transitions row key"),
        )
        for matrix, message in cases:
            with self.subTest(matrix=matrix):
                with self.assertRaisesRegex(ValueError, message):
                    self.load_yaml("initial_mode: A\nopmodes: [A, B]\n" + matrix)

    def test_worker_cells_require_integers_not_booleans_or_strings(self):
        for cell in ("true", "false", "'0'", "'1'", "2", "0.0", "null"):
            with self.subTest(cell=cell):
                with self.assertRaisesRegex(ValueError, "workers row 'pump'.*'B'"):
                    self.load_yaml(
                        "initial_mode: A\nopmodes: [A, B]\n"
                        f"workers: {{pump: [1, {cell}]}}\ntransitions: {{}}\n"
                    )

    def test_transition_cells_require_declared_mode_or_null(self):
        for cell in ("C", "'null'", "1", "true", "[]"):
            with self.subTest(cell=cell):
                with self.assertRaisesRegex(ValueError, "transitions row 'EV'.*'B'"):
                    self.load_yaml(
                        "initial_mode: A\nopmodes: [A, B]\n"
                        f"workers: {{}}\ntransitions: {{EV: [A, {cell}]}}\n"
                    )

    def test_duplicate_keys_are_rejected_before_loading(self):
        cases = (
            "initial_mode: A\ninitial_mode: B\nopmodes: [A, B]\nworkers: {}\ntransitions: {}",
            "initial_mode: A\nopmodes: [A]\nworkers:\n  x: [1]\n  x: [0]\ntransitions: {}",
            "initial_mode: A\nopmodes: [A]\nworkers: {}\ntransitions:\n  E: [A]\n  E: [null]",
        )
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, "duplicate key"):
                    self.load_yaml(text)

    def test_unsafe_yaml_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid YAML"):
            self.load_yaml("!!python/object/apply:builtins.print ['unsafe']")


if __name__ == "__main__":
    unittest.main()
