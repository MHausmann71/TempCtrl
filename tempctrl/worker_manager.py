"""Registry and lifecycle coordination for general-purpose workers."""

from collections.abc import Iterable, Mapping
import logging
import threading
import time
from typing import Hashable

from tempctrl.worker import Worker
from tempctrl.worker_registry import WORKER_REGISTRY, WorkerFactory


logger = logging.getLogger(__name__)


class DefaultWorker(Worker):
    """Fallback worker that sleeps interruptibly until its state changes."""

    def worker(self) -> None:
        self.wait()


class WorkerTransitionError(RuntimeError):
    """A lifecycle request failed while applying a worker selection."""

    def __init__(self, worker_id: Hashable, operation: str, reason: str) -> None:
        self.worker_id = worker_id
        self.operation = operation
        self.reason = reason
        super().__init__(f"Worker {worker_id!r} {operation} failed: {reason}")


class WorkerShutdownError(RuntimeError):
    """One or more workers did not finish permanent shutdown."""

    def __init__(self, worker_ids: Iterable[Hashable]) -> None:
        self.worker_ids = tuple(worker_ids)
        super().__init__(
            "Worker shutdown did not complete for: "
            + ", ".join(repr(worker_id) for worker_id in self.worker_ids)
        )


class WorkerManager:
    """Owns one persistent worker instance for each configured worker ID.

    The controller must serialize calls to ``transition()`` and ``shutdown()``.
    Transition failures are not rolled back: successful outgoing deactivations,
    retained-worker mode requests, and incoming activations before the failure
    may already have been accepted. The manager tracks accepted activation
    state so later transitions and shutdown can reconcile every instance.
    A successful transition means each lifecycle request was accepted by the
    Worker API; lifecycle hooks themselves execute asynchronously.
    A lifecycle-request failure poisons this manager: that call raises
    ``WorkerTransitionError`` and later transitions raise ``RuntimeError``.
    """

    def __init__(
        self,
        worker_ids: Iterable[Hashable],
        registry: Mapping[Hashable, WorkerFactory] | None = None,
    ) -> None:
        self.worker_ids = tuple(worker_ids)
        try:
            configured = set(self.worker_ids)
        except TypeError as error:
            raise ValueError("Worker IDs must be hashable.") from error
        if len(configured) != len(self.worker_ids):
            raise ValueError("Configured worker IDs must be unique.")

        factories = WORKER_REGISTRY if registry is None else registry
        self._workers: dict[Hashable, Worker] = {}
        for worker_id in self.worker_ids:
            factory = factories.get(worker_id)
            if factory is None:
                logger.warning(
                    "No worker registered for ID %r; using DefaultWorker",
                    worker_id,
                )
                worker = DefaultWorker(worker_id)
            else:
                try:
                    worker = factory(worker_id)
                except Exception as error:
                    raise ValueError(
                        f"Could not construct worker {worker_id!r}: {error}"
                    ) from error
                if not isinstance(worker, Worker):
                    raise TypeError(
                        f"Factory for worker {worker_id!r} must return a Worker."
                    )
            self._workers[worker_id] = worker

        self._active_ids: set[Hashable] = set()
        self._last_mode: object = _UNSET
        self._last_active_ids: frozenset[Hashable] = frozenset()
        self._shutdown_requested = False
        self._shutdown_completed_ids: set[Hashable] = set()
        self._transition_failure: WorkerTransitionError | None = None

    def get_worker(self, worker_id: Hashable) -> Worker:
        """Return the persistent worker instance for a configured ID."""
        try:
            return self._workers[worker_id]
        except KeyError:
            raise KeyError(f"Unknown worker ID: {worker_id!r}") from None

    @property
    def workers(self) -> Mapping[Hashable, Worker]:
        """Snapshot mapping of configured IDs to persistent worker instances."""
        return self._workers.copy()

    def transition(
        self,
        mode: object,
        active_worker_ids: Iterable[Hashable],
        timeout: float | None = None,
    ) -> bool:
        """Request a mode transition for the resolved active worker IDs.

        ``timeout`` is an overall deadline for outgoing deactivations. If an
        outgoing worker has not exited when it expires, the transition stops
        before retained workers receive mode changes or incoming workers start.
        Earlier successful requests are not undone.
        """
        if self._shutdown_requested:
            raise RuntimeError("Worker manager has been shut down.")
        if self._transition_failure is not None:
            raise RuntimeError(
                "Worker manager is unusable after a failed transition."
            ) from self._transition_failure

        target_ids = self._validate_active_ids(active_worker_ids)
        target_set = set(target_ids)
        if self._last_mode is not _UNSET and mode == self._last_mode:
            if target_set == self._last_active_ids:
                return True

        deadline = None if timeout is None else time.monotonic() + timeout
        leaving = self._ordered(self._active_ids - target_set)
        retained = self._ordered(self._active_ids & target_set)
        entering = self._ordered(target_set - self._active_ids)

        for worker_id in leaving:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                completed = self._workers[worker_id].deactivate(timeout=remaining)
            except Exception as error:
                self._raise_transition_failure(
                    WorkerTransitionError(worker_id, "deactivation", str(error)),
                    error,
                )
            if not completed:
                self._raise_transition_failure(
                    WorkerTransitionError(
                        worker_id,
                        "deactivation",
                        "thread did not exit before the transition timeout",
                    )
                )
            self._active_ids.remove(worker_id)

        for worker_id in retained:
            try:
                accepted = self._workers[worker_id].set_mode(mode)
            except Exception as error:
                self._raise_transition_failure(
                    WorkerTransitionError(worker_id, "mode change", str(error)),
                    error,
                )
            if not accepted:
                self._raise_transition_failure(
                    WorkerTransitionError(
                        worker_id, "mode change", "Worker API rejected the request"
                    )
                )

        for worker_id in entering:
            try:
                accepted = self._workers[worker_id].activate(mode)
            except Exception as error:
                self._raise_transition_failure(
                    WorkerTransitionError(worker_id, "activation", str(error)),
                    error,
                )
            if not accepted:
                self._raise_transition_failure(
                    WorkerTransitionError(
                        worker_id, "activation", "Worker API rejected the request"
                    )
                )
            self._active_ids.add(worker_id)

        self._last_mode = mode
        self._last_active_ids = frozenset(target_set)
        return True

    def _raise_transition_failure(
        self,
        failure: WorkerTransitionError,
        cause: Exception | None = None,
    ) -> None:
        """Poison this manager after any failed lifecycle request."""
        self._transition_failure = failure
        if cause is not None:
            raise failure from cause
        raise failure

    def shutdown(self, timeout: float | None = None) -> bool:
        """Permanently stop all instances, reporting IDs that remain incomplete.

        ``timeout`` is passed separately to every worker, so total elapsed time
        can exceed it. A worker whose caller executes ``on_stop()`` synchronously
        may also exceed the timeout while that hook runs. The controller must
        serialize this call with transitions.
        """
        self._shutdown_requested = True
        incomplete = []
        for worker_id in self.worker_ids:
            if worker_id in self._shutdown_completed_ids:
                continue
            try:
                completed = self._workers[worker_id].shutdown(timeout=timeout)
            except Exception:
                logger.exception("Worker %s failed during shutdown", worker_id)
                completed = False
            if completed:
                self._shutdown_completed_ids.add(worker_id)
            else:
                incomplete.append(worker_id)
        self._active_ids.clear()
        if incomplete:
            raise WorkerShutdownError(incomplete)
        return True

    def _validate_active_ids(
        self,
        active_worker_ids: Iterable[Hashable],
    ) -> tuple[Hashable, ...]:
        try:
            supplied = tuple(active_worker_ids)
            requested = set(supplied)
        except TypeError as error:
            raise ValueError("Active worker IDs must be hashable.") from error
        unknown = requested.difference(self._workers)
        if unknown:
            unknown_ids = tuple(
                worker_id for worker_id in supplied if worker_id in unknown
            )
            raise ValueError(f"Unknown worker IDs: {unknown_ids!r}")
        return self._ordered(requested)

    def _ordered(self, worker_ids: Iterable[Hashable]) -> tuple[Hashable, ...]:
        selected = set(worker_ids)
        return tuple(worker_id for worker_id in self.worker_ids if worker_id in selected)


_UNSET = object()
