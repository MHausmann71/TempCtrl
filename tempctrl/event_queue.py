"""Thread-safe FIFO queue for operating-mode event names."""

from queue import Empty, Queue


class EventQueue:
    """Unbounded event queue shared by producers and one controller."""

    def __init__(self) -> None:
        self._queue: Queue[str] = Queue()

    def put(self, event: str) -> None:
        """Enqueue a nonempty event name."""
        if not isinstance(event, str) or not event.strip():
            raise ValueError("Event name must be a nonempty string.")
        self._queue.put(event)

    def get(self, timeout: float | None = None) -> str:
        """Get the next event; raise queue.Empty if timeout expires.

        None waits indefinitely; zero is nonblocking.
        """
        return self._queue.get(timeout=timeout)


__all__ = ["EventQueue", "Empty"]
