"""Explicit registry of worker constructors keyed by worker ID."""

from collections.abc import Callable
from typing import Hashable

from tempctrl.worker import Worker


WorkerFactory = Callable[[Hashable], Worker]

# Applications can add worker-ID-to-factory entries here or pass a registry to
# WorkerManager directly.
WORKER_REGISTRY: dict[Hashable, WorkerFactory] = {}
