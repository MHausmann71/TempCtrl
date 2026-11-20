"""Tests for the hardware-free operating-mode command-line demo."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tempctrl import opmode_demo
from tempctrl.worker import Worker
from tempctrl.worker_manager import WorkerShutdownError
from tempctrl.worker_registry import WORKER_REGISTRY


EXAMPLE = Path(__file__).resolve().parents[1] / "sim_config" / "opmodes.example.yaml"


class OpModeDemoTests(unittest.TestCase):
    def test_example_with_real_managers(self):
        stdout, stderr = StringIO(), StringIO()
        with patch.dict(WORKER_REGISTRY, {}, clear=True), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            result = opmode_demo.main([str(EXAMPLE), "BUTTON_START", "BUTTON_STOP"])
        self.assertEqual(result, 0)
        self.assertEqual(stdout.getvalue().splitlines(), [
            "Initial mode: STANDBY",
            "BUTTON_START: HEATING",
            "BUTTON_STOP: STANDBY",
        ])

    def test_invalid_configuration_reports_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.yaml"
            path.write_text("initial_mode: INVALID\nopmodes: [STANDBY]\n"
                            "workers: {}\ntransitions: {}\n", encoding="utf-8")
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = opmode_demo.main([str(path)])
        self.assertNotEqual(result, 0)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("initial_mode", stderr.getvalue())

    def test_transition_failure_cleans_up_all_workers(self):
        stopped = []

        class WaitingWorker(Worker):
            def worker(self):
                self.wait()

            def on_stop(self):
                stopped.append(self.worker_id)

        class RejectingWorker(WaitingWorker):
            def activate(self, mode):
                return False

        registry = {"temperature": WaitingWorker, "heating": RejectingWorker}
        stdout, stderr = StringIO(), StringIO()
        with patch.dict(WORKER_REGISTRY, registry, clear=True), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            result = opmode_demo.main([str(EXAMPLE), "BUTTON_START"])
        self.assertNotEqual(result, 0)
        self.assertEqual(stdout.getvalue().splitlines(), ["Initial mode: STANDBY"])
        self.assertIn("heating", stderr.getvalue())
        self.assertIn("activation", stderr.getvalue())
        self.assertCountEqual(stopped, ["temperature", "heating"])

    def test_processing_and_cleanup_errors_are_both_reported(self):
        class FailingWorker(Worker):
            def activate(self, mode):
                return False

            def worker(self):
                self.wait()

        error = WorkerShutdownError(["temperature"])
        stdout, stderr = StringIO(), StringIO()
        with patch.dict(WORKER_REGISTRY, {
                 "temperature": FailingWorker, "heating": FailingWorker,
             }, clear=True), \
             patch.object(opmode_demo.OpModeManager, "shutdown", side_effect=error) as shutdown, \
             redirect_stdout(stdout), redirect_stderr(stderr):
            result = opmode_demo.main([str(EXAMPLE)])
        self.assertNotEqual(result, 0)
        lines = stderr.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("Error:"))
        self.assertIn("activation", lines[0])
        self.assertTrue(lines[1].startswith("Shutdown error:"))
        self.assertIn("temperature", lines[1])
        shutdown.assert_called_once_with(timeout=opmode_demo._TIMEOUT)


if __name__ == "__main__":
    unittest.main()
