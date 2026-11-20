"""Hardware-free tests for temperature polling and worker lifecycle."""

from pathlib import Path
import threading
import unittest

from tempctrl.opmode_config import OpModeConfig
from tempctrl.opmode_manager import OpModeManager
from tempctrl.temperature_worker import TemperatureWorker
from tempctrl.worker_manager import WorkerManager


EXAMPLE = Path(__file__).resolve().parents[1] / "sim_config" / "opmodes.example.yaml"


class TemperatureWorkerTests(unittest.TestCase):
    def test_manager_keeps_instance_and_thread_across_modes_then_deactivates(self):
        readings = []
        first_read = threading.Event()
        heating_read = threading.Event()
        read_threads = []
        callback_threads = []
        instances = []

        def read_temperature():
            read_threads.append(threading.current_thread())
            return 22.5, "OK"

        def publish(temperature, status):
            callback_threads.append(threading.current_thread())
            readings.append((worker.mode, temperature, status))
            if worker.mode == "STANDBY":
                first_read.set()
            elif worker.mode == "HEATING":
                heating_read.set()

        def factory(worker_id):
            instance = TemperatureWorker(worker_id, read_temperature, publish, 60)
            instances.append(instance)
            return instance

        config = OpModeConfig.from_file(EXAMPLE)
        with self.assertLogs("tempctrl.worker_manager", level="WARNING"):
            workers = WorkerManager(config.worker_ids, {"temperature": factory})
        worker = workers.get_worker("temperature")
        manager = OpModeManager(config, workers)
        try:
            manager.start(timeout=2)
            self.assertTrue(first_read.wait(2))
            manager.events.put("BUTTON_START")
            self.assertTrue(manager.process_one(timeout=0, transition_timeout=2))
            self.assertTrue(heating_read.wait(2))
            self.assertEqual(manager.current_mode, "HEATING")
            self.assertIs(workers.get_worker("temperature"), worker)
            self.assertEqual(len(instances), 1)
            self.assertTrue(all(thread is read_threads[0] for thread in read_threads))
            self.assertTrue(all(thread is read_threads[0] for thread in callback_threads))
            self.assertEqual(readings[:2], [
                ("STANDBY", 22.5, "OK"),
                ("HEATING", 22.5, "OK"),
            ])

            manager.events.put("TEMP_LIMIT")
            self.assertTrue(manager.process_one(timeout=0, transition_timeout=2))
            self.assertEqual(manager.current_mode, "ERROR")
            self.assertFalse(worker.is_running)
        finally:
            manager.shutdown(timeout=2)

    def test_failed_reading_clears_previous_value(self):
        values = iter([(23.5, "OK"), (23.5, "READ ERROR")])
        results = []
        first = threading.Event()
        second = threading.Event()

        def publish(temperature, status):
            results.append((temperature, status))
            (first if len(results) == 1 else second).set()

        worker = TemperatureWorker("temperature", lambda: next(values), publish, 60)
        try:
            self.assertTrue(worker.activate("STANDBY"))
            self.assertTrue(first.wait(2))
            self.assertTrue(worker.set_mode("HEATING"))
            self.assertTrue(second.wait(2))
            self.assertEqual(results, [(23.5, "OK"), (None, "READ ERROR")])
        finally:
            self.assertTrue(worker.shutdown(timeout=2))

    def test_invalid_intervals_rejected(self):
        for interval in (0, -1, float("nan"), float("inf"), True, "1"):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    TemperatureWorker("temperature", lambda: (1.0, "OK"), lambda *_: None, interval)

    def test_unexpected_source_failure_uses_worker_failure_path(self):
        stopped = threading.Event()

        class ObservedWorker(TemperatureWorker):
            def on_stop(self):
                stopped.set()

        def read_temperature():
            raise RuntimeError("sensor programming error")

        worker = ObservedWorker("sensor-1", read_temperature, lambda *_: None, 60)
        with self.assertLogs("tempctrl.worker", level="ERROR") as logs:
            self.assertTrue(worker.activate("STANDBY"))
            self.assertTrue(stopped.wait(2))
            self.assertTrue(worker.deactivate(timeout=2))
        self.assertIn("sensor-1 failed in worker", "\n".join(logs.output))
        self.assertFalse(worker.activate("STANDBY"))


if __name__ == "__main__":
    unittest.main()
