#!/home/pi/.venv/bin/python -B
"""Run the S.Config demo on the Pi's OLED and encoder, with simulated sensors."""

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
from Tools.Buttons.ButtonHandler import ButtonHandler
from Tools.RotarySwitch.RotarySwitch import RotarySwitch
from tempctrl import setup_sconfig_demo as demo
from tempctrl import tctrlmain as tc


def make_button(queue, active_high):
    handler = ButtonHandler(queue2Main=queue, scanRate_ms=5)
    handler.add_button(
        name="EncoderButton", gpio="GPIO26", polarity=active_high,
        debounce_ms=30, doubleclick_ms=500, longclick_ms=1000, extralongclick_ms=2000,
    )
    return handler


def test_button(active_high, seconds):
    events = Queue()
    handler = make_button(events, active_high)
    pin = handler.buttons[0].gpio
    print("GPIO26: kurz druecken und loslassen. Ende mit Strg+C.", flush=True)
    previous = None
    deadline = None if seconds is None else time.monotonic() + seconds
    try:
        handler.start()
        while deadline is None or time.monotonic() < deadline:
            level = pin.read()
            if level != previous:
                print("GPIO26:", "HIGH" if level else "LOW", flush=True)
                previous = level
            while not events.empty():
                print("ButtonHandler:", events.get_nowait(), flush=True)
            time.sleep(0.01)
    finally:
        handler.buttonWorker.stop()
        pin.close()


def run_demo(active_high, seconds):
    with ExitStack() as stack:
        bus = I2C("/dev/i2c-1")
        stack.callback(bus.close)
        oled = SSD1306Backend(bus)
        stack.callback(oled.display_off)
        # Reuse the demo's display layout and event loop for this process only.
        tc.WindowDisplayBackend = lambda **kwargs: oled
        demo.make_hardware_input_adapter = lambda: tc.QueueInputAdapter(
            rotary_factory=lambda q: RotarySwitch(A="GPIO13", B="GPIO19", Queue2Main=q),
            button_factory=lambda q: make_button(q, active_high),
        )
        app = demo.build_demo_app()
        print("S.Config: Warnung mit kurzem Klick bestaetigen. Ende mit Strg+C.", flush=True)
        app.run(runtime_seconds=seconds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--button-test", action="store_true", help="show GPIO26 levels and button events")
    parser.add_argument("--active-high", action="store_true", help="use a button that connects to HIGH when pressed")
    parser.add_argument("--seconds", type=float, help="stop automatically after this many seconds")
    args = parser.parse_args()
    try:
        if args.button_test:
            test_button(args.active_high, args.seconds)
        else:
            run_demo(args.active_high, args.seconds)
    except KeyboardInterrupt:
        pass
