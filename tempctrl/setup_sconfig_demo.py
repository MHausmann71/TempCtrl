"""Windows simulation for the S.Config setup browser."""

from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Sequence

from tempctrl.tctrlmain import (
    AppConfig,
    QueueInputAdapter,
    SensorConfig,
    TempCtrlApp,
    build_display,
    make_hardware_input_adapter,
    HEATING,
    COOLING,
)


logger = logging.getLogger(__name__)


def build_demo_app(*, zoom: int = 8, input_adapter: QueueInputAdapter | None = None, backend=None) -> TempCtrlApp:
    start = time.monotonic()
    sensors = {
        "28-000001": SensorConfig(
            sensor_id="28-000001",
            name="Living Room",
            output_id="OUT1",
            mode=HEATING,
            threshold=21.0,
            hysteresis=1.0,
            protection="Public",
        ),
        "28-000002": SensorConfig(
            sensor_id="28-000002",
            name="Bad",
            output_id="OUT2",
            mode=COOLING,
            threshold=24.0,
            hysteresis=1.0,
        ),
        "28-000099": SensorConfig(
            sensor_id="28-000099",
            name="Unavailable",
            output_id="OUT4",
            mode=HEATING,
            threshold=20.0,
            hysteresis=1.0,
        ),
        "ign": SensorConfig(
            sensor_id="ign",
            name="Ignored",
            output_id="OUT3",
            mode=HEATING,
            threshold=20.0,
            hysteresis=1.0,
        ),
    }

    def discover_sensor_ids() -> list[str]:
        return ["28-000001", "28-000002", "neu-1234", "ign"]

    def load_config() -> AppConfig:
        return AppConfig(
            room_name="Demo",
            sensors=sensors,
            setup_code_enabled=False,
            ignored_sensor_outputs={"ign": "OUT3"},
        )

    def read_initial_values(sensor_ids: list[str]) -> dict[str, float | None]:
        fixed = {
            "28-000001": 21.3,
            "28-000002": 26.1,
            "neu-1234": 18.2,
            "ign": 19.8,
        }
        return {sensor_id: fixed.get(sensor_id) for sensor_id in sensor_ids}

    def read_setup_sensor_value(sensor_id: str) -> float | None:
        elapsed = max(0.0, time.monotonic() - start)
        if sensor_id == "28-000001":
            return 20.0 + (elapsed * 0.3)
        stable = {
            "28-000002": 26.1,
            "neu-1234": 18.2,
            "ign": 19.8,
        }
        return stable.get(sensor_id)

    return TempCtrlApp(
        display=build_display(zoom=zoom, backend=backend),
        input_adapter=input_adapter if input_adapter is not None else make_hardware_input_adapter(),
        discover_sensor_ids=discover_sensor_ids,
        load_config=load_config,
        read_initial_values=read_initial_values,
        read_setup_sensor_value=read_setup_sensor_value,
        apply_output_levels=lambda _levels: None,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-seconds", type=float, default=None)
    parser.add_argument("--zoom", type=int, default=8)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO))
    app = build_demo_app(zoom=args.zoom)
    logger.info("Startup warning appears first; click OK to enter S.Config; long-click in browse requests completion.")
    try:
        app.run(runtime_seconds=args.runtime_seconds)
    except KeyboardInterrupt:
        logger.info("Stopped by user")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
