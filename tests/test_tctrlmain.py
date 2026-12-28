"""Tests for TempCtrl startup FSM and default-screen behavior."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from queue import Queue
from threading import Event
import tempfile
import time
import unittest
from unittest import mock

from DisplayLibrary.graphicsLib import Display, Font, RegionSpec

from tempctrl.tctrlmain import (
    AppSettingsStore,
    DeviceSettingsStore,
    device_settings_path,
    AppConfig,
    AppEvent,
    BUTTON_DOUBLE_CLICK,
    BUTTON_EXTRA_LONG_CLICK,
    BUTTON_LONG_CLICK,
    COOLING,
    DialogAction,
    FooterTextEditor,
    HEATING,
    HardwareConfig,
    OutputAssignmentRules,
    ModalMessageDialog,
    NO_OUTPUT_AVAILABLE_LABEL,
    PROTECTION_PUBLIC,
    PROTECTION_PROTECTED,
    QueueInputAdapter,
    SCREEN_BASIC_SETTINGS,
    SCREEN_DEFAULT,
    SCREEN_DISPLAY_ERROR,
    SCREEN_SETUP_ACCESS,
    SCREEN_SETPOINT,
    SCREEN_SETUP_SENSORS,
    SQUARE_SIZE,
    SQUARE_X,
    SensorConfig,
    SimulatedOutputWriter,
    TempCtrlApp,
    _build_setup_sensor_entries,
    _merge_simulated_sensor_overrides,
    _setup_actions_for_status,
    _visible_setup_actions_for_status,
    _editor_precision,
    _format_edit_value,
    _initial_setpoint_proposal,
    _layout_dialog_action_slots,
    _layout_footer_editor_field,
    _layout_main_editor_field,
    _normalize_setpoint_candidate,
    _setpoint_selectable_bounds,
    _step_setpoint_with_bounds,
    _startup_warning_message,
    FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED,
    default_hardware_config_path,
    load_hardware_config_from_file,
    wrap_text_lines_with_breaks,
    wrap_text_lines,
)


FONT_DIR = Path(__file__).resolve().parents[2] / "DisplayLibrary" / "fonts"


class RecordingBackend:
    width = 128
    height = 64

    def __init__(self) -> None:
        self.buffer = bytes(self.width * (self.height // 8))
        self.closed = False
        self.is_closed = False

    def initialize(self) -> None:
        pass

    def update(self, buffer: bytes | bytearray, pages: set[int]) -> None:
        self.buffer = bytes(buffer)

    def display_on(self) -> None:
        pass

    def display_off(self) -> None:
        pass

    def set_contrast(self, value: int) -> None:
        pass

    def close(self) -> None:
        self.closed = True
        self.is_closed = True


class FakeProducer:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.stop_calls = 0

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True
        self.stop_calls += 1


class FailingProducer(FakeProducer):
    def __init__(self, *, fail_start: bool = False, fail_stop: bool = False) -> None:
        super().__init__()
        self.fail_start = fail_start
        self.fail_stop = fail_stop

    def start(self) -> None:
        super().start()
        if self.fail_start:
            raise RuntimeError("producer start failed")

    def stop(self) -> None:
        super().stop()
        if self.fail_stop:
            raise RuntimeError("producer stop failed")


class ActiveBeforeRaiseProducer(FakeProducer):
    def __init__(self) -> None:
        super().__init__()
        self.active = False

    def start(self) -> None:
        self.started = True
        self.active = True
        raise RuntimeError("producer start failed after partial allocation")

    def stop(self) -> None:
        self.active = False
        super().stop()


def build_display(backend: RecordingBackend) -> Display:
    font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
    font24 = Font.from_file(FONT_DIR / "arial_24.json")
    return Display(
        backend=backend,
        regions=[
            RegionSpec("header", 8, font8),
            RegionSpec("main", 48, font24),
            RegionSpec("footer", 8, font8),
        ],
    )


def default_config() -> AppConfig:
    return AppConfig(
        room_name="Wohnzimmer",
        sensors={
            "s1": SensorConfig(
                sensor_id="s1",
                name="Sensor 1",
                output_id="OUT1",
                mode=HEATING,
                threshold=21.0,
                hysteresis=1.0,
                protection=PROTECTION_PUBLIC,
                setpoint_min=20.0,
                setpoint_max=22.0,
                hysteresis_min=0.5,
                hysteresis_max=2.0,
            ),
            "s2": SensorConfig(
                sensor_id="s2",
                name="Sensor 2",
                output_id="OUT2",
                mode=COOLING,
                threshold=24.0,
                hysteresis=1.0,
                protection=PROTECTION_PUBLIC,
                setpoint_min=10.0,
                setpoint_max=30.0,
                hysteresis_min=0.5,
                hysteresis_max=5.0,
            ),
        },
    )


def pixel_is_on(frame: bytes, x: int, y: int, width: int = 128) -> bool:
    page = y // 8
    bit = y % 8
    return bool(frame[page * width + x] & (1 << bit))


def diff_pixels(frame_a: bytes, frame_b: bytes, width: int = 128, height: int = 64) -> list[tuple[int, int]]:
    changed: list[tuple[int, int]] = []
    for y in range(height):
        for x in range(width):
            if pixel_is_on(frame_a, x, y, width) != pixel_is_on(frame_b, x, y, width):
                changed.append((x, y))
    return changed


def extract_main_row_bits(frame: bytes, row_index: int) -> tuple[bool, ...]:
    y_start = 8 + (row_index * 8)
    bits: list[bool] = []
    for y in range(y_start, y_start + 8):
        for x in range(128):
            bits.append(pixel_is_on(frame, x, y))
    return tuple(bits)


def expected_main_row_bits(text: str, row_index: int) -> tuple[bool, ...]:
    backend = RecordingBackend()
    display = build_display(backend)
    header = display.region("header")
    main = display.region("main")
    main.clear()
    main.draw_text(1, row_index * 8, text, font=header.default_font, align="left")
    display.update()
    return extract_main_row_bits(backend.buffer, row_index)


def extract_footer_bits(frame: bytes) -> tuple[bool, ...]:
    bits: list[bool] = []
    for y in range(56, 64):
        for x in range(128):
            bits.append(pixel_is_on(frame, x, y))
    return tuple(bits)


def expected_footer_editor_bits(initial_text: str, allowed_characters: str) -> tuple[bool, ...]:
    backend = RecordingBackend()
    display = build_display(backend)
    editor = FooterTextEditor(
        initial_text=initial_text,
        allowed_characters=allowed_characters,
        max_characters=15,
    )
    editor.render(display.region("footer"))
    display.update()
    return extract_footer_bits(backend.buffer)


class TempCtrlMainTests(unittest.TestCase):
    def make_app(
        self,
        *,
        discovered: list[str] | None = None,
        config: AppConfig | None = None,
        readings: dict[str, float | None] | None = None,
        discover_error: Exception | None = None,
        read_error: Exception | None = None,
        apply_error: Exception | None = None,
        with_producers: bool = False,
        save_behavior: Callable[[str, str, float], None] | None = None,
        save_room_name_behavior: Callable[[str], None] | None = None,
        hardware_loader: Callable[[], HardwareConfig] | None = None,
        setup_measure: Callable[[str], float | None] | None = None,
    ) -> tuple[TempCtrlApp, RecordingBackend, SimulatedOutputWriter, QueueInputAdapter, FakeProducer | None, FakeProducer | None]:
        discovered = discovered if discovered is not None else ["s1", "s2"]
        config = config if config is not None else default_config()
        readings = readings if readings is not None else {"s1": 21.5, "s2": 26.0}
        backend = RecordingBackend()
        display = build_display(backend)
        rotary_queue: Queue = Queue()
        button_queue: Queue = Queue()
        rotary = FakeProducer() if with_producers else None
        button = FakeProducer() if with_producers else None
        adapter = QueueInputAdapter(
            rotary_queue=rotary_queue,
            button_queue=button_queue,
            rotary_factory=(lambda _queue: rotary) if rotary is not None else None,
            button_factory=(lambda _queue: button) if button is not None else None,
        )
        output = SimulatedOutputWriter()

        def discover() -> list[str]:
            if discover_error is not None:
                raise discover_error
            return list(discovered)

        def read_initial(sensor_ids: list[str]) -> dict[str, float | None]:
            if read_error is not None:
                raise read_error
            return {sensor_id: readings.get(sensor_id) for sensor_id in sensor_ids}

        def apply_outputs(levels: dict[str, int]) -> None:
            if apply_error is not None:
                raise apply_error
            output(levels)

        app = TempCtrlApp(
            display=display,
            input_adapter=adapter,
            discover_sensor_ids=discover,
            load_config=lambda: config,
            read_initial_values=read_initial,
            apply_output_levels=apply_outputs,
            load_hardware_config=hardware_loader,
            read_setup_sensor_value=setup_measure,
            save_sensor_config_value=save_behavior,
            save_room_name=save_room_name_behavior,
            editor_small_font=Font.from_file(FONT_DIR / "arial_12.json"),
            clock=lambda: datetime(2026, 12, 13, 18, 30),
        )
        return app, backend, output, adapter, rotary, button

    @staticmethod
    def _write_hardware_file(path: Path, *, out3_gpio: int = 12) -> None:
        path.write_text(
            "\n".join(
                [
                    "outputs:",
                    "  OUT1: {type: relay, relay_number: 1, gpio: 17}",
                    "  OUT2: {type: relay, relay_number: 2, gpio: 4}",
                    f"  OUT3: {{type: gpio, gpio: {out3_gpio}}}",
                    "  OUT4: {type: gpio, gpio: 16}",
                    "  OUT5: {type: gpio, gpio: 20}",
                    "  OUT6: {type: gpio, gpio: 21}",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    def _enter_setup_sensor_browser(
        self,
        *,
        config: AppConfig,
        discovered: list[str],
        readings: dict[str, float | None] | None = None,
        setup_measure: Callable[[str], float | None] | None = None,
    ) -> tuple[TempCtrlApp, RecordingBackend, SimulatedOutputWriter]:
        app, backend, output, _, _, _ = self.make_app(
            discovered=discovered,
            config=config,
            readings=readings,
            setup_measure=setup_measure,
        )
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        return app, backend, output

    def _submit_footer_text(self, app: TempCtrlApp, text: str) -> None:
        for character in text:
            while True:
                editor = app._active_footer_editor  # noqa: SLF001
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == character:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))

    def _navigate_setup_to_sensor(self, app: TempCtrlApp, sensor_id: str) -> None:
        for _ in range(len(app._setup_sensor_entries) + 2):  # noqa: SLF001
            selected = app._selected_setup_sensor_entry()  # noqa: SLF001
            if selected is not None and selected.sensor_id == sensor_id:
                return
            app.handle_event(AppEvent("rotate", 1))
        self.fail(f"Sensor {sensor_id!r} not reachable in setup browser")

    def _open_setpoint_action(self, app: TempCtrlApp) -> None:
        app.handle_event(AppEvent("click"))
        entry = app._selected_setup_sensor_entry()  # noqa: SLF001
        actions = _visible_setup_actions_for_status(entry.status)
        target_index = next(index for index, (action_id, _label) in enumerate(actions) if action_id == "edit")
        for _ in range(target_index):
            app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))

    def _open_limits_action(self, app: TempCtrlApp) -> None:
        app.handle_event(AppEvent("click"))
        entry = app._selected_setup_sensor_entry()  # noqa: SLF001
        actions = _visible_setup_actions_for_status(entry.status)
        target_index = next(index for index, (action_id, _label) in enumerate(actions) if action_id == "limits")
        for _ in range(target_index):
            app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))

    def _complete_new_sensor_prerequisites(
        self,
        app: TempCtrlApp,
        *,
        sensor_name: str,
        output_steps: int = 0,
        mode: str = HEATING,
        protection: str = PROTECTION_PROTECTED,
        setpoint_min: float | None = None,
        setpoint_max: float | None = None,
        hysteresis_min: float | None = None,
        hysteresis_max: float | None = None,
    ) -> None:
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self._submit_footer_text(app, sensor_name)
        self.assertEqual(app._setup_phase, "setup_sensor_output_select")  # noqa: SLF001
        for _ in range(output_steps):
            app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "setup_sensor_mode_select")  # noqa: SLF001
        if mode == COOLING:
            app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "setup_sensor_protection_select")  # noqa: SLF001
        if protection == PROTECTION_PUBLIC:
            app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "setup_sensor_limits_edit")  # noqa: SLF001
        limit_targets = (setpoint_min, setpoint_max, hysteresis_min, hysteresis_max)
        for expected_step, target in enumerate(limit_targets):
            self.assertEqual(app._setup_limits_step_index, expected_step)  # noqa: SLF001
            if target is not None:
                self._set_active_limit_value(app, target)
            app.handle_event(AppEvent("click"))

    def _set_active_limit_value(self, app: TempCtrlApp, target: float) -> None:
        target_tenths = int(round(target * 10))
        for _ in range(5000):
            sensor_id = app._setup_limits_sensor_id  # noqa: SLF001
            draft = app._setup_new_sensor_drafts[sensor_id]  # noqa: SLF001
            step = app._setup_limits_step_index  # noqa: SLF001
            if step == 0:
                current = draft.setpoint_min
            elif step == 1:
                current = draft.setpoint_max
            elif step == 2:
                current = draft.hysteresis_min
            else:
                current = draft.hysteresis_max
            current_tenths = int(round(current * 10))
            if current_tenths == target_tenths:
                return
            direction = 1 if target_tenths > current_tenths else -1
            app.handle_event(AppEvent("rotate", direction))
        self.fail(f"Failed to reach limit value {target}")

    def test_startup_success_enters_default_screen_and_applies_outputs(self):
        app, _, output, _, _, _ = self.make_app()
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1})

    def test_startup_ignores_explicitly_ignored_sensor_for_active_runtime(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
                "ign": SensorConfig(
                    sensor_id="ign",
                    name="Ignored",
                    output_id="OUT3",
                    mode=HEATING,
                    threshold=21.0,
                    hysteresis=1.0,
                ),
            },
            ignored_sensor_outputs={"ign": "OUT3"},
            setup_code_enabled=False,
        )
        app, _, output, _, _, _ = self.make_app(
            discovered=["s1", "s2", "ign"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0, "ign": 19.0},
        )
        measured_ids: list[str] = []

        def capture_read(sensor_ids: list[str]) -> dict[str, float | None]:
            measured_ids[:] = list(sensor_ids)
            return {"s1": 21.5, "s2": 26.0}

        app.read_initial_values = capture_read
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(measured_ids, ["s1", "s2"])
        self.assertEqual([sensor.sensor_id for sensor in app.sensors], ["s1", "s2"])
        self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1})
        self.assertEqual(app._startup_discovered_ids, ["s1", "s2", "ign"])  # noqa: SLF001

    def test_startup_active_set_match_works_with_and_without_ignored_on_bus(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
                "ign": SensorConfig(
                    sensor_id="ign",
                    name="Ignored",
                    output_id="OUT3",
                    mode=HEATING,
                    threshold=21.0,
                    hysteresis=1.0,
                ),
            },
            ignored_sensor_outputs={"ign": "OUT3"},
        )
        app_with_ignored, _, output_with_ignored, _, _, _ = self.make_app(
            discovered=["s1", "s2", "ign"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0, "ign": 19.0},
        )
        self.assertEqual(app_with_ignored.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(output_with_ignored.last_written, {"OUT1": 0, "OUT2": 1})

        app_without_ignored, _, output_without_ignored, _, _, _ = self.make_app(
            discovered=["s1", "s2"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0},
        )
        self.assertEqual(app_without_ignored.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(output_without_ignored.last_written, {"OUT1": 0, "OUT2": 1})

    def test_startup_only_ignored_sensors_keep_setup_pending_and_distinguish_from_empty_bus(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
                "ign": SensorConfig(
                    sensor_id="ign",
                    name="Ignored",
                    output_id="OUT3",
                    mode=HEATING,
                    threshold=21.0,
                    hysteresis=1.0,
                ),
            },
            ignored_sensor_outputs={"ign": "OUT3"},
            setup_code_enabled=False,
        )
        app, _, output, _, _, _ = self.make_app(
            discovered=["ign"],
            config=cfg,
            readings={"ign": 19.0},
        )
        measured_ids: list[str] = []

        def capture_read(sensor_ids: list[str]) -> dict[str, float | None]:
            measured_ids[:] = list(sensor_ids)
            return {}

        app.read_initial_values = capture_read
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertIn("Only ignored sensors detected", app._active_dialog.message)  # noqa: SLF001
        self.assertNotIn("No sensors detected", app._active_dialog.message)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        self.assertIn(measured_ids, ([], ["ign"]))
        self.assertEqual(output.last_written, {})

    def test_device_setup_first_run_persists_only_real_sensor_ids_outside_project(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(Path, "home", return_value=Path(home)):
            path = Path(home) / ".config" / "TempCtrl" / "tempctrl_app_setup.yaml"
            self.assertEqual(device_settings_path(), path)
            store = DeviceSettingsStore()
            self.assertEqual(store.load_config().sensors, {})
            self.assertFalse(path.exists())
            writes = []
            sensor = default_config().sensors["s1"]
            app = TempCtrlApp(
                display=build_display(RecordingBackend()),
                input_adapter=QueueInputAdapter(),
                discover_sensor_ids=lambda: [sensor.sensor_id],
                read_initial_values=lambda ids: {sensor_id: 21.5 for sensor_id in ids},
                apply_output_levels=writes.append,
            )
            self.addCleanup(app.shutdown)
            self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
            self.assertEqual(writes, [])
            self.assertFalse(path.exists())
            app.settings.save_room_name("Living Room")
            app.settings.ensure_sensor(sensor, setpoint_confirmed=False)
            pending = DeviceSettingsStore().load_config()
            self.assertEqual(pending.room_name, "Living Room")
            self.assertEqual(pending.sensors, {"s1": sensor})
            self.assertFalse(pending.setpoint_confirmed["s1"])
            self.assertTrue(pending.setup_code_enabled)
            app.settings.save("s1", "setpoint", 21.5)
            app.settings.rename_sensor("s1", "Window")
            saved = DeviceSettingsStore().load_config()
            self.assertEqual(saved.sensors["s1"], replace(sensor, name="Window", threshold=21.5))
            self.assertTrue(saved.setpoint_confirmed["s1"])
            self.assertTrue(store.load()["sensors"]["s1"]["setpoint_confirmed"])
            self.assertNotIn("button", store.load())
            app.shutdown()
            restarted = TempCtrlApp(
                display=build_display(RecordingBackend()),
                input_adapter=QueueInputAdapter(),
                discover_sensor_ids=lambda: [sensor.sensor_id],
                read_initial_values=lambda ids: {sensor_id: 21.5 for sensor_id in ids},
                apply_output_levels=writes.append,
            )
            self.addCleanup(restarted.shutdown)
            self.assertEqual(restarted.run_startup(), SCREEN_DEFAULT)
            self.assertEqual(restarted.selected_sensor.config.name, "Window")
            self.assertEqual(writes, [{"OUT1": 0}])

    def test_device_settings_keep_access_and_ignored_reservations(self):
        with tempfile.TemporaryDirectory() as directory:
            store = DeviceSettingsStore(Path(directory) / "device.yaml")
            store.save({"setup_code": "0042", "ignored_sensor_outputs": {"missing": "OUT4"}})
            store.update_room_name("Hall")
            config = store.load_config()
            self.assertEqual(config.setup_code, "0042")
            self.assertEqual(config.ignored_sensor_outputs, {"missing": "OUT4"})
            self.assertEqual(config.sensors, {})
            store.path.write_text("button: {}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                store.load_config()
            store.path.write_text("sensors: {s1: {threshold: 21.0}}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                store.load_config()

    def test_default_hardware_file_produces_expected_ordered_labels(self):
        hardware = load_hardware_config_from_file(default_hardware_config_path())
        rules = OutputAssignmentRules(hardware)
        self.assertEqual(
            [choice.display_label for choice in rules.ordered_choices()],
            ["Relay 1", "Relay 2", "GPIO 12", "GPIO 16", "GPIO 20", "GPIO 21"],
        )

    def test_startup_reads_injected_hardware_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            hardware_path = Path(temp_dir) / "hardware.yaml"
            self._write_hardware_file(hardware_path, out3_gpio=13)
            app, _, output, _, _, _ = self.make_app(
                hardware_loader=lambda: load_hardware_config_from_file(hardware_path)
            )
            self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
            self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1})
            self.assertEqual(
                [choice.display_label for choice in app.setup_output_choices()],
                ["Relay 1", "Relay 2", "GPIO 13", "GPIO 16", "GPIO 20", "GPIO 21"],
            )

    def test_startup_invalid_hardware_definition_routes_to_display_error_before_output_write(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            hardware_path = Path(temp_dir) / "hardware.yaml"
            hardware_path.write_text(
                "\n".join(
                    [
                        "outputs:",
                        "  OUT1: {type: relay, relay_number: 1, gpio: 17}",
                        "  OUT2: {type: relay, relay_number: 2, gpio: 17}",
                        "  OUT3: {type: gpio, gpio: 12}",
                        "  OUT4: {type: gpio, gpio: 16}",
                        "  OUT5: {type: gpio, gpio: 20}",
                        "  OUT6: {type: gpio, gpio: 21}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            app, _, output, _, _, _ = self.make_app(
                hardware_loader=lambda: load_hardware_config_from_file(hardware_path)
            )
            self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
            self.assertIn("used multiple times", app.failure_reason)
            self.assertEqual(output.last_written, {})

    def test_startup_missing_hardware_file_routes_to_display_error_before_output_write(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing_path = Path(temp_dir) / "missing.yaml"
            app, _, output, _, _, _ = self.make_app(
                hardware_loader=lambda: load_hardware_config_from_file(missing_path)
            )
            self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
            self.assertIn("Hardware configuration missing", app.failure_reason)
            self.assertEqual(output.last_written, {})

    def test_startup_routes_to_setup_sensors_for_empty_discovery(self):
        app, _, output, _, _, _ = self.make_app(discovered=[])
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(output.last_written, {})

    def test_startup_routes_to_setup_sensors_for_id_mismatch(self):
        app, _, output, _, _, _ = self.make_app(discovered=["s1", "s3"])
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(output.last_written, {})

    def test_startup_routes_to_setup_sensors_for_missing_room_name(self):
        cfg = default_config()
        cfg = AppConfig(room_name="   ", sensors=cfg.sensors)
        app, _, output, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(output.last_written, {})

    def test_startup_warning_lists_combined_reasons_and_requires_ok(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors)
        app, _, output, _, _, _ = self.make_app(discovered=[], config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(output.last_written, {})
        self.assertEqual(app._active_dialog.category, "Warning")  # noqa: SLF001
        self.assertIn("No sensors detected", app._active_dialog.message)  # noqa: SLF001
        self.assertIn("Sensor IDs differ", app._active_dialog.message)  # noqa: SLF001
        self.assertIn("Room name missing", app._active_dialog.message)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertIsNone(app._active_dialog)  # noqa: SLF001

    def test_startup_warning_three_reasons_render_without_truncation(self):
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        message = _startup_warning_message(
            no_sensors=True,
            ids_mismatch=True,
            room_name_missing=True,
        )
        lines = wrap_text_lines_with_breaks(font8, message, max_width=104, max_lines=6)
        self.assertEqual(lines, ["No sensors", "detected", "Sensor IDs", "differ", "Room name", "missing"])
        self.assertTrue(all(not line.endswith("...") for line in lines))

    def test_startup_warning_ok_click_is_consumed_once(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_ACCESS)
        self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001

    def test_startup_blocks_when_active_sensor_setpoint_unconfirmed_for_public_and_protected(self):
        for protection in ("Public", "Protected"):
            with self.subTest(protection=protection):
                cfg = default_config()
                s1 = replace(cfg.sensors["s1"], protection=protection)
                cfg = AppConfig(
                    room_name="Wohnzimmer",
                    sensors={"s1": s1, "s2": cfg.sensors["s2"]},
                    setup_code_enabled=False,
                    setpoint_confirmed={"s1": False},
                )
                app, _, output, _, _, _ = self.make_app(
                    discovered=["s1", "s2"],
                    config=cfg,
                    readings={"s1": 21.5, "s2": 26.0},
                )
                self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
                self.assertIn("Setpoint confirmation required", app._active_dialog.message)  # noqa: SLF001
                self.assertEqual(output.last_written, {})
                app.handle_event(AppEvent("click"))
                self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
                self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
                self._open_setpoint_action(app)
                self.assertEqual(app.screen, SCREEN_SETPOINT)

    def test_ignored_sensor_unconfirmed_does_not_block_startup(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
                "ign": SensorConfig(
                    sensor_id="ign",
                    name="Ignored",
                    output_id="OUT3",
                    mode=HEATING,
                    threshold=20.0,
                    hysteresis=1.0,
                ),
            },
            ignored_sensor_outputs={"ign": "OUT3"},
            setpoint_confirmed={"ign": False},
        )
        app, _, output, _, _, _ = self.make_app(
            discovered=["s1", "s2", "ign"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0, "ign": 19.0},
        )
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1})
        labels = app.setup_visible_output_labels_for_sensor("new")
        self.assertNotIn("GPIO 12", labels)

    def test_confirmation_backward_compatibility_and_stale_true_off_grid(self):
        cfg_valid = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig(
                    sensor_id="s1",
                    name="Sensor 1",
                    output_id="OUT1",
                    mode=HEATING,
                    threshold=21.0,
                    hysteresis=1.0,
                    protection=PROTECTION_PUBLIC,
                    setpoint_min=20.2,
                    setpoint_max=21.3,
                    hysteresis_min=0.5,
                    hysteresis_max=2.0,
                ),
            },
            setup_code_enabled=False,
        )
        ok_app, _, _, _, _, _ = self.make_app(discovered=["s1"], config=cfg_valid, readings={"s1": 21.0})
        self.assertEqual(ok_app.run_startup(), SCREEN_DEFAULT)

        cfg_stale = replace(
            cfg_valid,
            sensors={
                "s1": replace(cfg_valid.sensors["s1"], threshold=20.8),
            },
            setpoint_confirmed={"s1": True},
        )
        stale_app, _, output, _, _, _ = self.make_app(discovered=["s1"], config=cfg_stale, readings={"s1": 21.0})
        self.assertEqual(stale_app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertIn("Setpoint confirmation required", stale_app._active_dialog.message)  # noqa: SLF001
        self.assertEqual(output.last_written, {})

    def test_startup_invalid_enabled_setup_code_routes_to_display_error(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors=cfg.sensors,
            setup_code_enabled=True,
            setup_code="12A4",
        )
        app, _, _, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
        self.assertIn("setup access", app.failure_reason.lower())

    def test_startup_invalid_protection_routes_to_display_error(self):
        cfg = default_config()
        bad = SensorConfig(
            sensor_id="s1",
            name="Sensor 1",
            output_id="OUT1",
            mode=HEATING,
            threshold=21.0,
            hysteresis=1.0,
            protection="Invalid",
            setpoint_min=20.0,
            setpoint_max=22.0,
            hysteresis_min=0.5,
            hysteresis_max=2.0,
        )
        cfg = AppConfig(room_name=cfg.room_name, sensors={"s1": bad})
        app, _, _, _, _, _ = self.make_app(discovered=["s1"], config=cfg, readings={"s1": 21.0})
        self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
        self.assertIn("Invalid protection value", app.failure_reason)

    def test_startup_invalid_room_name_type_routes_to_display_error_and_no_output_write(self):
        cfg = default_config()
        cfg = AppConfig(room_name=123, sensors=cfg.sensors)  # type: ignore[arg-type]
        app, _, output, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
        self.assertIn("room_name type", app.failure_reason)
        self.assertEqual(output.last_written, {})

    def test_startup_quoted_numeric_room_name_is_valid(self):
        cfg = default_config()
        cfg = AppConfig(room_name="123", sensors=cfg.sensors)
        app, _, output, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1})

    def test_startup_unknown_output_reference_routes_to_display_error(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": SensorConfig(
                    sensor_id="s2",
                    name="Sensor 2",
                    output_id="OUT9",
                    mode=COOLING,
                    threshold=24.0,
                    hysteresis=1.0,
                    setpoint_min=10.0,
                    setpoint_max=30.0,
                    hysteresis_min=0.5,
                    hysteresis_max=5.0,
                ),
            },
        )
        app, _, output, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
        self.assertIn("Unknown output reference", app.failure_reason)
        self.assertEqual(output.last_written, {})

    def test_startup_conflicting_output_reservations_route_to_display_error(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": SensorConfig(
                    sensor_id="s2",
                    name="Sensor 2",
                    output_id="OUT1",
                    mode=COOLING,
                    threshold=24.0,
                    hysteresis=1.0,
                    setpoint_min=10.0,
                    setpoint_max=30.0,
                    hysteresis_min=0.5,
                    hysteresis_max=5.0,
                ),
            },
        )
        app, _, output, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
        self.assertIn("reserved by both", app.failure_reason)
        self.assertEqual(output.last_written, {})

    def test_startup_defaults_to_enabled_1234_when_keys_absent(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors)
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "code_entry")  # noqa: SLF001

    def test_setup_code_entry_incomplete_and_pending_digit_discard(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code="1234")
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "code_entry")  # noqa: SLF001
        self.assertIn("4 digits", app._setup_prompt)  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "code_entry")  # noqa: SLF001
        self.assertIn("4 digits", app._setup_prompt)  # noqa: SLF001

    def test_setup_code_entry_accepts_custom_code_with_leading_zeros(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code="0042")
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        for value in (0, 0, 4, 2):
            while True:
                editor = app._active_footer_editor  # noqa: SLF001
                if editor is None:
                    self.fail("footer editor missing")
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == str(value):
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001

    def test_setup_code_incorrect_shows_warning_and_restarts_empty_editor(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code="1234")
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        for digit in "0000":
            while True:
                editor = app._active_footer_editor  # noqa: SLF001
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == digit:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "code_error")  # noqa: SLF001
        self.assertEqual(app._active_dialog.category, "Warning")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "code_entry")  # noqa: SLF001
        self.assertEqual(app._active_footer_editor.text, "")  # noqa: SLF001

    def test_setup_code_disabled_bypasses_code_entry(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001

    def test_room_name_prompt_starts_after_access_granted(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code_enabled=True, setup_code="1234")
        app, _, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "code_entry")  # noqa: SLF001
        for digit in "1234":
            while True:
                editor = app._active_footer_editor  # noqa: SLF001
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == digit:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001
        self.assertIn("room name", app._setup_prompt.lower())  # noqa: SLF001

    def test_existing_room_name_skips_room_editor_after_access(self):
        cfg = default_config()
        cfg = AppConfig(room_name="Wohnzimmer", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _, _, _, _ = self.make_app(config=cfg, discovered=["s1"])
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001

    def test_startup_writes_no_outputs_while_setup_pending(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, output, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        self.assertEqual(output.last_written, {})

    def test_setup_sensors_empty_branch_retries_until_success(self):
        cfg = default_config()
        cfg = AppConfig(room_name="Wohnzimmer", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, output, _, _, _ = self.make_app(config=cfg, discovered=[])
        responses = [[], [], [], ["s1"]]
        calls = {"count": 0}

        def discover_sequence() -> list[str]:
            calls["count"] += 1
            index = min(calls["count"] - 1, len(responses) - 1)
            return list(responses[index])

        app.discover_sensor_ids = discover_sequence
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(calls["count"], 1)
        app.handle_event(AppEvent("click"))  # acknowledge startup warning
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors_empty")  # noqa: SLF001
        self.assertEqual(output.last_written, {})
        app.handle_event(AppEvent("click"))
        self.assertEqual(calls["count"], 2)
        self.assertEqual(app._setup_phase, "setup_sensors_empty")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(calls["count"], 3)
        self.assertEqual(app._setup_phase, "setup_sensors_empty")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(calls["count"], 4)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        self.assertEqual(app._startup_discovered_ids, ["s1"])  # noqa: SLF001
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(output.last_written, {})
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001

    def test_setup_sensors_retry_exception_routes_to_display_error(self):
        cfg = default_config()
        cfg = AppConfig(room_name="Wohnzimmer", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, output, _, _, _ = self.make_app(config=cfg, discovered=[])
        calls = {"count": 0}

        def discover_fail_on_retry() -> list[str]:
            calls["count"] += 1
            if calls["count"] == 1:
                return []
            raise RuntimeError("retry failed")

        app.discover_sensor_ids = discover_fail_on_retry
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "setup_sensors_empty")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_DISPLAY_ERROR)
        self.assertIn("retry failed", app.failure_reason)
        self.assertEqual(calls["count"], 2)
        self.assertEqual(output.last_written, {})

    def test_setup_sensors_nonempty_discovery_skips_empty_retry_screen(self):
        cfg = default_config()
        cfg = AppConfig(room_name="Wohnzimmer", sensors=cfg.sensors, setup_code_enabled=False)
        app, _, output, _, _, _ = self.make_app(config=cfg, discovered=["s1"])
        calls = {"count": 0}

        def discover_nonempty() -> list[str]:
            calls["count"] += 1
            return ["s1"]

        app.discover_sensor_ids = discover_nonempty
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(calls["count"], 1)
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        self.assertEqual(app._startup_discovered_ids, ["s1"])  # noqa: SLF001
        self.assertEqual(output.last_written, {})

    def test_setup_sensors_empty_texts_fit_display_font(self):
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        self.assertLessEqual(font8.text_width("Setup Sensors"), 128)
        self.assertLessEqual(font8.text_width("Keine Sensoren"), 128)
        self.assertLessEqual(font8.text_width("Neu suchen"), 128)

    def test_setup_sensor_list_building_and_status_precedence(self):
        cfg = default_config()
        saved = {
            "s1": cfg.sensors["s1"],
            "s2": cfg.sensors["s2"],
            "na": SensorConfig("na", "Missing", "OUT4", HEATING, 20.0, 1.0),
        }
        entries = _build_setup_sensor_entries(
            discovered_ids=["neu", "s1", "ign"],
            saved_sensors=saved,
            ignored_sensor_outputs={"ign": "OUT3"},
            hardware_config=load_hardware_config_from_file(default_hardware_config_path()),
        )
        self.assertEqual([entry.sensor_id for entry in entries], ["neu", "s1", "ign", "s2", "na"])
        by_id = {entry.sensor_id: entry for entry in entries}
        self.assertEqual(by_id["neu"].status, "NEU")
        self.assertEqual(by_id["s1"].status, "OK")
        self.assertEqual(by_id["s2"].status, "N/A")
        self.assertEqual(by_id["na"].status, "N/A")
        self.assertEqual(by_id["ign"].status, "IGN")
        self.assertEqual(by_id["ign"].output_label, "GPIO 12")

    def test_setup_sensor_browser_rotation_selection_and_footer_actions(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors=cfg.sensors,
            ignored_sensor_outputs={"ign": "OUT3"},
            setup_code_enabled=False,
        )
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "ign", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "ign": 19.0, "neu": 18.0},
            setup_measure=lambda sensor_id: {"s1": 21.5, "s2": 26.0, "ign": 19.0, "neu": 18.0}.get(sensor_id),
        )
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "neu")  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        self.assertIsNone(app._setup_sensor_action_index)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_sensor_action_index, 0)  # noqa: SLF001
        self.assertEqual(_setup_actions_for_status(app._selected_setup_sensor_entry().status)[0], "Keep")  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app._setup_sensor_action_index, 1)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self.assertIsNotNone(app._active_footer_editor)  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        self.assertIsNone(app._setup_sensor_action_index)  # noqa: SLF001

    def test_new_sensor_setpoint_action_opens_editor_with_midpoint_and_limits(self):
        cfg = replace(default_config(), setup_code_enabled=False)
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "s3"],
            readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
            setup_measure=lambda sensor_id: {"s1": 21.5, "s2": 26.0, "s3": 18.0}.get(sensor_id),
        )
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self._complete_new_sensor_prerequisites(
            app,
            sensor_name="S3",
            output_steps=0,
            mode=HEATING,
            protection=PROTECTION_PROTECTED,
            setpoint_min=20.2,
            setpoint_max=21.3,
            hysteresis_min=0.5,
            hysteresis_max=2.0,
        )
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        self.assertEqual(app._setpoint_draft, 21.0)  # noqa: SLF001
        self.assertTrue(app._setpoint_confirmation_pending)  # noqa: SLF001
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app._setpoint_draft, 20.5)  # noqa: SLF001
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app._setpoint_draft, 20.5)  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app._setpoint_draft, 21.0)  # noqa: SLF001
        self.assertEqual(app.failure_reason, None)

    def test_setpoint_action_label_is_visible_for_new_and_ok(self):
        self.assertIn(("edit", "Setpoint"), _visible_setup_actions_for_status("NEU"))
        self.assertIn(("edit", "Setpoint"), _visible_setup_actions_for_status("OK"))
        self.assertIn(("limits", "Limits"), _visible_setup_actions_for_status("OK"))
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        self.assertLessEqual(font8.text_width("Setpoint"), 128)
        self.assertLessEqual(font8.text_width("Limits"), 128)

    def test_new_sensor_setpoint_action_rejects_range_without_grid_point(self):
        cfg = replace(default_config(), setup_code_enabled=False)
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "s3"],
            readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
            setup_measure=lambda sensor_id: {"s1": 21.5, "s2": 26.0, "s3": 18.0}.get(sensor_id),
        )
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self._submit_footer_text(app, "S3")
        app.handle_event(AppEvent("click"))  # output
        app.handle_event(AppEvent("click"))  # mode
        app.handle_event(AppEvent("click"))  # protection
        self.assertEqual(app._setup_phase, "setup_sensor_limits_edit")  # noqa: SLF001
        self._set_active_limit_value(app, 20.2)
        app.handle_event(AppEvent("click"))
        self._set_active_limit_value(app, 20.4)
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensor_limits_edit")  # noqa: SLF001
        self.assertIn("valid 0.5 degC grid point", app._active_dialog.message)  # noqa: SLF001
        self.assertNotIn("s3", app.settings.snapshot().sensors)
        app.handle_event(AppEvent("click"))  # close warning
        self.assertEqual(app._setup_limits_step_index, 0)  # noqa: SLF001
        self._set_active_limit_value(app, 20.2)
        app.handle_event(AppEvent("click"))
        self._set_active_limit_value(app, 20.7)
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETPOINT)

    def test_setup_sensor_umbenennen_full_flow_updates_name_and_returns_to_browse(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        app, backend, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=lambda sensor_id: {"s1": 21.5, "s2": 26.0, "neu": 18.0}.get(sensor_id),
        )
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        app.handle_event(AppEvent("click"))  # action mode
        app.handle_event(AppEvent("rotate", 1))  # Umbenennen
        app.handle_event(AppEvent("click"))  # enter rename editor
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self.assertEqual(app._setup_name_edit_sensor_id, "s1")  # noqa: SLF001
        editor = app._active_footer_editor  # noqa: SLF001
        self.assertIsNotNone(editor)
        self.assertEqual(editor.cursor, 0)
        self.assertEqual(
            extract_footer_bits(backend.buffer),
            expected_footer_editor_bits(
                initial_text="Sensor 1",
                allowed_characters=app._room_name_charset,  # noqa: SLF001
            ),
        )
        for char in "Kueche  ":
            while True:
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == char:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        self.assertIsNone(app._active_footer_editor)  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().name, "Kueche")  # noqa: SLF001
        self.assertFalse(any(pixel_is_on(backend.buffer, x, y) for x in range(0, 128) for y in range(56, 64)))

    def test_setup_sensor_name_draft_retained_for_new_sensor_across_navigation(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=lambda sensor_id: {"s1": 21.5, "s2": 26.0, "neu": 18.0}.get(sensor_id),
        )
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "neu")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        editor = app._active_footer_editor  # noqa: SLF001
        self.assertEqual(editor.text, "")
        for char in "NeuName":
            while True:
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == char:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._selected_setup_sensor_entry().name, "NeuName")  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "neu")  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().name, "NeuName")  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        editor = app._active_footer_editor  # noqa: SLF001
        self.assertEqual(editor.text, "NeuName")

    def test_setup_sensor_name_editor_rejects_blank_and_keeps_editor(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=lambda _sensor_id: 20.0,
        )
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self.assertIn("Must not be empty", app._setup_prompt)  # noqa: SLF001
        self.assertIsNotNone(app._active_footer_editor)  # noqa: SLF001

    def test_setup_sensor_measurement_during_name_edit_does_not_close_editor_or_move_selection(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=lambda _sensor_id: 25.5,
        )
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self.assertIsNotNone(app._active_footer_editor)  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s1")  # noqa: SLF001
        self.assertEqual(app._setup_sensor_temps.get("s1"), 25.5)  # noqa: SLF001

    def test_setup_sensor_browser_late_reading_does_not_move_to_other_sensor(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        releases = {"s1": Event(), "s2": Event()}

        def delayed_measure(sensor_id: str) -> float | None:
            releases[sensor_id].wait(timeout=0.5)
            return {"s1": 11.1, "s2": 22.2}[sensor_id]

        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=delayed_measure,
        )
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        releases["s1"].set()
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s2")  # noqa: SLF001
        self.assertIsNone(app._setup_sensor_temps.get("s2"))  # noqa: SLF001
        self.assertEqual(app._setup_sensor_temps.get("s1"), 11.1)  # noqa: SLF001
        releases["s2"].set()
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s2")  # noqa: SLF001
        self.assertEqual(app._setup_sensor_temps.get("s2"), 22.2)  # noqa: SLF001

    def test_setup_sensor_browser_read_failure_then_recovery(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        calls = {"s1": 0}

        def flaky_measure(sensor_id: str) -> float | None:
            if sensor_id != "s1":
                return None
            calls["s1"] += 1
            if calls["s1"] == 1:
                raise RuntimeError("fail")
            return 23.4

        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=flaky_measure,
        )
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        self.assertIn(app._setup_sensor_temps.get("s1"), (None, 23.4))  # noqa: SLF001
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        self.assertEqual(app._setup_sensor_temps.get("s1"), 23.4)  # noqa: SLF001

    def test_setup_sensor_browser_framebuffer_rows_match_expected_text(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "1234567890ABCDEF": SensorConfig(
                    "1234567890ABCDEF", "Wohnzimmer", "OUT1", HEATING, 21.0, 1.0
                ),
                "ABCDEF1234567890": SensorConfig(
                    "ABCDEF1234567890", "Bad", "OUT2", COOLING, 24.0, 1.0
                ),
                "na16": SensorConfig("na16", "Abwesend", "OUT4", HEATING, 20.0, 1.0),
            },
            ignored_sensor_outputs={"ign": "OUT3"},
            setup_code_enabled=False,
        )
        setup_temps = {
            "1234567890ABCDEF": 20.6,
            "ABCDEF1234567890": -5.2,
            "ign": 19.0,
            "neu": None,
        }
        app, backend, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["1234567890ABCDEF", "ABCDEF1234567890", "ign", "neu"],
            readings={
                "1234567890ABCDEF": 20.6,
                "ABCDEF1234567890": -5.2,
                "ign": 19.0,
                "neu": 18.0,
            },
            setup_measure=lambda sensor_id: setup_temps.get(sensor_id),
        )
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        frame = backend.buffer
        self.assertEqual(extract_main_row_bits(frame, 2), expected_main_row_bits("Wohnzimmer", 2))
        self.assertEqual(extract_main_row_bits(frame, 3), expected_main_row_bits("Temp: +20.6", 3))
        self.assertEqual(extract_main_row_bits(frame, 5), expected_main_row_bits("Relay 1", 5))
        self.assertFalse(any(pixel_is_on(frame, x, y) for x in range(0, 128) for y in range(56, 64)))

        app.handle_event(AppEvent("rotate", 1))
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        frame = backend.buffer
        relay2_row = extract_main_row_bits(frame, 5)
        self.assertEqual(relay2_row, expected_main_row_bits("Relay 2", 5))
        self.assertNotEqual(relay2_row, expected_main_row_bits("Relay 1", 5))
        self.assertEqual(extract_main_row_bits(frame, 3), expected_main_row_bits("Temp: -5.2", 3))

        app.handle_event(AppEvent("rotate", 1))
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        frame = backend.buffer
        self.assertEqual(extract_main_row_bits(frame, 2), expected_main_row_bits("-", 2))
        self.assertEqual(extract_main_row_bits(frame, 5), expected_main_row_bits("GPIO 12", 5))

        app.handle_event(AppEvent("rotate", 1))
        app._request_setup_sensor_measurement(force=True)  # noqa: SLF001
        time.sleep(0.05)
        app._service_setup_sensor_measurements()  # noqa: SLF001
        frame = backend.buffer
        self.assertEqual(extract_main_row_bits(frame, 2), expected_main_row_bits("-", 2))
        self.assertEqual(extract_main_row_bits(frame, 3), expected_main_row_bits("Temp: --.-", 3))
        self.assertEqual(extract_main_row_bits(frame, 5), expected_main_row_bits("-", 5))

        app.handle_event(AppEvent("rotate", 1))
        frame = backend.buffer
        self.assertEqual(extract_main_row_bits(frame, 5), expected_main_row_bits("GPIO 16", 5))
        self.assertEqual(extract_main_row_bits(frame, 3), expected_main_row_bits("Temp: --.-", 3))

    def test_setup_sensor_measurement_worker_cleanup_on_shutdown(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False)
        app, _, _ = self._enter_setup_sensor_browser(
            config=cfg,
            discovered=["s1", "s2", "neu"],
            readings={"s1": 21.5, "s2": 26.0, "neu": 18.0},
            setup_measure=lambda _sensor_id: 20.0,
        )
        self.assertIsNotNone(app._setup_measurement_worker)  # noqa: SLF001
        app.shutdown()
        self.assertIsNone(app._setup_measurement_worker)  # noqa: SLF001

    def test_output_rules_include_ignored_and_missing_reservations(self):
        rules = OutputAssignmentRules(load_hardware_config_from_file(default_hardware_config_path()))
        saved = {
            "s1": "OUT1",
            "s2": "OUT2",
            "missing_a": "OUT3",
            "missing_b": "OUT4",
        }
        ignored = {"ignored_new_a": "OUT5", "ignored_new_b": "OUT6"}
        rules.validate_reservations(saved, ignored_assignments=ignored)
        self.assertEqual(
            rules.visible_choices_for_sensor(
                "new_sensor",
                saved_assignments=saved,
                ignored_assignments=ignored,
            ),
            ("No output available",),
        )

    def test_output_rules_allow_selected_sensor_to_keep_current_output(self):
        rules = OutputAssignmentRules(load_hardware_config_from_file(default_hardware_config_path()))
        saved = {"s1": "OUT1", "s2": "OUT2", "missing_a": "OUT3"}
        ignored = {"ignored_new_a": "OUT4", "ignored_new_b": "OUT5"}
        visible = rules.visible_choices_for_sensor(
            "s1",
            saved_assignments=saved,
            ignored_assignments=ignored,
        )
        self.assertEqual(visible, ("Relay 1", "GPIO 21"))

    def test_output_rules_reject_conflict_between_saved_and_ignored_reservations(self):
        rules = OutputAssignmentRules(load_hardware_config_from_file(default_hardware_config_path()))
        saved = {"s1": "OUT1", "missing_a": "OUT3"}
        ignored = {"ignored_new_a": "OUT3"}
        with self.assertRaisesRegex(ValueError, "reserved by both"):
            rules.validate_reservations(saved, ignored_assignments=ignored)

    def test_output_rules_reassign_and_delete_assignment(self):
        rules = OutputAssignmentRules(load_hardware_config_from_file(default_hardware_config_path()))
        saved = {"s1": "OUT1", "s2": "OUT2"}
        reassigned = rules.assign_output(
            "s1",
            "OUT3",
            saved_assignments=saved,
        )
        self.assertEqual(reassigned["s1"], "OUT3")
        self.assertEqual(reassigned["s2"], "OUT2")
        deleted = rules.delete_assignment("s2", saved_assignments=reassigned)
        self.assertNotIn("s2", deleted)
        available = rules.available_choices_for_sensor(
            "new_sensor",
            saved_assignments=deleted,
        )
        self.assertEqual(available[0].output_id, "OUT1")

    def test_setup_available_outputs_for_sensor_uses_loaded_rules(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
                "missing_a": SensorConfig(
                    sensor_id="missing_a",
                    name="Missing A",
                    output_id="OUT3",
                    mode=HEATING,
                    threshold=20.0,
                    hysteresis=1.0,
                ),
            },
            ignored_sensor_outputs={"ignored_new": "OUT4"},
        )
        app, _, _, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        choices = app.setup_available_outputs_for_sensor(
            "s1",
            ignored_assignments=cfg.ignored_sensor_outputs,
        )
        self.assertEqual(
            [choice.display_label for choice in choices],
            ["Relay 1", "GPIO 20", "GPIO 21"],
        )

    def test_setup_output_methods_default_to_saved_ignored_reservations(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
            },
            ignored_sensor_outputs={"ign": "OUT3"},
        )
        app, _, _, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        labels = app.setup_visible_output_labels_for_sensor("new")
        self.assertEqual(labels, ("GPIO 16", "GPIO 20", "GPIO 21"))
        with self.assertRaisesRegex(ValueError, "reserved by both"):
            app.setup_assign_output("new", "OUT3")

    def test_setup_assign_output_supports_reassigning_ignored_sensor_reservation(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
            },
            ignored_sensor_outputs={"ign": "OUT3"},
        )
        app, _, _, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        labels_ign_before = app.setup_visible_output_labels_for_sensor("ign")
        self.assertEqual(labels_ign_before, ("GPIO 12", "GPIO 16", "GPIO 20", "GPIO 21"))
        labels_new_before = app.setup_visible_output_labels_for_sensor("new")
        self.assertEqual(labels_new_before, ("GPIO 16", "GPIO 20", "GPIO 21"))

        with self.assertRaisesRegex(ValueError, "reserved by both"):
            app.setup_assign_output_drafts("ign", "OUT1")
        labels_new_after_failed = app.setup_visible_output_labels_for_sensor("new")
        self.assertEqual(labels_new_after_failed, ("GPIO 16", "GPIO 20", "GPIO 21"))

        updated_saved, updated_ignored = app.setup_assign_output_drafts("ign", "OUT4")
        self.assertEqual(updated_saved, {"s1": "OUT1", "s2": "OUT2"})
        self.assertEqual(updated_ignored, {"ign": "OUT4"})
        labels_new_after_success = app.setup_visible_output_labels_for_sensor(
            "new",
            saved_assignments=updated_saved,
            ignored_assignments=updated_ignored,
        )
        self.assertEqual(labels_new_after_success, ("GPIO 12", "GPIO 20", "GPIO 21"))

    def test_no_output_available_status_is_not_a_selectable_output_id(self):
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        self.assertEqual(font8.text_width(NO_OUTPUT_AVAILABLE_LABEL), 170)
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors={
                "s1": cfg.sensors["s1"],
                "s2": cfg.sensors["s2"],
                "m1": SensorConfig("m1", "Missing 1", "OUT4", HEATING, 20.0, 1.0),
                "m2": SensorConfig("m2", "Missing 2", "OUT5", HEATING, 20.0, 1.0),
                "m3": SensorConfig("m3", "Missing 3", "OUT6", HEATING, 20.0, 1.0),
            },
            ignored_sensor_outputs={"ign": "OUT3"},
        )
        app, _, _, _, _, _ = self.make_app(config=cfg)
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        choices = app.setup_available_outputs_for_sensor("new")
        self.assertEqual(choices, ())
        labels = app.setup_visible_output_labels_for_sensor("new")
        self.assertEqual(labels, (NO_OUTPUT_AVAILABLE_LABEL,))

    def test_room_name_editor_persists_and_survives_fresh_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            store.save({"room_name": "", "setup_code_enabled": False})
            sensors = default_config().sensors

            def load_config() -> AppConfig:
                data = store.load()
                return AppConfig(
                    room_name=data.get("room_name"),
                    sensors=sensors,
                    setup_code_enabled=data.get("setup_code_enabled", True),
                    setup_code=data.get("setup_code", "1234"),
                )

            app, _, _, _, _, _ = self.make_app(
                discovered=["s1"],
                config=load_config(),
                save_room_name_behavior=store.update_room_name,
            )
            app.load_config = load_config
            app.run_startup()
            app.handle_event(AppEvent("click"))
            self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001
            for char in "Lab":
                while True:
                    editor = app._active_footer_editor  # noqa: SLF001
                    pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                    if pending == char:
                        break
                    app.handle_event(AppEvent("rotate", 1))
                app.handle_event(AppEvent("click"))
            app.handle_event(AppEvent("long_click"))
            self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
            fresh, _, _, _, _, _ = self.make_app(
                discovered=["s1"],
                config=load_config(),
                save_room_name_behavior=store.update_room_name,
            )
            fresh.load_config = load_config
            self.assertEqual(fresh.run_startup(), SCREEN_SETUP_ACCESS)
            fresh.handle_event(AppEvent("click"))
            self.assertEqual(fresh.screen, SCREEN_SETUP_SENSORS)

    def test_room_name_persistence_failure_retains_draft_and_retry_path(self):
        cfg = default_config()
        cfg = AppConfig(room_name=" ", sensors=cfg.sensors, setup_code_enabled=False)
        calls: list[str] = []

        def fail_save(name: str) -> None:
            calls.append(name)
            raise RuntimeError("store down")

        app, _, _, _, _, _ = self.make_app(config=cfg, save_room_name_behavior=fail_save)
        app.run_startup()
        app.handle_event(AppEvent("click"))
        for char in "Raum":
            while True:
                editor = app._active_footer_editor  # noqa: SLF001
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == char:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "room_save_error")  # noqa: SLF001
        self.assertEqual(app._active_footer_editor.text, "Raum")  # noqa: SLF001
        self.assertIn("try again", app._active_dialog.message.lower())  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "room_name_entry")  # noqa: SLF001
        self.assertEqual(calls, ["Raum"])

    def test_app_settings_store_preserves_unrelated_keys_on_room_name_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            store.save(
                {
                    "room_name": "Alt",
                    "setup_code_enabled": True,
                    "setup_code": "1234",
                    "unchanged": {"flag": 1},
                }
            )
            store.update_room_name("Neu")
            loaded = store.load()
            self.assertEqual(loaded["room_name"], "Neu")
            self.assertEqual(loaded["unchanged"], {"flag": 1})

    def test_app_settings_store_atomic_save_failure_keeps_original_and_retry_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            original = {
                "room_name": "Alt",
                "setup_code_enabled": True,
                "setup_code": "0042",
                "extra": {"k": 1},
            }
            store.save(original)
            attempted = dict(original)
            attempted["room_name"] = "Neu"
            with mock.patch("tempctrl.tctrlmain.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    store.save(attempted)
            self.assertEqual(store.load(), original)
            self.assertFalse(any(path.parent.glob(f"{path.name}.*.tmp")))
            store.save(attempted)
            self.assertEqual(store.load(), attempted)

    def test_new_sensor_publication_is_atomic_and_retryable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            store.save({"room_name": "Wohnzimmer", "setup_code_enabled": False, "preserve": {"x": 1}})
            defaults = default_config().sensors

            def load_config() -> AppConfig:
                data = store.load()
                return AppConfig(
                    room_name=data.get("room_name"),
                    sensors=_merge_simulated_sensor_overrides(defaults, data.get("sensors", {})),
                    setup_code_enabled=data.get("setup_code_enabled", True),
                    setup_code=data.get("setup_code", "1234"),
                    ignored_sensor_outputs=data.get("ignored_sensor_outputs", {}),
                    setpoint_confirmed=data.get("setpoint_confirmed", {}),
                )

            failure_state = {"raised": False}

            def fail_first_publish(sensor_id: str, field: str, value: object) -> None:
                if field == FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED and not failure_state["raised"]:
                    failure_state["raised"] = True
                    raise OSError("injected publish failure")
                store.update_sensor_value(sensor_id, field, value)

            app, _, _, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
                save_behavior=fail_first_publish,
            )
            app.run_startup()
            app.handle_event(AppEvent("click"))
            self._navigate_setup_to_sensor(app, "s3")
            self._open_setpoint_action(app)
            self._complete_new_sensor_prerequisites(app, sensor_name="S3")
            self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
            self.assertEqual(app._active_dialog.category, "Error")  # noqa: SLF001
            persisted_after_failure = store.load()
            self.assertEqual(persisted_after_failure.get("preserve"), {"x": 1})
            self.assertNotIn("s3", persisted_after_failure.get("sensors", {}))
            self.assertNotIn("s3", app.settings.snapshot().sensors)
            app.handle_event(AppEvent("click"))  # Retry
            self.assertEqual(app.screen, SCREEN_SETPOINT)
            persisted_after_success = store.load()
            self.assertIn("s3", persisted_after_success.get("sensors", {}))
            self.assertIs(
                persisted_after_success.get("setpoint_confirmed", {}).get("s3"),
                False,
            )

    def test_restart_after_failed_new_sensor_publish_stays_in_setup_and_writes_no_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            store.save({"room_name": "Wohnzimmer", "setup_code_enabled": False})
            defaults = default_config().sensors

            def load_config() -> AppConfig:
                data = store.load()
                return AppConfig(
                    room_name=data.get("room_name"),
                    sensors=_merge_simulated_sensor_overrides(defaults, data.get("sensors", {})),
                    setup_code_enabled=data.get("setup_code_enabled", True),
                    setup_code=data.get("setup_code", "1234"),
                    ignored_sensor_outputs=data.get("ignored_sensor_outputs", {}),
                    setpoint_confirmed=data.get("setpoint_confirmed", {}),
                )

            def always_fail_publish(sensor_id: str, field: str, value: object) -> None:
                if field == FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED:
                    raise OSError("injected publish failure")
                store.update_sensor_value(sensor_id, field, value)

            app, _, _, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
                save_behavior=always_fail_publish,
            )
            app.run_startup()
            app.handle_event(AppEvent("click"))
            self._navigate_setup_to_sensor(app, "s3")
            self._open_setpoint_action(app)
            self._complete_new_sensor_prerequisites(app, sensor_name="S3")
            self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
            app.handle_event(AppEvent("click"))  # close error dialog

            restarted, _, restarted_output, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
                save_behavior=store.update_sensor_value,
            )
            self.assertEqual(restarted.run_startup(), SCREEN_SETUP_ACCESS)
            self.assertEqual(restarted_output.last_written, {})

    def test_failed_confirmation_save_keeps_pending_and_retry_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            store.save({"room_name": "Wohnzimmer", "setup_code_enabled": False})
            defaults = default_config().sensors

            def load_config() -> AppConfig:
                data = store.load()
                return AppConfig(
                    room_name=data.get("room_name"),
                    sensors=_merge_simulated_sensor_overrides(defaults, data.get("sensors", {})),
                    setup_code_enabled=data.get("setup_code_enabled", True),
                    setup_code=data.get("setup_code", "1234"),
                    ignored_sensor_outputs=data.get("ignored_sensor_outputs", {}),
                    setpoint_confirmed=data.get("setpoint_confirmed", {}),
                )

            app, _, _, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
                save_behavior=store.update_sensor_value,
            )
            app.run_startup()
            app.handle_event(AppEvent("click"))
            self._navigate_setup_to_sensor(app, "s3")
            self._open_setpoint_action(app)
            self._complete_new_sensor_prerequisites(app, sensor_name="S3")
            self.assertEqual(app.screen, SCREEN_SETPOINT)

            fail_once = {"raised": False}

            def fail_setpoint_once(sensor_id: str, field: str, value: object) -> None:
                if field == "setpoint" and not fail_once["raised"]:
                    fail_once["raised"] = True
                    raise OSError("injected setpoint failure")
                store.update_sensor_value(sensor_id, field, value)

            app._persist_sensor_value = fail_setpoint_once  # noqa: SLF001
            app.settings._persist = fail_setpoint_once  # noqa: SLF001
            draft_before = app._setpoint_draft  # noqa: SLF001
            app.handle_event(AppEvent("click"))
            self.assertTrue(app._setpoint_confirmation_pending)  # noqa: SLF001
            self.assertEqual(app.screen, SCREEN_SETPOINT)
            self.assertEqual(app._active_dialog.category, "Error")  # noqa: SLF001
            self.assertEqual(app._active_dialog.message, "Save failed.")  # noqa: SLF001
            app.handle_event(AppEvent("rotate", 1))  # Cancel
            app.handle_event(AppEvent("click"))
            self.assertIsNone(app._active_dialog)  # noqa: SLF001
            self.assertAlmostEqual(app._setpoint_draft, draft_before, places=6)  # noqa: SLF001

            restarted_pending, _, pending_output, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
                save_behavior=store.update_sensor_value,
            )
            self.assertEqual(restarted_pending.run_startup(), SCREEN_SETUP_ACCESS)
            self.assertEqual(pending_output.last_written, {})
            restarted_pending.handle_event(AppEvent("click"))
            self._navigate_setup_to_sensor(restarted_pending, "s3")
            self._open_setpoint_action(restarted_pending)
            self.assertEqual(restarted_pending.screen, SCREEN_SETPOINT)
            restarted_pending.handle_event(AppEvent("click"))
            self.assertFalse(restarted_pending._setpoint_confirmation_pending)  # noqa: SLF001
            self.assertIs(load_config().setpoint_confirmed.get("s3"), True)

    def test_new_sensor_persists_across_restart_before_and_after_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_settings.yaml"
            store = AppSettingsStore(path)
            store.save({"room_name": "Wohnzimmer", "setup_code_enabled": False})
            defaults = default_config().sensors

            def load_config() -> AppConfig:
                data = store.load()
                return AppConfig(
                    room_name=data.get("room_name"),
                    sensors=_merge_simulated_sensor_overrides(defaults, data.get("sensors", {})),
                    setup_code_enabled=data.get("setup_code_enabled", True),
                    setup_code=data.get("setup_code", "1234"),
                    ignored_sensor_outputs=data.get("ignored_sensor_outputs", {}),
                    setpoint_confirmed=data.get("setpoint_confirmed", {}),
                )

            readings = {"s1": 21.5, "s2": 26.0, "s3": 18.0}
            app, _, output, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings=readings,
                save_behavior=store.update_sensor_value,
            )
            app.load_config = load_config
            self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
            self.assertEqual(output.last_written, {})
            app.handle_event(AppEvent("click"))
            self._navigate_setup_to_sensor(app, "s3")
            self._open_setpoint_action(app)
            self._complete_new_sensor_prerequisites(app, sensor_name="S3")
            self.assertEqual(app.screen, SCREEN_SETPOINT)

            before_confirm, _, output_before, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings=readings,
                save_behavior=store.update_sensor_value,
            )
            before_confirm.load_config = load_config
            self.assertEqual(before_confirm.run_startup(), SCREEN_SETUP_ACCESS)
            self.assertEqual(output_before.last_written, {})
            self.assertIn("s3", before_confirm.settings.snapshot().sensors)
            self.assertFalse(before_confirm.settings.is_setpoint_confirmed("s3"))

            app.handle_event(AppEvent("click"))  # confirm unchanged proposal
            self.assertFalse(app._setpoint_confirmation_pending)  # noqa: SLF001

            after_confirm, _, output_after, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=load_config(),
                readings=readings,
                save_behavior=store.update_sensor_value,
            )
            after_confirm.load_config = load_config
            self.assertEqual(after_confirm.run_startup(), SCREEN_DEFAULT)
            self.assertIn("OUT3", output_after.last_written)
            snapshot = after_confirm.settings.snapshot()
            self.assertTrue(snapshot.setpoint_confirmed.get("s3"))
            self.assertEqual(snapshot.sensors["s3"].threshold, 20.0)

    def test_new_sensor_setpoint_flow_uses_explicit_choices_not_first_saved_sensor(self):
        cfg = replace(default_config(), setup_code_enabled=False)
        app, _, _, _, _, _ = self.make_app(
            discovered=["s1", "s2", "s3"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
        )
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self._complete_new_sensor_prerequisites(
            app,
            sensor_name="Bed",
            output_steps=3,  # OUT6 / GPIO 21
            mode=COOLING,
            protection=PROTECTION_PUBLIC,
        )
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        self.assertAlmostEqual(app._setpoint_draft, 20.0)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        saved = app.settings.snapshot().sensors["s3"]
        self.assertEqual(saved.name, "Bed")
        self.assertEqual(saved.output_id, "OUT6")
        self.assertEqual(saved.mode, COOLING)
        self.assertEqual(saved.protection, PROTECTION_PUBLIC)
        self.assertEqual(app.settings.snapshot().sensors["s1"], cfg.sensors["s1"])
        self.assertEqual(app.settings.snapshot().sensors["s2"], cfg.sensors["s2"])

    def test_new_sensor_choices_are_independent_of_existing_sensor_order(self):
        base = default_config()
        reversed_cfg = AppConfig(
            room_name=base.room_name,
            sensors={"s2": base.sensors["s2"], "s1": base.sensors["s1"]},
            setup_code_enabled=False,
        )
        proposals: list[float] = []
        for config in (replace(base, setup_code_enabled=False), reversed_cfg):
            app, _, _, _, _, _ = self.make_app(
                discovered=["s1", "s2", "s3"],
                config=config,
                readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
            )
            app.run_startup()
            app.handle_event(AppEvent("click"))
            self._navigate_setup_to_sensor(app, "s3")
            self._open_setpoint_action(app)
            self._complete_new_sensor_prerequisites(
                app,
                sensor_name="OrderTest",
                output_steps=2,
                mode=COOLING,
                protection=PROTECTION_PROTECTED,
            )
            proposals.append(app._setpoint_draft)  # noqa: SLF001
            app.handle_event(AppEvent("click"))
            saved = app.settings.snapshot().sensors["s3"]
            self.assertEqual(saved.output_id, "OUT5")
            self.assertEqual(saved.mode, COOLING)
            self.assertEqual(saved.protection, PROTECTION_PROTECTED)
        self.assertEqual(proposals, [20.0, 20.0])

    def test_new_sensor_no_output_available_shows_message_and_keeps_draft(self):
        cfg = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig("s1", "S1", "OUT1", HEATING, 21.0, 1.0, PROTECTION_PUBLIC),
                "s2": SensorConfig("s2", "S2", "OUT2", HEATING, 21.0, 1.0, PROTECTION_PUBLIC),
                "s4": SensorConfig("s4", "S4", "OUT4", HEATING, 21.0, 1.0, PROTECTION_PUBLIC),
                "s5": SensorConfig("s5", "S5", "OUT5", HEATING, 21.0, 1.0, PROTECTION_PUBLIC),
                "s6": SensorConfig("s6", "S6", "OUT6", HEATING, 21.0, 1.0, PROTECTION_PUBLIC),
            },
            setup_code_enabled=False,
            ignored_sensor_outputs={"ign": "OUT3"},
        )
        readings = {"s1": 21.0, "s2": 21.0, "s4": 21.0, "s5": 21.0, "s6": 21.0, "s3": 20.0, "ign": 19.0}
        app, _, _, _, _, _ = self.make_app(
            discovered=["s1", "s2", "s3", "s4", "s5", "s6", "ign"],
            config=cfg,
            readings=readings,
        )
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self.assertEqual(app._setup_phase, "setup_sensor_name_edit")  # noqa: SLF001
        self._submit_footer_text(app, "NoOut")
        self.assertEqual(app._setup_phase, "setup_sensor_output_select")  # noqa: SLF001
        self.assertEqual(app._active_dialog.category, "Warning")  # noqa: SLF001
        self.assertIn("No output available", app._active_dialog.message)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_phase, "setup_sensor_output_select")  # noqa: SLF001
        self.assertEqual(app._setup_new_sensor_drafts["s3"].name, "NoOut")  # noqa: SLF001
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001

    def test_new_sensor_limits_sequence_and_resume_by_sensor(self):
        cfg = replace(default_config(), setup_code_enabled=False)
        app, _, _, _, _, _ = self.make_app(
            discovered=["s1", "s2", "s3", "s4"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0, "s3": 18.0, "s4": 17.0},
        )
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self._submit_footer_text(app, "S3")
        app.handle_event(AppEvent("click"))  # output
        app.handle_event(AppEvent("click"))  # mode
        app.handle_event(AppEvent("click"))  # protection
        self.assertEqual(app._setup_phase, "setup_sensor_limits_edit")  # noqa: SLF001
        self._set_active_limit_value(app, 20.2)
        app.handle_event(AppEvent("click"))  # accept setpoint min
        app.handle_event(AppEvent("long_click"))  # back to browser
        self._navigate_setup_to_sensor(app, "s4")
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self.assertEqual(app._setup_phase, "setup_sensor_limits_edit")  # noqa: SLF001
        self.assertEqual(app._setup_limits_step_index, 1)  # noqa: SLF001
        self.assertAlmostEqual(app._setup_new_sensor_drafts["s3"].setpoint_min, 20.2, places=6)  # noqa: SLF001

    def test_existing_sensor_resumes_limits_after_switch_and_resets_after_save(self):
        app, *_ = self.make_app(config=replace(default_config(), setup_code_enabled=False))
        app.run_startup()
        app.handle_event(AppEvent("extra_long_click"))
        app.handle_event(AppEvent("click"))
        self._open_limits_action(app)
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.settings.get("s1").setpoint_min, 20.0)

        self._navigate_setup_to_sensor(app, "s2")
        self._open_limits_action(app)
        self.assertEqual(app._setup_limits_step_index, 0)
        app.handle_event(AppEvent("long_click"))
        self._navigate_setup_to_sensor(app, "s1")
        self._open_limits_action(app)
        self.assertEqual(app._setup_limits_step_index, 1)
        app.handle_event(AppEvent("double_click"))
        self.assertEqual(app._setup_new_sensor_drafts["s1"].setpoint_min, 20.1)
        for _ in range(4):
            app.handle_event(AppEvent("click"))
        self.assertEqual(app.settings.get("s1").setpoint_min, 20.1)
        app.handle_event(AppEvent("long_click"))
        self._open_limits_action(app)
        self.assertEqual(app._setup_limits_step_index, 0)

    def test_cancel_failed_new_sensor_save_returns_to_editable_hysteresis_max(self):
        attempts = []

        def fail_once(sensor_id, field, value):
            attempts.append((sensor_id, field))
            if len(attempts) == 1:
                raise OSError("injected publish failure")

        app, *_ = self.make_app(
            discovered=["s1", "s2", "s3"],
            config=replace(default_config(), setup_code_enabled=False),
            readings={"s1": 21.5, "s2": 26.0, "s3": 18.0},
            save_behavior=fail_once,
        )
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self._navigate_setup_to_sensor(app, "s3")
        self._open_setpoint_action(app)
        self._complete_new_sensor_prerequisites(app, sensor_name="S3", hysteresis_max=2.0)
        self.assertEqual(app._active_dialog.category, "Error")
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertIsNone(app._active_dialog)
        self.assertEqual(app._setup_phase, "setup_sensor_limits_edit")
        self.assertEqual(app._setup_limits_step_index, 3)
        self.assertEqual(app._setup_limits_sensor_id, "s3")
        self.assertNotIn("s3", app.settings.snapshot().sensors)
        self.assertEqual(len(attempts), 1)
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        self.assertEqual(app.settings.get("s3").hysteresis_max, 2.1)
        self.assertFalse(app.settings.is_setpoint_confirmed("s3"))

    def test_hysteresis_floor_in_limits_and_setup_editor(self):
        app, *_ = self.make_app(config=replace(default_config(), setup_code_enabled=False))
        app.run_startup()
        app.handle_event(AppEvent("extra_long_click"))
        app.handle_event(AppEvent("click"))
        self._open_limits_action(app)
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        self._set_active_limit_value(app, 0.5)
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        app.handle_event(AppEvent("double_click"))
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        saved = app.settings.get("s1")
        self.assertEqual((saved.hysteresis_min, saved.hysteresis_max, saved.hysteresis), (0.5, 0.5, 0.5))

    def test_legacy_hysteresis_is_clamped_at_startup(self):
        defaults = default_config()
        for minimum, maximum, expected in [(0.0, 0.4, 0.5), (0.3, 2.0, 0.5), (0.7, 2.0, 0.7)]:
            with self.subTest(minimum=minimum, maximum=maximum):
                sensors = _merge_simulated_sensor_overrides(defaults.sensors, {
                    "s1": {"hysteresis_min": minimum, "hysteresis_max": maximum, "hysteresis": 0.0},
                })
                app, *_ = self.make_app(config=replace(defaults, sensors=sensors))
                self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
                loaded = app.settings.get("s1")
                self.assertEqual(loaded.hysteresis_min, expected)
                self.assertEqual(loaded.hysteresis_max, max(0.5, maximum))
                self.assertEqual(loaded.hysteresis, expected)
                with self.assertRaises(ValueError):
                    app.settings.save_limits(
                        "s1", setpoint_min=20.0, setpoint_max=22.0,
                        hysteresis_min=0.4, hysteresis_max=2.0, require_setpoint_reconfirmation=False,
                    )
                self.assertEqual(app.settings.get("s1"), loaded)

    def test_existing_sensor_limits_action_clamps_values_and_persists(self):
        cfg = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig(
                    sensor_id="s1",
                    name="Sensor 1",
                    output_id="OUT1",
                    mode=HEATING,
                    threshold=21.8,
                    hysteresis=1.4,
                    protection=PROTECTION_PUBLIC,
                    setpoint_min=20.0,
                    setpoint_max=22.0,
                    hysteresis_min=0.5,
                    hysteresis_max=2.0,
                )
            },
            setup_code_enabled=False,
        )
        app, _, _, _, _, _ = self.make_app(
            discovered=["s1"],
            config=cfg,
            readings={"s1": 21.0},
        )
        app.run_startup()
        app.handle_event(AppEvent("extra_long_click"))
        app.handle_event(AppEvent("click"))
        self._open_limits_action(app)
        self._set_active_limit_value(app, 20.2)
        app.handle_event(AppEvent("click"))
        self._set_active_limit_value(app, 21.3)
        app.handle_event(AppEvent("click"))
        self._set_active_limit_value(app, 0.6)
        app.handle_event(AppEvent("click"))
        self._set_active_limit_value(app, 0.8)
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        snapshot = app.settings.snapshot()
        saved = snapshot.sensors["s1"]
        self.assertEqual((saved.setpoint_min, saved.setpoint_max), (20.2, 21.3))
        self.assertEqual((saved.hysteresis_min, saved.hysteresis_max), (0.6, 0.8))
        self.assertEqual(saved.threshold, 21.0)
        self.assertEqual(saved.hysteresis, 0.8)

    def test_save_failure_shows_retry_cancel_and_retry_uses_single_attempt(self):
        attempts: list[tuple[str, str, float]] = []

        def fail_once(sensor_id: str, field: str, value: float) -> None:
            attempts.append((sensor_id, field, value))
            if len(attempts) == 1:
                raise RuntimeError("save failed")

        app, _, _, _, _, _ = self.make_app(save_behavior=fail_once)
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._active_dialog.category, "Error")  # noqa: SLF001
        self.assertEqual(app._active_dialog.message, "Save failed.")  # noqa: SLF001
        self.assertTrue(app._setpoint_confirmation_pending is False)  # noqa: SLF001
        app.handle_event(AppEvent("click"))  # retry
        self.assertIsNone(app._active_dialog)  # noqa: SLF001
        self.assertEqual(len(attempts), 2)
        self.assertAlmostEqual(app.selected_sensor.saved_setpoint, 21.5, places=6)

    def test_save_failure_cancel_keeps_draft_and_no_leak(self):
        calls = {"count": 0}

        def always_fail(sensor_id: str, field: str, value: float) -> None:
            calls["count"] += 1
            raise RuntimeError("save failed")

        app, _, _, _, _, _ = self.make_app(save_behavior=always_fail)
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._active_dialog.category, "Error")  # noqa: SLF001
        app.handle_event(AppEvent("rotate", 1))  # Cancel
        app.handle_event(AppEvent("click"))
        self.assertIsNone(app._active_dialog)  # noqa: SLF001
        self.assertEqual(calls["count"], 1)
        self.assertAlmostEqual(app._setpoint_draft, 21.5, places=6)  # noqa: SLF001
        self.assertAlmostEqual(app.selected_sensor.saved_setpoint, 21.0, places=6)

    def test_public_retry_respects_protection_change_to_protected(self):
        state = {"calls": 0}

        def fail_once(sensor_id: str, field: str, value: float) -> None:
            state["calls"] += 1
            if state["calls"] == 1:
                raise RuntimeError("save failed")

        app, _, _, _, _, _ = self.make_app(save_behavior=fail_once)
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))  # fail first save
        self.assertEqual(app._active_dialog.category, "Error")  # noqa: SLF001
        app.settings.save("s1", "protection", "Protected")
        app.handle_event(AppEvent("click"))  # retry
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        self.assertAlmostEqual(app.selected_sensor.saved_setpoint, 21.0, places=6)

    def test_setup_completion_long_click_returns_to_default_in_same_instance_once(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors=cfg.sensors,
            setup_code_enabled=False,
            setpoint_confirmed={"s1": False},
        )
        app, _, output, _, _, _ = self.make_app(
            discovered=["s1", "s2"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0},
        )
        writes: list[dict[str, int]] = []
        original_apply = app.apply_output_levels

        def capture_apply(levels: dict[str, int]) -> None:
            writes.append(dict(levels))
            original_apply(levels)

        app.apply_output_levels = capture_apply
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertEqual(writes, [])
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self._open_setpoint_action(app)
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        self.assertEqual(len(writes), 1)
        self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1})

    def test_setup_completion_stays_pending_with_remaining_sensor_and_no_outputs(self):
        cfg = default_config()
        cfg = AppConfig(
            room_name=cfg.room_name,
            sensors=cfg.sensors,
            setup_code_enabled=False,
            setpoint_confirmed={"s1": False, "s2": False},
        )
        app, _, output, _, _, _ = self.make_app(
            discovered=["s1", "s2"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0},
        )
        writes: list[dict[str, int]] = []
        app.apply_output_levels = lambda levels: writes.append(dict(levels))
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self._open_setpoint_action(app)
        app.handle_event(AppEvent("click"))  # confirm s1
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("long_click"))  # request completion
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertIn("Setpoint confirmation required", app._active_dialog.message)  # noqa: SLF001
        self.assertFalse(app.settings.is_setpoint_confirmed("s2"))
        self.assertEqual(writes, [])
        self.assertEqual(output.last_written, {})

    def test_setup_long_click_in_action_selector_only_closes_selector(self):
        cfg = default_config()
        cfg = AppConfig(room_name=cfg.room_name, sensors=cfg.sensors, setup_code_enabled=False, setpoint_confirmed={"s1": False})
        app, _, _, _, _, _ = self.make_app(
            discovered=["s1", "s2"],
            config=cfg,
            readings={"s1": 21.5, "s2": 26.0},
        )
        app.run_startup()
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._setup_sensor_action_index, None)  # noqa: SLF001
        app.handle_event(AppEvent("click"))  # open selector
        self.assertEqual(app._setup_sensor_action_index, 0)  # noqa: SLF001
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._setup_phase, "setup_sensors")  # noqa: SLF001
        self.assertEqual(app._setup_sensor_action_index, None)  # noqa: SLF001

    def test_startup_errors_route_to_display_error(self):
        for kwargs, expected_reason in (
            ({"discover_error": RuntimeError("discover failed")}, "discover failed"),
            ({"read_error": RuntimeError("read failed")}, "read failed"),
            ({"apply_error": RuntimeError("write failed")}, "write failed"),
        ):
            with self.subTest(kwargs=kwargs):
                app, _, _, _, _, _ = self.make_app(**kwargs)
                self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
                self.assertEqual(app.screen, SCREEN_DISPLAY_ERROR)
                self.assertIn(expected_reason, app.failure_reason)

    def test_startup_heating_cooling_boundaries(self):
        cfg = AppConfig(
            room_name="R",
            sensors={
                "h_off": SensorConfig("h_off", "H OFF", "OUT1", HEATING, 20.0, 1.0),
                "h_band": SensorConfig("h_band", "H BAND", "OUT2", HEATING, 20.0, 1.0),
                "c_off": SensorConfig("c_off", "C OFF", "OUT3", COOLING, 20.0, 1.0),
                "c_band": SensorConfig("c_band", "C BAND", "OUT4", COOLING, 20.0, 1.0),
            },
        )
        app, _, output, _, _, _ = self.make_app(
            discovered=["h_off", "h_band", "c_off", "c_band"],
            config=cfg,
            readings={
                "h_off": 20.0,
                "h_band": 19.0,
                "c_off": 20.0,
                "c_band": 21.0,
            },
        )
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(output.last_written, {"OUT1": 0, "OUT2": 1, "OUT3": 0, "OUT4": 1})

    def test_startup_rounding_changes_heating_output_decision(self):
        cfg = AppConfig(
            room_name="R",
            sensors={
                "heat": SensorConfig("heat", "Heat", "OUT1", HEATING, 20.0, 1.0),
            },
        )
        raw_reading = 19.96
        app, _, output, _, _, _ = self.make_app(
            discovered=["heat"],
            config=cfg,
            readings={"heat": raw_reading},
        )
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(app.selected_sensor.temperature, 20.0)
        self.assertEqual(output.last_written, {"OUT1": 0})

    def test_startup_rounding_changes_cooling_output_decision(self):
        cfg = AppConfig(
            room_name="R",
            sensors={
                "cool": SensorConfig("cool", "Cool", "OUT1", COOLING, 20.0, 1.0),
            },
        )
        raw_reading = 20.04
        app, _, output, _, _, _ = self.make_app(
            discovered=["cool"],
            config=cfg,
            readings={"cool": raw_reading},
        )
        self.assertEqual(app.run_startup(), SCREEN_DEFAULT)
        self.assertEqual(app.selected_sensor.temperature, 20.0)
        self.assertEqual(output.last_written, {"OUT1": 0})

    def test_default_screen_sensor_cycling_both_directions(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        self.assertEqual(app.selected_sensor.config.sensor_id, "s1")
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app.selected_sensor.config.sensor_id, "s2")
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app.selected_sensor.config.sensor_id, "s1")
        app.handle_event(AppEvent("rotate", -1))
        self.assertEqual(app.selected_sensor.config.sensor_id, "s2")

    def test_footer_square_matches_output_level(self):
        app, backend, _, _, _, _ = self.make_app()
        app.run_startup()
        frame = backend.buffer
        interior_x = SQUARE_X + (SQUARE_SIZE // 2)
        interior_y = 56 + (SQUARE_SIZE // 2)
        self.assertFalse(pixel_is_on(frame, interior_x, interior_y))
        self.assertTrue(pixel_is_on(frame, SQUARE_X, 56))
        self.assertTrue(pixel_is_on(frame, SQUARE_X + SQUARE_SIZE - 1, 56 + SQUARE_SIZE - 1))

        app.handle_event(AppEvent("rotate", 1))
        frame = backend.buffer
        self.assertTrue(pixel_is_on(frame, interior_x, interior_y))

    def test_button_queue_mapping_and_default_dispatch(self):
        app, _, _, adapter, _, _ = self.make_app()
        app.run_startup()
        adapter.button_queue.put(("EncoderButton", BUTTON_DOUBLE_CLICK, 200))
        adapter.button_queue.put(("EncoderButton", BUTTON_LONG_CLICK, 1000))
        events = adapter.poll_events()
        self.assertEqual([event.name for event in events], ["double_click", "long_click"])
        app.handle_event(events[0])
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        app.handle_event(events[1])
        self.assertEqual(app.screen, SCREEN_SETPOINT)

    def test_long_click_enters_editor_and_detents_are_half_degree(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.5)
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)

    def test_protected_sensor_long_click_stays_on_default_screen(self):
        config = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig(
                    sensor_id="s1",
                    name="Sensor 1",
                    output_id="OUT1",
                    mode=HEATING,
                    threshold=21.0,
                    hysteresis=1.0,
                    protection="Protected",
                    setpoint_min=20.0,
                    setpoint_max=22.0,
                    hysteresis_min=0.5,
                    hysteresis_max=2.0,
                )
            },
            setup_code_enabled=False,
        )
        app, _, _, _, _, _ = self.make_app(discovered=["s1"], config=config, readings={"s1": 21.0})
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_DEFAULT)

    def test_public_draft_is_discarded_when_protection_becomes_protected_before_save(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.settings.save("s1", "protection", "Protected")
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)

    def test_setup_editor_reopens_with_latest_public_saved_setpoint(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.5)
        app._enter_setup_editor("s1")  # noqa: SLF001
        self.assertEqual(app._setpoint_draft, 21.5)  # noqa: SLF001

    def test_basic_settings_to_setup_preserves_selected_sensor_and_latest_public_setpoint(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app.selected_sensor.sensor_id, "s2")
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 24.5)
        app.handle_event(AppEvent("extra_long_click"))
        app.handle_event(AppEvent("click"))  # focus footer code
        for digit in "1234":
            while True:
                editor = app._active_footer_editor  # noqa: SLF001
                pending = editor._allowed_characters[editor._pending_index]  # noqa: SLF001
                if pending == digit:
                    break
                app.handle_event(AppEvent("rotate", 1))
            app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertEqual(app._selected_setup_sensor_entry().sensor_id, "s2")  # noqa: SLF001
        self._open_setpoint_action(app)
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        self.assertEqual(app._setpoint_draft, 24.5)  # noqa: SLF001

    def test_editor_bounds_are_independent_per_sensor(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        for _ in range(10):
            app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 22.0)
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app.selected_sensor.config.sensor_id, "s2")
        app.handle_event(AppEvent("long_click"))
        for _ in range(40):
            app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 10.0)

    def test_editor_uses_half_degree_grid_within_selectable_bounds(self):
        config = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig(
                    sensor_id="s1",
                    name="Sensor 1",
                    output_id="OUT1",
                    mode=HEATING,
                    threshold=21.0,
                    hysteresis=1.0,
                    protection=PROTECTION_PUBLIC,
                    setpoint_min=20.2,
                    setpoint_max=21.3,
                    hysteresis_min=0.5,
                    hysteresis_max=2.0,
                )
            },
            setup_code_enabled=False,
        )
        saves: list[tuple[str, str, float]] = []

        def capture_save(sensor_id: str, field: str, value: float) -> None:
            saves.append((sensor_id, field, value))

        app, _, _, _, _, _ = self.make_app(
            discovered=["s1"],
            config=config,
            readings={"s1": 21.0},
            save_behavior=capture_save,
        )
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertAlmostEqual(app.selected_sensor.saved_setpoint, 21.0, places=6)
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("rotate", -1))
        app.handle_event(AppEvent("click"))
        self.assertAlmostEqual(app.selected_sensor.saved_setpoint, 20.5, places=6)
        self.assertIn(("s1", "setpoint", 21.0), saves)
        self.assertIn(("s1", "setpoint", 20.5), saves)
        precision = _editor_precision(app.selected_sensor, "setpoint", 20.2, 21.3)
        self.assertEqual(_format_edit_value(21.0, precision), "+21.0°")
        self.assertEqual(_format_edit_value(20.5, precision), "+20.5°")
        self.assertEqual(_format_edit_value(21.0, 1), "+21.0°")
        self.assertEqual(_format_edit_value(20.5, 1), "+20.5°")

    def test_setpoint_grid_rounding_regressions(self):
        self.assertEqual(_normalize_setpoint_candidate(20.8, -100.0, 100.0), 21.0)
        self.assertEqual(_normalize_setpoint_candidate(20.6, -100.0, 100.0), 20.5)
        self.assertEqual(_normalize_setpoint_candidate(20.75, -100.0, 100.0), 21.0)
        self.assertEqual(_normalize_setpoint_candidate(-10.25, -100.0, 100.0), -10.0)

    def test_setpoint_selectable_bounds_and_initial_proposal_regressions(self):
        self.assertEqual(_setpoint_selectable_bounds(20.2, 21.3), (20.5, 21.0))
        self.assertEqual(_initial_setpoint_proposal(20.2, 21.3), 21.0)
        self.assertEqual(_setpoint_selectable_bounds(20.2, 20.7), (20.5, 20.5))
        self.assertEqual(_initial_setpoint_proposal(20.2, 20.7), 20.5)
        self.assertEqual(_initial_setpoint_proposal(-55.0, 125.0), 35.0)

    def test_setpoint_invalid_range_without_grid_point_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "valid 0.5 degC grid point"):
            _setpoint_selectable_bounds(20.2, 20.4)
        with self.assertRaisesRegex(ValueError, "valid 0.5 degC grid point"):
            _normalize_setpoint_candidate(20.3, 20.2, 20.4)

    def test_setpoint_steps_stay_on_grid_at_limits(self):
        self.assertEqual(_step_setpoint_with_bounds(20.5, -1, 20.2, 21.3), 20.5)
        self.assertEqual(_step_setpoint_with_bounds(21.0, 1, 20.2, 21.3), 21.0)
        self.assertEqual(_step_setpoint_with_bounds(20.8, -1, 20.2, 21.3), 20.5)

    def test_legacy_off_grid_setpoint_requires_click_to_save_normalized_value(self):
        config = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig(
                    sensor_id="s1",
                    name="Sensor 1",
                    output_id="OUT1",
                    mode=HEATING,
                    threshold=20.8,
                    hysteresis=1.0,
                    protection=PROTECTION_PUBLIC,
                    setpoint_min=20.2,
                    setpoint_max=21.3,
                    hysteresis_min=0.5,
                    hysteresis_max=2.0,
                )
            },
            setup_code_enabled=False,
        )
        app, _, _, _, _, _ = self.make_app(
            discovered=["s1"],
            config=config,
            readings={"s1": 21.0},
        )
        self.assertEqual(app.run_startup(), SCREEN_SETUP_ACCESS)
        self.assertIn("Setpoint confirmation required", app._active_dialog.message)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self._open_setpoint_action(app)
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        self.assertEqual(app._setpoint_draft, 21.0)  # noqa: SLF001
        app.handle_event(AppEvent("click"))
        self.assertAlmostEqual(app.settings.get("s1").threshold, 21.0, places=6)

    def test_public_editor_double_click_does_not_switch_to_hysteresis(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("double_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 22.0)
        self.assertEqual(app.selected_sensor.saved_hysteresis, 1.0)

    def test_shared_settings_last_save_wins_per_field(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        settings = app.settings

        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        settings.save("s1", "setpoint", 22.0)
        settings.save("s1", "hysteresis", 1.5)
        app.handle_event(AppEvent("click"))
        self.assertEqual(settings.get("s1").threshold, 21.5)
        self.assertEqual(settings.get("s1").hysteresis, 1.5)

        self.assertEqual(settings.save("s1", "setpoint", 22.5), 22.0)
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app._setpoint_draft, 22.0)
        self.assertEqual(app._hysteresis_draft, 1.5)

    def test_failed_save_keeps_draft_unsaved_indicator(self):
        failures: list[tuple[str, str, float]] = []

        def fail_save(sensor_id: str, field: str, value: float) -> None:
            failures.append((sensor_id, field, value))
            raise RuntimeError("save failed")

        app, backend, _, _, _, _ = self.make_app(save_behavior=fail_save)
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        frame_with_star = bytes(backend.buffer)
        app.handle_event(AppEvent("click"))
        self.assertEqual(app._active_dialog.category, "Error")  # noqa: SLF001
        self.assertGreaterEqual(len(failures), 1)
        app.handle_event(AppEvent("rotate", 1))  # Cancel
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)
        self.assertEqual(frame_with_star, bytes(backend.buffer))

    def test_long_click_discards_unsaved_drafts_from_both_edit_modes(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("double_click"))
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)
        self.assertEqual(app.selected_sensor.saved_hysteresis, 1.0)
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)
        app.handle_event(AppEvent("double_click"))
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.selected_sensor.saved_hysteresis, 1.0)

    def test_public_editor_framebuffer_stars_and_stable_digits(self):
        app, backend, _, _, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        frame_setpoint_active = bytes(backend.buffer)
        self.assertTrue(pixel_is_on(frame_setpoint_active, 110, 10))
        self.assertFalse(pixel_is_on(frame_setpoint_active, 110, 56))
        app.handle_event(AppEvent("rotate", 1))
        frame_star_on = bytes(backend.buffer)
        app.handle_event(AppEvent("click"))
        frame_star_off = bytes(backend.buffer)
        changed = diff_pixels(frame_star_on, frame_star_off)
        self.assertTrue(changed)
        # Setpoint value remains at fixed x; star toggle must not shift digits.
        self.assertTrue(all(x >= 60 for x, _ in changed))

        app.handle_event(AppEvent("double_click"))
        frame_after_double = bytes(backend.buffer)
        self.assertEqual(frame_after_double, frame_star_off)
        app.handle_event(AppEvent("rotate", 1))
        app.handle_event(AppEvent("long_click"))
        frame_default = bytes(backend.buffer)
        self.assertTrue(pixel_is_on(frame_default, 0, 8))
        self.assertTrue(pixel_is_on(frame_default, 0, 55))
        self.assertEqual(app.screen, SCREEN_DEFAULT)

    def test_editor_wide_range_value_and_star_fit_framebuffer(self):
        config = AppConfig(
            room_name="Wohnzimmer",
            sensors={
                "s1": SensorConfig(
                    sensor_id="s1",
                    name="Wide",
                    output_id="OUT1",
                    mode=HEATING,
                    threshold=124.5,
                    hysteresis=1.0,
                    setpoint_min=-55.0,
                    setpoint_max=125.0,
                    hysteresis_min=0.5,
                    hysteresis_max=5.0,
                )
            },
        )
        app, backend, _, _, _, _ = self.make_app(
            discovered=["s1"],
            config=config,
            readings={"s1": 21.0},
        )
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        app.handle_event(AppEvent("rotate", 1))
        frame = bytes(backend.buffer)
        selected = app.selected_sensor
        precision = _editor_precision(selected, "setpoint", 125.0)
        layout = _layout_main_editor_field(
            region_width=128,
            region_height=48,
            preferred_font=app.display.region("main").default_font,
            fallback_font=app._editor_small_font,  # noqa: SLF001
            sensor=selected,
            field="setpoint",
            precision=precision,
        )
        value_text = _format_edit_value(125.0, precision)
        text_width = layout.font.text_width(value_text)
        star_width = layout.font.text_width("*")
        self.assertLessEqual(layout.value_x + text_width - 1, 127)
        self.assertLessEqual(layout.star_x + star_width - 1, 127)
        star_visible = any(
            pixel_is_on(frame, x, y)
            for x in range(layout.star_x, min(128, layout.star_x + star_width))
            for y in range(8 + layout.value_y, min(56, 8 + layout.value_y + layout.font.height))
        )
        self.assertTrue(star_visible)

    def test_setup_editor_footer_renders_degree_glyph_not_question_mark(self):
        cfg = replace(default_config(), setup_code_enabled=False)
        app, backend, _, _, _, _ = self.make_app(config=cfg)
        app.run_startup()
        app.handle_event(AppEvent("extra_long_click"))
        app.handle_event(AppEvent("click"))
        self._open_setpoint_action(app)
        self.assertEqual(app.screen, SCREEN_SETPOINT)

        footer = app.display.region("footer")
        selected = app.selected_sensor
        layout = _layout_footer_editor_field(
            region_width=footer.width,
            font=footer.default_font,
            sensor=selected,
            field="hysteresis",
            precision=1,
        )
        text_prefix_width = footer.default_font.text_width("+1.0")
        glyph_x = layout.value_x + text_prefix_width + 1
        glyph_y = 56 + layout.value_y
        frame = bytes(backend.buffer)
        degree = footer.default_font.resolve_glyph(176)
        fallback = footer.default_font.resolve_glyph(ord("?"))
        self.assertIsNotNone(degree)
        self.assertIsNotNone(fallback)
        degree_pixels = {
            (x, y)
            for x in range(degree.width)
            for y in range(footer.default_font.height)
            if (degree.data[x] >> y) & 1
        }
        fallback_pixels = {
            (x, y)
            for x in range(fallback.width)
            for y in range(footer.default_font.height)
            if (fallback.data[x] >> y) & 1
        }
        rendered_degree_pixels = {
            (x, y)
            for x in range(degree.width)
            for y in range(footer.default_font.height)
            if pixel_is_on(frame, glyph_x + x, glyph_y + y)
        }
        self.assertEqual(rendered_degree_pixels, degree_pixels)
        self.assertNotEqual(rendered_degree_pixels, fallback_pixels)

    def test_extra_long_click_exits_editor_without_opening_basic_settings(self):
        app, _, _, adapter, _, _ = self.make_app()
        app.run_startup()
        app.handle_event(AppEvent("long_click"))
        self.assertEqual(app.screen, SCREEN_SETPOINT)
        app.handle_event(AppEvent("rotate", 1))
        adapter.button_queue.put(("EncoderButton", BUTTON_EXTRA_LONG_CLICK, 3200))
        app.handle_event(adapter.poll_events()[0])
        self.assertEqual(app.screen, SCREEN_DEFAULT)
        self.assertEqual(app.selected_sensor.saved_setpoint, 21.0)

    def test_extra_long_click_closes_setup_actions_without_completing_setup(self):
        app, *_ = self.make_app(config=replace(default_config(), setup_code_enabled=False))
        app.run_startup()
        app.handle_event(AppEvent("extra_long_click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("click"))
        app.handle_event(AppEvent("extra_long_click"))
        self.assertEqual(app.screen, SCREEN_SETUP_SENSORS)
        self.assertIsNone(app._setup_sensor_action_index)
        app.handle_event(AppEvent("extra_long_click"))
        self.assertEqual(app.screen, SCREEN_DEFAULT)

    def test_extra_long_click_opens_basic_settings(self):
        app, _, _, adapter, _, _ = self.make_app()
        app.run_startup()
        adapter.button_queue.put(("EncoderButton", BUTTON_EXTRA_LONG_CLICK, 3200))
        event = adapter.poll_events()[0]
        app.handle_event(event)
        self.assertEqual(app.screen, SCREEN_BASIC_SETTINGS)

    def test_app_stops_input_handlers_and_closes_display_on_exit(self):
        app, backend, _, _, rotary, button = self.make_app(with_producers=True)
        app.run(runtime_seconds=0, poll_interval=0)
        self.assertTrue(rotary.started)
        self.assertTrue(button.started)
        self.assertTrue(rotary.stopped)
        self.assertTrue(button.stopped)
        self.assertTrue(backend.closed)

    def test_startup_second_producer_failure_cleans_first_and_display(self):
        backend = RecordingBackend()
        display = build_display(backend)
        rotary = FakeProducer()
        button = ActiveBeforeRaiseProducer()
        adapter = QueueInputAdapter(
            rotary_queue=Queue(),
            button_queue=Queue(),
            rotary_factory=lambda _queue: rotary,
            button_factory=lambda _queue: button,
        )
        app = TempCtrlApp(
            display=display,
            input_adapter=adapter,
            discover_sensor_ids=lambda: ["s1", "s2"],
            load_config=default_config,
            read_initial_values=lambda _ids: {"s1": 21.5, "s2": 26.0},
            apply_output_levels=lambda _levels: None,
            clock=lambda: datetime(2026, 12, 13, 18, 30),
        )
        with self.assertRaisesRegex(RuntimeError, "partial allocation"):
            app.start()
        self.assertTrue(rotary.started)
        self.assertTrue(rotary.stopped)
        self.assertTrue(button.started)
        self.assertTrue(button.stopped)
        self.assertFalse(button.active)
        self.assertTrue(backend.closed)
        self.assertGreaterEqual(rotary.stop_calls, 1)
        app.shutdown()
        app.shutdown()

    def test_shutdown_attempts_both_cleanups_when_one_fails(self):
        backend = RecordingBackend()
        display = build_display(backend)
        button = FailingProducer(fail_stop=True)
        adapter = QueueInputAdapter(
            rotary_queue=Queue(),
            button_queue=Queue(),
            button_factory=lambda _queue: button,
        )
        adapter.start()
        app = TempCtrlApp(
            display=display,
            input_adapter=adapter,
            discover_sensor_ids=lambda: [],
            load_config=default_config,
            read_initial_values=lambda _ids: {},
            apply_output_levels=lambda _levels: None,
        )
        with self.assertRaisesRegex(RuntimeError, "Shutdown cleanup failed"):
            app.shutdown()
        self.assertTrue(backend.closed)
        app.shutdown()

    def test_footer_editor_overwrite_suffix_and_discard_pending_on_long_click(self):
        editor = FooterTextEditor(
            initial_text="Kuche",
            allowed_characters=list("KLuche "),
        )
        editor.handle_event(AppEvent("rotate", 1))
        editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.text, "Luche")
        editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.text, "Luche")
        editor.handle_event(AppEvent("rotate", 1))
        self.assertEqual(editor.handle_event(AppEvent("long_click")), "Luche")

    def test_footer_editor_successive_backspaces_and_pending_discard(self):
        editor = FooterTextEditor(
            initial_text="Kuche",
            allowed_characters=list("Kucdhe "),
        )
        editor.handle_event(AppEvent("click"))
        editor.handle_event(AppEvent("click"))
        editor.handle_event(AppEvent("rotate", 1))
        editor.handle_event(AppEvent("double_click"))
        self.assertEqual(editor.text, "Kche")
        editor.handle_event(AppEvent("double_click"))
        self.assertEqual(editor.text, "che")
        self.assertEqual(editor.cursor, 0)

    def test_footer_editor_double_click_at_first_position_only_discards_pending(self):
        editor = FooterTextEditor(
            initial_text="Ab",
            allowed_characters=list("ABb "),
        )
        editor.handle_event(AppEvent("rotate", 1))
        editor.handle_event(AppEvent("double_click"))
        self.assertEqual(editor.text, "Ab")
        editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.cursor, 1)
        self.assertEqual(editor.text, "Ab")

    def test_footer_editor_limit_end_cell_and_delete_from_end_cell(self):
        editor = FooterTextEditor(
            initial_text="",
            allowed_characters=["A", "B"],
        )
        for _ in range(15):
            editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.text, "A" * 15)
        self.assertEqual(editor.cursor, 15)
        self.assertEqual(editor.handle_event(AppEvent("long_click")), "A" * 15)
        editor.handle_event(AppEvent("rotate", 1))
        editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.text, "A" * 15)
        editor.handle_event(AppEvent("double_click"))
        self.assertEqual(editor.text, "A" * 14)
        self.assertEqual(editor.cursor, 14)

    def test_footer_editor_rejects_more_than_15_characters(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 15"):
            FooterTextEditor(
                initial_text="",
                allowed_characters=["A"],
                max_characters=16,
            )

    def test_footer_editor_unsupported_initial_character_is_preserved_until_overwrite(self):
        editor = FooterTextEditor(
            initial_text="A#C",
            allowed_characters=["A", "B", "C", " "],
        )
        editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.text, "A#C")
        editor.handle_event(AppEvent("rotate", 1))
        editor.handle_event(AppEvent("click"))
        self.assertEqual(editor.text, "ABC")

    def test_footer_editor_renders_15_wide_characters_and_inverted_end_cell(self):
        backend = RecordingBackend()
        display = build_display(backend)
        editor = FooterTextEditor(
            initial_text="W" * 15,
            allowed_characters=["W"],
        )
        for _ in range(15):
            editor.handle_event(AppEvent("click"))
        editor.render(display.region("footer"))
        display.update()
        frame = backend.buffer
        for index in range(15):
            start_x = index * 8
            cell_has_pixel = any(
                pixel_is_on(frame, x, y)
                for x in range(start_x, start_x + 8)
                for y in range(56, 64)
            )
            self.assertTrue(cell_has_pixel)
        for x in range(120, 128):
            for y in range(56, 64):
                self.assertTrue(pixel_is_on(frame, x, y))

    def test_dialog_wrap_with_line_breaks_and_overflow_ellipsis(self):
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        text = "Line 1\nLine 2 with many words that must wrap\nLine 3\nLine 4\nLine 5\nLine 6\nLine 7"
        lines = wrap_text_lines_with_breaks(font8, text, max_width=104, max_lines=6)
        self.assertLessEqual(len(lines), 6)
        for line in lines:
            self.assertLessEqual(font8.text_width(line), 104)
        self.assertTrue(lines[-1].endswith("..."))

    def test_modal_dialog_rejects_duplicate_visible_display_labels(self):
        with self.assertRaisesRegex(ValueError, "distinct visible choices"):
            ModalMessageDialog(
                category="Info",
                message="Choose",
                actions=[
                    DialogAction(action_id="accept", label="Accept", display_label="OK"),
                    DialogAction(action_id="confirm", label="Confirm", display_label="OK"),
                ],
                initial_action_id="accept",
            )

    def test_modal_dialog_icons_main_inversion_and_action_selection(self):
        backend = RecordingBackend()
        display = build_display(backend)
        for category, icon_pixel in (
            ("Info", (10, 32)),
            ("Warning", (10, 19)),
            ("Error", (7, 29)),
        ):
            with self.subTest(category=category):
                dialog = ModalMessageDialog.ok(category=category, message="Test")
                dialog.render(display)
                display.update()
                frame = backend.buffer
                self.assertTrue(pixel_is_on(frame, 100, 54))
                self.assertFalse(pixel_is_on(frame, icon_pixel[0], icon_pixel[1]))
                self.assertTrue(any(pixel_is_on(frame, x, y) for x in range(0, 128) for y in range(56, 64)))
                result = dialog.handle_event(AppEvent("click"))
                self.assertEqual(result.selected_action_id, "ok")

        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        labels = ["Retry", "Skip", "Stop"]
        slots = _layout_dialog_action_slots(font=font8, footer_width=128, labels=labels)
        dialog_three = ModalMessageDialog(
            category="Info",
            message="Actions",
            actions=[
                DialogAction(action_id="retry", label="Retry operation", display_label="Retry"),
                DialogAction(action_id="skip", label="Skip current step", display_label="Skip"),
                DialogAction(action_id="stop", label="Stop now", display_label="Stop"),
            ],
            initial_action_id="skip",
        )
        dialog_three.render(display)
        display.update()
        frame = backend.buffer
        for slot in slots:
            self.assertTrue(
                any(
                    pixel_is_on(frame, x, y)
                    for x in range(slot.start_x, slot.start_x + slot.width)
                    for y in range(56, 64)
                )
            )
        selected_slot = slots[1]
        selected_column = selected_slot.start_x + (selected_slot.width // 2)
        self.assertTrue(all(pixel_is_on(frame, selected_column, y) for y in range(56, 64)))
        dialog_three.handle_event(AppEvent("rotate", 1))
        self.assertEqual(dialog_three.handle_event(AppEvent("click")).selected_action_id, "stop")
        dialog_three.handle_event(AppEvent("rotate", -1))
        self.assertEqual(dialog_three.handle_event(AppEvent("click")).selected_action_id, "skip")

    def test_modal_dialog_consumes_events_and_returns_selected_action_only(self):
        app, _, _, _, _, _ = self.make_app()
        app.run_startup()
        self.assertEqual(app.selected_sensor.config.sensor_id, "s1")
        dialog = ModalMessageDialog.ok_cancel(
            category="Warning",
            message="Confirm?",
            ok_action_id="continue",
            cancel_action_id="abort",
        )
        app.show_modal_dialog(dialog)
        app.handle_event(AppEvent("rotate", 1))
        self.assertEqual(app.selected_sensor.config.sensor_id, "s1")
        app.handle_event(AppEvent("click"))
        self.assertEqual(app.take_dialog_result(), "abort")
        self.assertEqual(app.selected_sensor.config.sensor_id, "s1")

    def test_wrap_text_lines_respects_width_and_truncates(self):
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        lines = wrap_text_lines(
            font8,
            "This is a very long startup failure reason that must be wrapped and shortened",
            max_width=60,
            max_lines=3,
        )
        self.assertLessEqual(len(lines), 3)
        for line in lines:
            self.assertLessEqual(font8.text_width(line), 60)
        self.assertTrue(lines[-1].endswith("..."))

    def test_display_error_renders_long_reason_via_display_path(self):
        long_reason = (
            "Sensor startup failed because measured value is unavailable and "
            "configuration could not be applied to output channel OUT2."
        )
        app, backend, _, _, _, _ = self.make_app(discover_error=RuntimeError(long_reason))
        self.assertEqual(app.run_startup(), SCREEN_DISPLAY_ERROR)
        self.assertEqual(app.screen, SCREEN_DISPLAY_ERROR)
        self.assertTrue(any(byte != 0 for byte in backend.buffer))
        font8 = Font.from_file(FONT_DIR / "font8x8_basic_graphicsLib.json")
        for line in wrap_text_lines(font8, long_reason, max_width=107, max_lines=4):
            self.assertLessEqual(font8.text_width(line), 107)


if __name__ == "__main__":
    unittest.main()
