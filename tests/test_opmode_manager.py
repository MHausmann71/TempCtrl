"""Tests for the event queue and serialized operating-mode controller."""

from queue import Empty
import threading
import unittest
from unittest.mock import Mock, call

from tempctrl.event_queue import EventQueue
from tempctrl.opmode_config import OpModeConfig
from tempctrl.opmode_manager import OpModeManager
from tempctrl.worker import Worker
from tempctrl.worker_manager import WorkerManager, WorkerShutdownError, WorkerTransitionError


def make_config():
    return OpModeConfig({
        "initial_mode": "A",
        "opmodes": ["A", "B", "C"],
        "workers": {
            "first": [1, 0, 1],
            "second": [0, 1, 1],
        },
        "transitions": {
            "NEXT": ["B", "C", "A"],
            "NULL": [None, None, None],
            "SAME": ["A", "B", "C"],
        },
    })


class EventQueueTests(unittest.TestCase):
    def test_fifo_multiple_producers_and_empty_queue(self):
        events = EventQueue()
        first_done = threading.Event()

        def first_producer():
            events.put("one")
            events.put("two")
            first_done.set()

        def second_producer():
            if first_done.wait(2):
                events.put("three")

        first = threading.Thread(target=first_producer)
        second = threading.Thread(target=second_producer)
        first.start()
        second.start()
        first.join(2)
        second.join(2)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([events.get(0) for _ in range(3)], ["one", "two", "three"])
        with self.assertRaises(Empty):
            events.get(0)
        with self.assertRaises(ValueError):
            events.put("")


class OpModeManagerTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.workers = Mock(spec=WorkerManager)
        self.workers.transition.return_value = True
        self.workers.shutdown.return_value = True
        self.events = EventQueue()
        self.manager = OpModeManager(self.config, self.workers, self.events)

    def test_startup_publishes_only_after_acceptance(self):
        self.assertIsNone(self.manager.current_mode)

        def accept(mode, workers, timeout):
            self.assertIsNone(self.manager.current_mode)
            return True

        self.workers.transition.side_effect = accept
        self.manager.start(timeout=3)
        self.assertEqual(self.manager.current_mode, "A")
        self.workers.transition.assert_called_once_with("A", ("first",), timeout=3)
        with self.assertRaisesRegex(RuntimeError, "already started"):
            self.manager.start()

    def test_fifo_processing_uses_current_mode_for_each_lookup(self):
        self.manager.start()
        self.events.put("NEXT")
        self.events.put("NEXT")
        self.events.put("NEXT")
        for expected in ("B", "C", "A"):
            self.assertTrue(self.manager.process_one(timeout=0, transition_timeout=2))
            self.assertEqual(self.manager.current_mode, expected)
        self.assertEqual(self.workers.transition.call_args_list, [
            call("A", ("first",), timeout=None),
            call("B", ("second",), timeout=2),
            call("C", ("first", "second"), timeout=2),
            call("A", ("first",), timeout=2),
        ])
        self.assertFalse(self.manager.process_one(timeout=0))

    def test_ignored_events_do_not_call_worker_manager(self):
        self.manager.start()
        for event in ("UNKNOWN", "NULL", "SAME"):
            self.events.put(event)
            self.assertTrue(self.manager.process_one(timeout=0))
        self.assertEqual(self.manager.current_mode, "A")
        self.workers.transition.assert_called_once()

    def test_transition_failure_keeps_last_mode_and_shutdown_can_retry(self):
        self.manager.start()
        failure = WorkerTransitionError("second", "activation", "rejected")
        self.workers.transition.side_effect = failure
        self.events.put("NEXT")
        self.events.put("NEXT")
        with self.assertRaises(WorkerTransitionError) as caught:
            self.manager.process_one(timeout=0)
        self.assertIs(caught.exception, failure)
        self.assertEqual(self.manager.current_mode, "A")
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.manager.process_one(timeout=0)
        self.assertEqual(self.events.get(0), "NEXT")

        incomplete = WorkerShutdownError(["second"])
        self.workers.shutdown.side_effect = [incomplete, True]
        with self.assertRaises(WorkerShutdownError) as caught_shutdown:
            self.manager.shutdown(timeout=0)
        self.assertIs(caught_shutdown.exception, incomplete)
        self.assertTrue(self.manager.shutdown(timeout=2))
        self.assertEqual(self.workers.shutdown.call_args_list, [call(timeout=0), call(timeout=2)])
        with self.assertRaisesRegex(RuntimeError, "shut down"):
            self.manager.process_one(timeout=0)

    def test_startup_failure_does_not_publish_and_is_terminal(self):
        failure = WorkerTransitionError("first", "activation", "rejected")
        self.workers.transition.side_effect = failure
        with self.assertRaises(WorkerTransitionError) as caught:
            self.manager.start()
        self.assertIs(caught.exception, failure)
        self.assertIsNone(self.manager.current_mode)
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.manager.start()
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.manager.process_one(timeout=0)
        self.assertTrue(self.manager.shutdown())

    def test_processing_before_start_does_not_consume_events(self):
        self.events.put("NEXT")
        with self.assertRaisesRegex(RuntimeError, "not started"):
            self.manager.process_one(timeout=0)
        self.manager.start()
        self.assertTrue(self.manager.process_one(timeout=0))
        self.assertEqual(self.manager.current_mode, "B")

    def test_real_worker_manager_integration(self):
        class WaitingWorker(Worker):
            def worker(self):
                self.wait()

        config = make_config()
        workers = WorkerManager(config.worker_ids, {
            "first": WaitingWorker,
            "second": WaitingWorker,
        })
        manager = OpModeManager(config, workers)
        try:
            manager.start()
            manager.events.put("NEXT")
            self.assertTrue(manager.process_one(timeout=0, transition_timeout=2))
            self.assertEqual(manager.current_mode, "B")
            self.assertFalse(workers.get_worker("first").is_running)
            self.assertTrue(workers.get_worker("second").is_running)
        finally:
            self.assertTrue(manager.shutdown(timeout=2))


if __name__ == "__main__":
    unittest.main()
