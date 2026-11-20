"""Hardware-independent tests for the Raspberry Pi hardware test."""

import argparse
import importlib.util
import logging
from pathlib import Path
import sys
import types
import unittest
from datetime import datetime
from unittest.mock import patch

from OneWire.ds2482_100.onewire import OneWireDeviceId


SCRIPT = Path(__file__).resolve().parents[1] / "tempctrl" / "rpi_display_sensor_test.py"
spec = importlib.util.spec_from_file_location("rpi_display_sensor_test", SCRIPT)
hardware_test = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hardware_test)


def rom_for(serial: int) -> int:
    low = (serial << 8) | 0x28
    return low | (OneWireDeviceId._crc8(low, 0x31) << 56)


class Master:
    def __init__(self, ids):
        self.device_ids = ids
        self.searchError = None
        self.searches = 0

    def search_rom(self):
        self.searches += 1
        return True


class Sensor:
    FAMILY_CODE = 0x28

    def __init__(self, master, rom):
        self.rom_id = rom
        self.resolution = 12
        self.error = types.SimpleNamespace(name="CRC_ERROR")
        self.scratchpad_ok = True
        self.power = True
        self.conversion_ok = True
        self.temperature = 23.5
        self.reads = 0

    def read_scratchpad(self):
        return [0] if self.scratchpad_ok else None

    def read_power_supply(self):
        return self.power

    def start_temperature_conversion(self):
        return self.conversion_ok

    def read_temperature_value(self):
        self.reads += 1
        return self.temperature


class RecordingBackend:
    width = 128
    height = 64

    def initialize(self):
        pass

    def update(self, buffer, pages):
        self.buffer = bytes(buffer)


class HardwareTestTests(unittest.TestCase):
    def test_select_searches_once_and_requires_selection(self):
        ids = [rom_for(1), rom_for(2)]
        master = Master(ids)
        with patch("OneWire.ds18b20.ds18b20.DS18B20", Sensor):
            with self.assertRaisesRegex(RuntimeError, "Multiple"):
                hardware_test.select_sensor(master, None)
            self.assertEqual(master.searches, 1)
            sensor = hardware_test.select_sensor(master, ids[1])
        self.assertEqual(master.searches, 2)
        self.assertEqual(sensor.rom_id.raw_id, ids[1])

    def test_invalid_missing_and_non_sensor_roms_are_rejected(self):
        good = rom_for(1)
        with patch("OneWire.ds18b20.ds18b20.DS18B20", Sensor):
            with self.assertRaisesRegex(RuntimeError, "CRC invalid"):
                hardware_test.select_sensor(Master([good ^ (1 << 56)]), None)
            with self.assertRaisesRegex(RuntimeError, "not found"):
                hardware_test.select_sensor(Master([good]), rom_for(2))
            with self.assertRaisesRegex(RuntimeError, "No DS18B20"):
                hardware_test.select_sensor(Master([]), None)

    def test_validation_rejects_bad_scratchpad_and_parasite_power(self):
        for scratchpad_ok, power, message in (
            (False, True, "scratchpad"),
            (True, None, "power check"),
            (True, False, "parasite"),
        ):
            sensor = Sensor(None, OneWireDeviceId(rom_for(1)))
            sensor.scratchpad_ok, sensor.power = scratchpad_ok, power
            with self.subTest(message=message):
                with patch("OneWire.ds18b20.ds18b20.DS18B20", return_value=sensor) as cls:
                    cls.FAMILY_CODE = 0x28
                    with self.assertRaisesRegex(RuntimeError, message):
                        hardware_test.select_sensor(Master([rom_for(1)]), None)

    def test_measure_never_returns_stale_value_on_error(self):
        sensor = Sensor(None, OneWireDeviceId(rom_for(1)))
        self.assertEqual(hardware_test.measure(sensor), (23.5, "OK"))
        sensor.conversion_ok = False
        self.assertEqual(hardware_test.measure(sensor), (None, "CONV ERROR"))
        self.assertEqual(sensor.reads, 1)
        sensor.conversion_ok = True
        for value in (None, float("nan"), 126):
            sensor.temperature = value
            self.assertEqual(hardware_test.measure(sensor), (None, "READ ERROR"))

    def test_real_sensor_driver_reuses_rom_and_checks_scratchpad_crc(self):
        rom = rom_for(3)

        class WireMaster(Master):
            presence_detected = True
            single_bit_result = True
            i2cError = None

            def __init__(self):
                super().__init__([rom])
                self.commands = []
                data = [0x78, 0x01, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10]
                self.data = data + [OneWireDeviceId.crc8_bytes(data)]
                self.index = 0

            def onewire_reset(self):
                self.index = 0
                return True

            def onewire_write_byte(self, value):
                self.commands.append(value)
                return True

            def one_wire_read_byte(self):
                self.read_byte_result = self.data[self.index]
                self.index += 1
                return True

            def single_bit(self, value):
                return True

        master = WireMaster()
        sensor = hardware_test.select_sensor(master, None)
        self.assertEqual(hardware_test.measure(sensor), (23.5, "OK"))
        self.assertEqual(hardware_test.measure(sensor), (23.5, "OK"))
        master.data[-1] ^= 1
        self.assertEqual(hardware_test.measure(sensor), (None, "READ ERROR"))
        self.assertEqual(master.searches, 1)
        self.assertGreaterEqual(master.commands.count(0x55), 5)

    def test_render_regions_and_clear_previous_temperature(self):
        backend = RecordingBackend()
        display, font_8, font_36 = hardware_test.make_display(backend)
        self.assertEqual([(r.name, r.height) for r in display.display_regions],
                         [("header", 8), ("main", 48), ("footer", 8)])
        self.assertIn(ord("°"), font_36.glyphs)
        self.assertLessEqual(max(font_36.text_width(text) for text in
                                 ("-55°", "+125°", "+0°")), 125)
        for status in ("START", "MEASURING", "OK", "CONV ERROR", "READ ERROR"):
            with self.subTest(status=status):
                self.assertTrue(all(ord(character) in font_8.glyphs
                                    for character in "DS:" + status))
                left_end = 1 + font_8.text_width("DS:")
                right_start = 128 - font_8.text_width(status)
                self.assertLessEqual(left_end, right_start)
        date = datetime(2026, 11, 8, 17, 5)
        hardware_test.render(display, font_8, font_36, date, None, "READ ERROR")
        error_frame = backend.buffer
        hardware_test.render(display, font_8, font_36, date, 23.5, "OK")
        self.assertNotEqual(backend.buffer, error_frame)
        hardware_test.render(display, font_8, font_36, date, None, "READ ERROR")
        self.assertEqual(backend.buffer, error_frame)

    def test_loop_uses_monotonic_schedule_and_clears_during_measurement(self):
        clock = [0.0]
        conversions = []
        frames = []
        sensor = Sensor(None, OneWireDeviceId(rom_for(1)))

        def measure(_sensor):
            conversions.append(clock[0])
            clock[0] += 0.75
            return (20.0, "OK") if len(conversions) == 1 else (None, "READ ERROR")

        def sleep(delay):
            clock[0] += delay
            if clock[0] >= 11:
                raise KeyboardInterrupt

        def render(_display, _f8, _f36, _now, value, status):
            frames.append((clock[0], value, status))

        with patch.object(hardware_test.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(hardware_test.time, "sleep", side_effect=sleep), \
             patch.object(hardware_test, "measure", side_effect=measure), \
             patch.object(hardware_test, "render", side_effect=render):
            with self.assertRaises(KeyboardInterrupt):
                hardware_test.run_loop(None, None, None, sensor)
        self.assertEqual(conversions, [0.0, 5.0, 10.0])
        self.assertIn((5.0, None, "MEASURING"), frames)
        self.assertIn((5.75, None, "READ ERROR"), frames)

    def test_parse_rom(self):
        self.assertEqual(hardware_test.parse_rom("0x0123456789abcdef"),
                         0x0123456789abcdef)
        for value in ("xyz", "-1", "10000000000000000"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                hardware_test.parse_rom(value)

    def test_cleanup_after_interrupt_and_setup_failure(self):
        events = []

        class FakeI2C:
            def __init__(self, bus):
                events.append("open display bus")

            def close(self):
                events.append("close display bus")

        class Backend:
            def __init__(self, bus):
                pass

            def display_off(self):
                events.append("display off")

        class FakeMaster:
            i2cError = "reset error"

            def __init__(self, device):
                events.append("open master")

            def reset(self):
                return reset_ok

            def set_configuration(self, active_pullup):
                return True

            def close(self):
                events.append("close master")
                return True

        modules = {
            "periphery": types.SimpleNamespace(I2C=FakeI2C),
            "DisplayLibrary.MDOB128064V2V.ssd1306_backend": types.SimpleNamespace(SSD1306Backend=Backend),
            "OneWire.ds2482_100.ds2482": types.SimpleNamespace(DS2482=FakeMaster),
        }
        for reset_ok in (True, False):
            events.clear()
            with self.subTest(reset_ok=reset_ok), patch.dict(sys.modules, modules), \
                 patch("Tools.check_platform.check_platform.is_raspberry_pi", return_value=True), \
                 patch.object(hardware_test, "make_display", return_value=(None, None, None)), \
                 patch.object(hardware_test, "render"), \
                 patch.object(hardware_test, "select_sensor"), \
                 patch.object(hardware_test, "run_loop", side_effect=KeyboardInterrupt), \
                 self.assertLogs(hardware_test.logger, level=logging.INFO):
                self.assertEqual(hardware_test.main([]), 0 if reset_ok else 1)
            self.assertEqual(events, ["open display bus", "open master", "close master",
                                      "display off", "close display bus"])

    def test_non_pi_exits_before_hardware_or_simulator_imports(self):
        with patch("Tools.check_platform.check_platform.is_raspberry_pi", return_value=False), \
             patch.dict(sys.modules, {"OneWire.ds2482_100.ds2482": None,
                                      "periphery": None}), \
             self.assertLogs(hardware_test.logger, level=logging.ERROR) as logs:
            self.assertEqual(hardware_test.main([]), 1)
        self.assertIn("simulation is disabled", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
