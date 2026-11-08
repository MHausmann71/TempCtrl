"""Raspberry Pi hardware test for an SSD1306 and a DS18B20 via DS2482."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime
import logging
import math
from pathlib import Path
import time


logger = logging.getLogger(__name__)
MEASUREMENT_INTERVAL = 5.0
FONT_DIR = Path(__file__).resolve().parents[2] / "DisplayLibrary" / "fonts"


def parse_rom(value: str) -> int:
    """Parse the 64-bit integer representation used by OneWireDeviceId."""
    try:
        rom = int(value, 16)
    except ValueError as error:
        raise argparse.ArgumentTypeError("ROM must be a hexadecimal integer") from error
    if not 0 <= rom < 1 << 64:
        raise argparse.ArgumentTypeError("ROM must fit in 64 bits")
    return rom


def select_sensor(master, selected_rom: int | None):
    """Search once, select a DS18B20, and validate ROM, scratchpad and power."""
    from OneWire.ds18b20.ds18b20 import DS18B20
    from OneWire.ds2482_100.onewire import OneWireDeviceId

    if not master.search_rom():
        raise RuntimeError(f"1-Wire ROM search failed: {master.searchError}")
    ids = [OneWireDeviceId(raw_id) for raw_id in master.device_ids]
    sensors = [rom for rom in ids if rom.family_code == DS18B20.FAMILY_CODE]
    for rom in ids:
        logger.info("Found ROM 0x%016X, family 0x%02X, CRC %s",
                    rom.raw_id, rom.family_code, "OK" if rom.valid else "INVALID")
    if not sensors:
        raise RuntimeError("No DS18B20 found")
    if selected_rom is None:
        if len(sensors) != 1:
            raise RuntimeError("Multiple DS18B20 found; select one with --rom")
        rom = sensors[0]
    else:
        rom = next((item for item in sensors if item.raw_id == selected_rom), None)
        if rom is None:
            raise RuntimeError(f"Selected DS18B20 0x{selected_rom:016X} not found")
    if not rom.valid:
        raise RuntimeError(f"DS18B20 0x{rom.raw_id:016X} ROM CRC invalid")
    sensor = DS18B20(master, rom)
    # check() repeats the ROM search; the selected device is already in its result.
    if sensor.read_scratchpad() is None:
        raise RuntimeError(f"DS18B20 scratchpad check failed: {sensor.error.name}")
    power = sensor.read_power_supply()
    if power is None:
        raise RuntimeError(f"DS18B20 power check failed: {sensor.error.name}")
    if not power:
        raise RuntimeError("DS18B20 parasite power is not supported; use external power")
    logger.info("Selected DS18B20 0x%016X, ROM and scratchpad CRC OK, resolution %s bit",
                rom.raw_id, sensor.resolution)
    return sensor


def measure(sensor) -> tuple[float | None, str]:
    """Return only a fresh, CRC-checked conversion, or an explicit error."""
    if not sensor.start_temperature_conversion():
        logger.error("Temperature conversion failed: %s", sensor.error.name)
        return None, "CONV ERROR"
    temperature = sensor.read_temperature_value()
    if temperature is None:
        logger.error("Temperature read failed: %s", sensor.error.name)
        return None, "READ ERROR"
    if not math.isfinite(temperature) or not -55 <= temperature <= 125:
        logger.error("Temperature out of DS18B20 range: %s", temperature)
        return None, "READ ERROR"
    logger.info("DS18B20 0x%016X: %.2f C", sensor.rom_id.raw_id, temperature)
    return temperature, "OK"


def make_display(backend):
    from DisplayLibrary.graphicsLib import Display, Font, RegionSpec

    font_8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
    font_24 = Font.from_file(FONT_DIR / "arial_24.json")
    font_36 = Font.from_file(FONT_DIR / "arial_36.json")
    display = Display(backend=backend, regions=[
        RegionSpec("header", 8, font_8),
        RegionSpec("main", 48, font_24),
        RegionSpec("footer", 8, font_8),
    ])
    return display, font_8, font_36


def render(display, font_8, font_36, now: datetime,
           temperature: float | None, status: str) -> None:
    """Redraw the test layout without leaving any prior temperature visible."""
    header = display.region("header")
    main = display.region("main")
    footer = display.region("footer")
    header.clear()
    main.clear()
    footer.clear()
    header.draw_text(1, 0, now.strftime("%d.%m.%y"), align="left")
    header.draw_text(127, 0, now.strftime("%H:%M"), align="right")
    main.draw_line(0, 0, 127, 0, value=True)
    main.draw_line(0, 47, 127, 47, value=True)
    main.draw_text(1, 2, "Raumtemp:", font=font_8, align="left")
    text = "--" if temperature is None else f"{temperature:+.0f}\N{DEGREE SIGN}"
    main.draw_text(125, 11, text, font=font_36, align="right")
    footer.draw_text(1, 0, "DS:", align="left")
    footer.draw_text(127, 0, status, align="right")
    display.update()


def run_loop(display, font_8, font_36, sensor) -> None:
    temperature = None
    status = "START"
    next_measurement = time.monotonic()
    next_display = next_measurement
    while True:
        now = time.monotonic()
        if now >= next_measurement:
            # Do not present the previous reading as current while converting.
            temperature, status = None, "MEASURING"
            render(display, font_8, font_36, datetime.now(), temperature, status)
            temperature, status = measure(sensor)
            now = time.monotonic()
            next_measurement += MEASUREMENT_INTERVAL
            while next_measurement <= now:
                next_measurement += MEASUREMENT_INTERVAL
            next_display = now
        if now >= next_display:
            render(display, font_8, font_36, datetime.now(), temperature, status)
            next_display = time.monotonic() + 1.0
        time.sleep(max(0.0, min(next_measurement, next_display) - time.monotonic()))


def close_master(master) -> None:
    if not master.close():
        raise RuntimeError(f"DS2482 close failed: {master.i2cError}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rom", type=parse_rom, help="DS18B20 ROM as a 64-bit hex integer")
    parser.add_argument("--bus", default="/dev/i2c-1", help="I2C device (default: /dev/i2c-1)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        from Tools.check_platform.check_platform import is_raspberry_pi

        if not is_raspberry_pi():
            raise RuntimeError("This hardware test requires a Raspberry Pi; simulation is disabled")
        # Import only after the platform check: DS2482 otherwise selects a simulator.
        from periphery import I2C
        from DisplayLibrary.MDOB128064V2V.ssd1306_backend import SSD1306Backend
        from OneWire.ds2482_100.ds2482 import DS2482

        with ExitStack() as stack:
            i2c = I2C(args.bus)
            stack.callback(i2c.close)
            backend = SSD1306Backend(i2c)
            stack.callback(backend.display_off)
            display, font_8, font_36 = make_display(backend)
            render(display, font_8, font_36, datetime.now(), None, "START")
            master = DS2482(device=args.bus)
            stack.callback(close_master, master)
            if not master.reset():
                raise RuntimeError(f"DS2482 reset failed: {master.i2cError}")
            if not master.set_configuration(active_pullup=True):
                raise RuntimeError(f"DS2482 configuration failed: {master.i2cError}")
            sensor = select_sensor(master, args.rom)
            run_loop(display, font_8, font_36, sensor)
    except KeyboardInterrupt:
        logger.info("Stopped by user")
        return 0
    except Exception:
        logger.exception("Hardware test failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
