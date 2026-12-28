#!/home/pi/.venv/bin/python -B
"""Run S.Config with isolated demo data or real sensors and device settings. Outputs stay disabled."""

import argparse
from contextlib import ExitStack
from pathlib import Path
from queue import Queue
import sys
import time


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.append("/usr/lib/python3/dist-packages")  # System PyYAML on heater.

from DisplayLibrary.MDOB128064V2V.ssd1306_backend import SSD1306Backend
from periphery import I2C
from tempctrl import setup_sconfig_demo as demo
from tempctrl import tctrlmain as tc


def test_button(active_high, seconds):
    events = Queue()
    config = tc.load_button_config(active_high=active_high)
    handler = tc.make_button(events, config)
    pin = handler.buttons[0].gpio
    print(f"{config.gpio}: kurz druecken und loslassen. Ende mit Strg+C.", flush=True)
    previous = None
    deadline = None if seconds is None else time.monotonic() + seconds
    try:
        handler.start()
        while deadline is None or time.monotonic() < deadline:
            level = pin.read()
            if level != previous:
                print(f"{config.gpio}:", "HIGH" if level else "LOW", flush=True)
                previous = level
            while not events.empty():
                print("ButtonHandler:", events.get_nowait(), flush=True)
            time.sleep(0.01)
    finally:
        handler.buttonWorker.stop()
        pin.close()


def build_device_setup(stack, bus_path, oled, adapter):
    """Use physical sensor IDs and measurements. Never energize outputs during commissioning."""
    from threading import Lock
    from Tools.check_platform.check_platform import is_raspberry_pi

    if not is_raspberry_pi():
        raise RuntimeError("Device setup requires a Raspberry Pi.")
    from OneWire.ds18b20.ds18b20 import DS18B20
    from OneWire.ds2482_100.onewire import OneWireDeviceId
    from OneWire.ds2482_100.ds2482 import DS2482
    from tempctrl.rpi_display_sensor_test import close_master, measure, select_sensor

    master = DS2482(device=bus_path)
    stack.callback(close_master, master)
    if not master.reset() or not master.set_configuration(active_pullup=True):
        raise RuntimeError(f"DS2482 init failed: {master.i2cError}")
    lock = Lock()
    sensors = {}

    def discover():
        with lock:
            if not master.search_rom():
                raise RuntimeError(f"1-Wire search failed: {master.searchError}")
            found = {}
            for raw_id in master.device_ids:
                rom = OneWireDeviceId(raw_id)
                if rom.family_code == DS18B20.FAMILY_CODE:
                    found[f"{rom.raw_id:016X}"] = select_sensor(master, rom.raw_id)
            sensors.clear()
            sensors.update(found)
            return list(found)

    def read(sensor_id):
        with lock:
            temperature, _status = measure(sensors[sensor_id])
            return temperature

    return tc.TempCtrlApp(
        display=tc.build_display(backend=oled),
        input_adapter=adapter,
        discover_sensor_ids=discover,
        read_initial_values=lambda ids: {sensor_id: read(sensor_id) for sensor_id in ids},
        read_setup_sensor_value=read,
        apply_output_levels=lambda levels: print("Outputs disabled:", levels, flush=True),
    )


def run_setup(active_high, seconds, *, device_setup):
    bus_path = tc.device_i2c_bus()
    with ExitStack() as stack:
        bus = I2C(bus_path)
        stack.callback(bus.close)
        oled = SSD1306Backend(bus)
        stack.callback(oled.display_off)
        adapter = tc.make_hardware_input_adapter(simulation=False, active_high=active_high)
        if device_setup:
            print("Device setup:", tc.device_settings_path(), "(outputs disabled)", flush=True)
            app = build_device_setup(stack, bus_path, oled, adapter)
        else:
            app = demo.build_demo_app(input_adapter=adapter, backend=oled)
            print("S.Config demo: simulated sensors, no device settings.", flush=True)
        app.run(runtime_seconds=seconds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--device-setup", action="store_true", help="use real sensors and persistent device settings, outputs disabled")
    modes.add_argument("--button-test", action="store_true", help="show configured GPIO levels and button events")
    parser.add_argument("--active-high", action="store_true", default=None, help="override the configured polarity for this run")
    parser.add_argument("--seconds", type=float, help="stop automatically after this many seconds")
    args = parser.parse_args()
    try:
        if args.button_test:
            test_button(args.active_high, args.seconds)
        else:
            run_setup(args.active_high, args.seconds, device_setup=args.device_setup)
    except KeyboardInterrupt:
        pass
