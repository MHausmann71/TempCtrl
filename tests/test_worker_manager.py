"""Tests for worker registration and mode transition coordination."""

import threading
import unittest

from tempctrl.worker import Worker
from tempctrl.worker_manager import (
    DefaultWorker,
    WorkerManager,
    WorkerShutdownError,
    WorkerTransitionError,
)


class WorkerManagerTests(unittest.TestCase):
    def test_registry_lookup_and_missing_id_fallback(self):
        created = []

        class RegisteredWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                created.append(self)

            def worker(self):
                self.wait()

        with self.assertLogs("tempctrl.worker_manager", level="WARNING") as logs:
            manager = WorkerManager(
                ["registered", "fallback"],
                {"registered": RegisteredWorker},
            )

        registered = manager.get_worker("registered")
        fallback = manager.get_worker("fallback")
        self.assertIsInstance(registered, RegisteredWorker)
        self.assertIsInstance(fallback, DefaultWorker)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("fallback", logs.output[0])
        self.assertIs(manager.workers["registered"], registered)
        self.assertTrue(manager.shutdown())

    def test_transition_reuses_worker_and_notifies_mode_on_same_thread(self):
        class ModeWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                self.thread_ids = set()
                self.entered = threading.Event()
                self.changed = threading.Event()
                self.changes = []

            def worker(self):
                self.thread_ids.add(threading.get_ident())
                self.entered.set()
                self.wait()

            def on_mode_changed(self, old, new):
                self.thread_ids.add(threading.get_ident())
                self.changes.append((old, new))
                self.changed.set()

        manager = WorkerManager(["main"], {"main": ModeWorker})
        worker = manager.get_worker("main")
        try:
            self.assertTrue(manager.transition("normal", ["main"]))
            self.assertTrue(worker.entered.wait(2))
            self.assertTrue(manager.transition("reduced", ["main"]))
            self.assertTrue(worker.changed.wait(2))
            self.assertTrue(manager.transition("reduced", ["main"]))

            self.assertIs(manager.get_worker("main"), worker)
            self.assertEqual(worker.changes, [("normal", "reduced")])
            self.assertEqual(len(worker.thread_ids), 1)
        finally:
            self.assertTrue(manager.shutdown(timeout=2))

    def test_invalid_id_has_no_lifecycle_side_effects(self):
        class RecordingWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                self.calls = []

            def activate(self, mode):
                self.calls.append(("activate", mode))
                return True

            def set_mode(self, mode):
                self.calls.append(("set_mode", mode))
                return True

            def deactivate(self, timeout=None):
                self.calls.append(("deactivate", timeout))
                return True

            def shutdown(self, timeout=None):
                self.calls.append(("shutdown", timeout))
                return True

            def worker(self):
                pass

        manager = WorkerManager(["known"], {"known": RecordingWorker})
        worker = manager.get_worker("known")
        with self.assertRaisesRegex(ValueError, "missing"):
            manager.transition("normal", ["known", "missing"])
        self.assertEqual(worker.calls, [])
        self.assertTrue(manager.transition("normal", ["known"]))
        self.assertEqual(worker.calls, [("activate", "normal")])

    def test_failed_transition_is_terminal_but_shutdown_reaches_all_workers(self):
        class RecordingWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                self.calls = []

            def activate(self, mode):
                self.calls.append(("activate", mode))
                return mode != "B"

            def deactivate(self, timeout=None):
                self.calls.append(("deactivate", timeout))
                return True

            def shutdown(self, timeout=None):
                self.calls.append(("shutdown", timeout))
                return True

            def worker(self):
                pass

        manager = WorkerManager(["a", "b"], {"a": RecordingWorker, "b": RecordingWorker})
        worker_a = manager.get_worker("a")
        worker_b = manager.get_worker("b")

        self.assertTrue(manager.transition("A", ["a"]))
        with self.assertRaises(WorkerTransitionError) as caught:
            manager.transition("B", ["b"])
        self.assertEqual(caught.exception.worker_id, "b")
        self.assertEqual(caught.exception.operation, "activation")
        calls_after_failure = (list(worker_a.calls), list(worker_b.calls))
        with self.assertRaisesRegex(RuntimeError, "failed transition"):
            manager.transition("A", ["a"])
        self.assertEqual((worker_a.calls, worker_b.calls), calls_after_failure)

        self.assertTrue(manager.shutdown())
        self.assertEqual(worker_a.calls[-1], ("shutdown", None))
        self.assertEqual(worker_b.calls[-1], ("shutdown", None))

    def test_deactivation_timeout_stops_before_incoming_activation(self):
        class BlockingWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                self.entered = threading.Event()
                self.release = threading.Event()
                self.stopped = threading.Event()

            def worker(self):
                self.entered.set()
                self.release.wait()

            def on_stop(self):
                self.stopped.set()

        class IncomingWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                self.activated = threading.Event()
                self.stopped = threading.Event()

            def on_activation(self):
                self.activated.set()

            def worker(self):
                self.wait()

            def on_stop(self):
                self.stopped.set()

        class RetainedWorker(Worker):
            def __init__(self, worker_id):
                super().__init__(worker_id)
                self.entered = threading.Event()
                self.changed = threading.Event()
                self.stopped = threading.Event()

            def worker(self):
                self.entered.set()
                self.wait()

            def on_mode_changed(self, old, new):
                self.changed.set()

            def on_stop(self):
                self.stopped.set()

        manager = WorkerManager(
            ["outgoing", "retained", "incoming"],
            {
                "outgoing": BlockingWorker,
                "retained": RetainedWorker,
                "incoming": IncomingWorker,
            },
        )
        outgoing = manager.get_worker("outgoing")
        retained = manager.get_worker("retained")
        incoming = manager.get_worker("incoming")
        try:
            self.assertTrue(manager.transition("first", ["outgoing", "retained"]))
            self.assertTrue(outgoing.entered.wait(2))
            self.assertTrue(retained.entered.wait(2))
            with self.assertRaises(WorkerTransitionError) as caught:
                manager.transition("second", ["retained", "incoming"], timeout=0)

            self.assertEqual(caught.exception.worker_id, "outgoing")
            self.assertEqual(caught.exception.operation, "deactivation")
            self.assertFalse(retained.changed.is_set())
            self.assertFalse(incoming.activated.is_set())

            with self.assertRaises(WorkerShutdownError) as shutdown_error:
                manager.shutdown(timeout=0)
            self.assertIn("outgoing", shutdown_error.exception.worker_ids)
            self.assertTrue(incoming.stopped.is_set())

            outgoing.release.set()
            self.assertTrue(manager.shutdown(timeout=2))
            self.assertTrue(outgoing.stopped.is_set())
            self.assertTrue(retained.stopped.is_set())
            self.assertEqual(len(manager.workers), 3)
        finally:
            outgoing.release.set()
            try:
                manager.shutdown(timeout=2)
            except WorkerShutdownError:
                self.fail("Workers did not finish cleanup")


if __name__ == "__main__":
    unittest.main()
