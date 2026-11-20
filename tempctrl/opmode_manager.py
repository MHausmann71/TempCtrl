"""Serialized operating-mode controller driven by a FIFO event queue."""

from queue import Empty

from tempctrl.event_queue import EventQueue
from tempctrl.opmode_config import OpModeConfig
from tempctrl.worker_manager import WorkerManager


class OpModeManager:
    """Coordinate configured modes and worker transitions.

    One controller must serialize start, process_one, and shutdown calls.
    Producers may concurrently enqueue events through ``events``. Published
    modes indicate that worker requests were accepted, not that asynchronous
    lifecycle hooks completed. After a transition failure, current_mode remains
    the last accepted mode for diagnostics; the actual worker set may already
    have changed. Further processing and startup are then prohibited.
    """

    def __init__(
        self,
        config: OpModeConfig,
        workers: WorkerManager,
        events: EventQueue | None = None,
    ) -> None:
        self._config = config
        self._workers = workers
        self._events = events if events is not None else EventQueue()
        self._current_mode: str | None = None
        self._failure: Exception | None = None
        self._shutdown_requested = False

    @property
    def events(self) -> EventQueue:
        """The central queue into which producers submit event names."""
        return self._events

    @property
    def current_mode(self) -> str | None:
        """Last accepted mode, or None before successful startup."""
        return self._current_mode

    def start(self, timeout: float | None = None) -> None:
        """Apply the initial mode once; timeout is the worker transition timeout."""
        self._ensure_operational()
        if self._current_mode is not None:
            raise RuntimeError("OpModeManager has already started.")
        self._apply(self._config.initial_mode, timeout)

    def process_one(
        self,
        timeout: float | None = None,
        transition_timeout: float | None = None,
    ) -> bool:
        """Process one event; return False when the queue wait times out.

        A timeout of zero is nonblocking. Unknown, null, and same-mode events
        are consumed and return True without changing workers. The separate
        transition_timeout is passed to WorkerManager for outgoing workers.
        """
        self._ensure_operational()
        if self._current_mode is None:
            raise RuntimeError("OpModeManager has not started.")
        try:
            event = self._events.get(timeout=timeout)
        except Empty:
            return False
        target = self._config.target_mode(self._current_mode, event)
        if target is not None and target != self._current_mode:
            self._apply(target, transition_timeout)
        return True

    def shutdown(self, timeout: float | None = None) -> bool:
        """Permanently stop workers; retry if WorkerManager reports incompletion.

        The timeout is passed through to WorkerManager, which applies it per
        worker and may exceed it when a cleanup hook executes synchronously.
        """
        self._shutdown_requested = True
        return self._workers.shutdown(timeout=timeout)

    def _ensure_operational(self) -> None:
        if self._shutdown_requested:
            raise RuntimeError("OpModeManager is shut down.")
        if self._failure is not None:
            raise RuntimeError("OpModeManager failed during a worker transition.") from self._failure

    def _apply(self, mode: str, timeout: float | None) -> None:
        worker_ids = self._config.active_workers(mode)
        try:
            accepted = self._workers.transition(mode, worker_ids, timeout=timeout)
            if not accepted:
                raise RuntimeError(f"WorkerManager rejected transition to {mode!r}.")
        except Exception as error:
            self._failure = error
            raise
        self._current_mode = mode
