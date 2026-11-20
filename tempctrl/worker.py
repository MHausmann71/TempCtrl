"""Base class for persistent, general-purpose workers."""

from abc import ABC, abstractmethod
from collections import deque
import logging
import threading
import time
from typing import Hashable


logger = logging.getLogger(__name__)


class Worker(ABC):
    """A persistent worker whose lifecycle hooks run on its execution thread."""

    def __init__(self, worker_id: Hashable) -> None:
        self.worker_id = worker_id
        self._condition = threading.Condition()
        self._pending_modes: deque[object] = deque()
        self._mode: object | None = None
        self._thread: threading.Thread | None = None
        self._initialized = False
        self._deactivation_requested = False
        self._shutdown_requested = False
        self._failed = False
        self._stop_started = False
        self._stop_completed = False
        self._stop_thread: threading.Thread | None = None

    @property
    def mode(self) -> object | None:
        """The current mode, updated before its change hook is called."""
        with self._condition:
            return self._mode

    @property
    def is_running(self) -> bool:
        """Whether the worker's execution thread is still alive."""
        with self._condition:
            return self._thread is not None and self._thread.is_alive()

    def activate(self, mode: object) -> bool:
        """Start an activation thread unless this worker is unavailable or running."""
        with self._condition:
            if self._failed or self._shutdown_requested:
                return False
            if self._thread is not None and self._thread.is_alive():
                return False

            self._mode = mode
            self._pending_modes.clear()
            self._deactivation_requested = False
            thread = threading.Thread(
                target=self._run,
                name=f"Worker-{self.worker_id}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def set_mode(self, mode: object) -> bool:
        """Queue a mode change for delivery on the active worker thread."""
        with self._condition:
            if (
                self._thread is None
                or not self._thread.is_alive()
                or self._deactivation_requested
                or self._shutdown_requested
                or self._failed
            ):
                return False
            self._pending_modes.append(mode)
            self._condition.notify_all()
            return True

    def wait(self, timeout: float | None = None) -> bool:
        """Wait interruptibly; return True for mode change or deactivation."""
        with self._condition:
            awakened = self._condition.wait_for(
                lambda: bool(self._pending_modes)
                or self._deactivation_requested
                or self._shutdown_requested,
                timeout,
            )
            return bool(awakened)

    def deactivate(self, timeout: float | None = None) -> bool:
        """Request the current run to end and optionally wait for thread exit."""
        with self._condition:
            thread = self._thread
            if thread is None or not thread.is_alive():
                return True
            self._deactivation_requested = True
            self._condition.notify_all()

        if thread is threading.current_thread():
            return False
        thread.join(timeout)
        return not thread.is_alive()

    def shutdown(self, timeout: float | None = None) -> bool:
        """Stop permanently, waiting up to timeout for thread exit and cleanup.

        If this caller claims and executes ``on_stop()``, the hook runs
        synchronously and cannot be interrupted by the timeout; the method
        returns after that hook completes. A lifecycle hook calling shutdown
        on its own worker returns False rather than waiting on itself.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            self._shutdown_requested = True
            thread = self._thread
            active = thread is not None and thread.is_alive()
            if active:
                self._deactivation_requested = True
                self._condition.notify_all()
            current_thread = threading.current_thread()
            if (
                thread is current_thread
                or (self._stop_started and self._stop_thread is current_thread)
            ):
                return False
            invoke_stop = not active and self._claim_stop_locked()

        if invoke_stop:
            self._execute_stop()

        if thread is not None:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            thread.join(remaining)
            if thread.is_alive():
                return False

        with self._condition:
            invoke_stop = self._claim_stop_locked()
        if invoke_stop:
            self._execute_stop()

        with self._condition:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            self._condition.wait_for(lambda: self._stop_completed, remaining)
            return self._stop_completed and (thread is None or not thread.is_alive())

    def on_init(self) -> None:
        """Initialize persistent instance state once, before the first activation."""

    def on_activation(self) -> None:
        """Prepare for one activation."""

    @abstractmethod
    def worker(self) -> None:
        """Perform one unit of work."""

    def on_mode_changed(self, old: object, new: object) -> None:
        """Handle a mode change between work steps."""

    def on_deactivation(self) -> None:
        """Finish one activation."""

    def on_stop(self) -> None:
        """Release persistent resources during permanent shutdown or failure."""

    def _invoke(self, hook: str, *args: object) -> bool:
        try:
            getattr(self, hook)(*args)
            return True
        except Exception:
            logger.exception("Worker %s failed in %s", self.worker_id, hook)
            with self._condition:
                self._failed = True
                self._deactivation_requested = True
                self._condition.notify_all()
            return False

    def _claim_stop_locked(self) -> bool:
        if self._stop_started:
            return False
        self._stop_started = True
        self._stop_thread = threading.current_thread()
        return True

    def _execute_stop(self) -> None:
        try:
            self._invoke("on_stop")
        finally:
            with self._condition:
                self._stop_completed = True
                self._condition.notify_all()

    def _run(self) -> None:
        initialized = False
        activation_started = False
        try:
            with self._condition:
                if not self._initialized:
                    self._initialized = True
                    initialize = True
                else:
                    initialize = False

            if initialize:
                initialized = self._invoke("on_init")
            else:
                initialized = True

            if initialized:
                activation_started = True
                if self._invoke("on_activation"):
                    while True:
                        if not self._process_pending_modes():
                            break
                        with self._condition:
                            if self._deactivation_requested or self._shutdown_requested:
                                break
                        if not self._invoke("worker"):
                            break
        finally:
            if activation_started:
                self._invoke("on_deactivation")
            with self._condition:
                invoke_stop = (
                    (self._shutdown_requested or self._failed)
                    and self._claim_stop_locked()
                )
            if invoke_stop:
                self._execute_stop()

    def _process_pending_modes(self) -> bool:
        while True:
            with self._condition:
                if not self._pending_modes:
                    return True
                old = self._mode
                new = self._pending_modes.popleft()
                self._mode = new
            if not self._invoke("on_mode_changed", old, new):
                return False
