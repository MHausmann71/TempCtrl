"""Tests for general-purpose worker lifecycle and thread coordination."""

import threading
import unittest

from tempctrl.worker import Worker


class WorkerTests(unittest.TestCase):
    def test_mode_changes_run_in_order_on_the_existing_thread(self):
        class WaitingWorker(Worker):
            def __init__(self):
                super().__init__("mode-test")
                self.thread_ids = set()
                self.changes = []
                self.changed = threading.Event()
                self.initialized = 0

            def on_init(self):
                self.initialized += 1

            def worker(self):
                self.thread_ids.add(threading.get_ident())
                self.wait()

            def on_mode_changed(self, old, new):
                self.thread_ids.add(threading.get_ident())
                self.changes.append((old, new))
                if len(self.changes) == 2:
                    self.changed.set()

        worker = WaitingWorker()
        try:
            self.assertTrue(worker.activate("normal"))
            self.assertFalse(worker.activate("duplicate"))
            self.assertTrue(worker.set_mode("reduced"))
            self.assertTrue(worker.set_mode("freeze"))
            self.assertTrue(worker.changed.wait(2))
            self.assertTrue(worker.deactivate(timeout=2))

            self.assertEqual(
                worker.changes,
                [("normal", "reduced"), ("reduced", "freeze")],
            )
            self.assertEqual(worker.initialized, 1)
            self.assertEqual(len(worker.thread_ids), 1)
        finally:
            worker.shutdown(timeout=2)

    def test_reactivation_reuses_instance_state_after_thread_exit(self):
        class CountingWorker(Worker):
            def __init__(self):
                super().__init__("reactivation-test")
                self.initializations = 0
                self.activations = 0
                self.steps = 0
                self.step_events = [threading.Event(), threading.Event()]

            def on_init(self):
                self.initializations += 1

            def on_activation(self):
                self.activations += 1

            def worker(self):
                self.steps += 1
                self.step_events[self.activations - 1].set()
                self.wait()

        worker = CountingWorker()
        try:
            self.assertTrue(worker.activate("one"))
            self.assertTrue(worker.step_events[0].wait(2))
            self.assertTrue(worker.deactivate(timeout=2))

            self.assertTrue(worker.activate("two"))
            self.assertTrue(worker.step_events[1].wait(2))
            self.assertTrue(worker.deactivate(timeout=2))

            self.assertEqual(worker.initializations, 1)
            self.assertEqual(worker.activations, 2)
            self.assertEqual(worker.steps, 2)
        finally:
            worker.shutdown(timeout=2)

    def test_deactivation_timeout_prevents_reactivation_until_thread_exits(self):
        class BlockingWorker(Worker):
            def __init__(self):
                super().__init__("timeout-test")
                self.entered = threading.Event()
                self.release = threading.Event()
                self.activations = 0

            def on_activation(self):
                self.activations += 1

            def worker(self):
                self.entered.set()
                self.release.wait()

        worker = BlockingWorker()
        try:
            self.assertTrue(worker.activate("first"))
            self.assertTrue(worker.entered.wait(2))
            self.assertFalse(worker.deactivate(timeout=0))
            self.assertFalse(worker.activate("second"))
            self.assertEqual(worker.activations, 1)

            worker.release.set()
            self.assertTrue(worker.deactivate(timeout=2))
            self.assertTrue(worker.activate("second"))
            self.assertTrue(worker.deactivate(timeout=2))
            self.assertEqual(worker.activations, 2)
        finally:
            worker.release.set()
            worker.shutdown(timeout=2)

    def test_concurrent_shutdown_waits_for_on_stop_completion(self):
        class BlockingCleanupWorker(Worker):
            def __init__(self):
                super().__init__("cleanup-test")
                self.cleanup_entered = threading.Event()
                self.release_cleanup = threading.Event()
                self.cleanup_calls = 0

            def worker(self):
                pass

            def on_stop(self):
                self.cleanup_calls += 1
                self.cleanup_entered.set()
                self.release_cleanup.wait()

        worker = BlockingCleanupWorker()
        shutdown_results = []
        first_shutdown = threading.Thread(
            target=lambda: shutdown_results.append(worker.shutdown())
        )
        try:
            first_shutdown.start()
            self.assertTrue(worker.cleanup_entered.wait(2))
            self.assertFalse(worker.shutdown(timeout=0))

            worker.release_cleanup.set()
            first_shutdown.join(timeout=2)
            self.assertFalse(first_shutdown.is_alive())
            self.assertEqual(shutdown_results, [True])
            self.assertTrue(worker.shutdown())
            self.assertEqual(worker.cleanup_calls, 1)
        finally:
            worker.release_cleanup.set()
            first_shutdown.join(timeout=2)

    def test_shutdown_from_on_stop_does_not_wait_on_itself(self):
        class ReentrantCleanupWorker(Worker):
            def __init__(self):
                super().__init__("reentrant-cleanup-test")
                self.nested_result = None

            def worker(self):
                pass

            def on_stop(self):
                self.nested_result = self.shutdown(timeout=1)

        worker = ReentrantCleanupWorker()
        self.assertTrue(worker.shutdown(timeout=2))
        self.assertFalse(worker.nested_result)


if __name__ == "__main__":
    unittest.main()
