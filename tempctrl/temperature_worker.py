"""Hardware-independent polling worker for temperature measurements."""

from collections.abc import Callable
import math
from typing import Hashable

from tempctrl.worker import Worker


TemperatureResult = tuple[float | None, str]


class TemperatureWorker(Worker):
    """Poll a temperature source and publish fresh results.

    ``read_temperature()`` returns ``(temperature, status)`` using the sensor
    test's convention: ``(value, "OK")`` on success and ``(None, reason)`` on
    expected measurement failure. A non-OK status always publishes None even
    if the source supplies a stale value. An OK value must be finite.
    ``publish_result(temperature, status)`` receives each normalized result.

    Both callables run on the worker thread and should return promptly.
    Unexpected exceptions and malformed results fail the worker through the
    base class's normal failure path. The interval begins after each callback;
    a mode change can interrupt the wait and cause an earlier next reading.
    """

    def __init__(
        self,
        worker_id: Hashable,
        read_temperature: Callable[[], TemperatureResult],
        publish_result: Callable[[float | None, str], None],
        interval: float,
    ) -> None:
        super().__init__(worker_id)
        if isinstance(interval, bool) or not isinstance(interval, (int, float)):
            raise ValueError("Temperature polling interval must be a positive finite number.")
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("Temperature polling interval must be a positive finite number.")
        if not callable(read_temperature) or not callable(publish_result):
            raise TypeError("Temperature source and result callback must be callable.")
        self._read_temperature = read_temperature
        self._publish_result = publish_result
        self._interval = interval

    def worker(self) -> None:
        temperature, status = self._read_temperature()
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Temperature result status must be a nonempty string.")
        if status != "OK":
            temperature = None
        elif (
            isinstance(temperature, bool)
            or not isinstance(temperature, (int, float))
            or not math.isfinite(temperature)
        ):
            raise ValueError("An OK temperature result must contain a finite number.")
        self._publish_result(temperature, status)
        self.wait(self._interval)
