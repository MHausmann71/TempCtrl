"""TempCtrl startup FSM and default-screen runtime."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from decimal import ROUND_CEILING
from decimal import ROUND_FLOOR
from decimal import ROUND_HALF_UP
from datetime import datetime
import logging
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Event, Lock, Thread
import tempfile
import time

from DisplayLibrary.graphicsLib import Display, DisplayRegion, Font, RegionSpec
from DisplayLibrary.tools.window_display_backend import WindowDisplayBackend
import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode


logger = logging.getLogger(__name__)


HEATING = "Heating"
COOLING = "Cooling"

SCREEN_DEFAULT = "Default Screen"
SCREEN_SETUP_SENSORS = "Setup Sensors"
SCREEN_SETPOINT = "Setpoint"
SCREEN_BASIC_SETTINGS = "Basic Settings"
SCREEN_DISPLAY_ERROR = "Display Error"
FIELD_SETPOINT = "setpoint"
FIELD_HYSTERESIS = "hysteresis"
FIELD_PROTECTION = "protection"
FIELD_SENSOR_CONFIG = "__sensor_config__"
FIELD_SETPOINT_CONFIRMED = "__setpoint_confirmed__"
FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED = "__sensor_config_and_setpoint_confirmed__"
SCREEN_SETUP_ACCESS = "Setup Access"
SETPOINT_GRID_STEP = Decimal("0.5")
LIMIT_STEP = Decimal("0.1")
SETPOINT_LIMIT_MIN = -55.0
SETPOINT_LIMIT_MAX = 125.0
HYSTERESIS_LIMIT_MIN = 0.5
HYSTERESIS_LIMIT_MAX = 20.0
PROTECTION_PUBLIC = "Public"
PROTECTION_PROTECTED = "Protected"

BUTTON_CLICK = 1
BUTTON_DOUBLE_CLICK = 2
BUTTON_LONG_CLICK = 3
BUTTON_EXTRA_LONG_CLICK = 4

SQUARE_SIZE = 7
SQUARE_X = 120
SQUARE_Y = 0


@dataclass(frozen=True)
class SensorConfig:
    sensor_id: str
    name: str
    output_id: str
    mode: str
    threshold: float
    hysteresis: float
    protection: str = PROTECTION_PROTECTED
    setpoint_min: float = -40.0
    setpoint_max: float = 80.0
    hysteresis_min: float = HYSTERESIS_LIMIT_MIN
    hysteresis_max: float = 20.0


@dataclass(frozen=True)
class AppConfig:
    room_name: str | None
    sensors: dict[str, SensorConfig]
    setup_code_enabled: bool = True
    setup_code: str = "1234"
    ignored_sensor_outputs: dict[str, str] = field(default_factory=dict)
    setpoint_confirmed: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class AppEvent:
    name: str
    payload: int | None = None


@dataclass(frozen=False)
class SensorRuntime:
    sensor_id: str
    settings: SensorSettings
    temperature: float | None = None
    output_level: int = 0

    @property
    def config(self) -> SensorConfig:
        return self.settings.get(self.sensor_id)

    @property
    def saved_setpoint(self) -> float:
        return self.config.threshold

    @property
    def saved_hysteresis(self) -> float:
        return self.config.hysteresis


@dataclass(frozen=True)
class EditorFieldLayout:
    font: Font
    value_x: int
    value_y: int
    max_value_width: int
    star_x: int


@dataclass(frozen=True)
class DialogAction:
    action_id: str
    label: str
    display_label: str | None = None


@dataclass(frozen=True)
class DialogEventResult:
    consumed: bool
    selected_action_id: str | None = None


@dataclass(frozen=True)
class DialogActionSlot:
    start_x: int
    width: int
    text: str
    use_cell_rendering: bool = False


@dataclass(frozen=True)
class HardwareOutput:
    output_id: str
    type: str
    gpio: int
    relay_number: int | None
    display_label: str


@dataclass(frozen=True)
class HardwareConfig:
    outputs: tuple[HardwareOutput, ...]

    def output_by_id(self, output_id: str) -> HardwareOutput:
        for output in self.outputs:
            if output.output_id == output_id:
                return output
        raise KeyError(output_id)

    @property
    def output_ids(self) -> tuple[str, ...]:
        return tuple(output.output_id for output in self.outputs)


@dataclass(frozen=True)
class OutputChoice:
    output_id: str
    display_label: str


NO_OUTPUT_AVAILABLE_LABEL = "No output available"


@dataclass(frozen=True)
class SetupSensorEntry:
    sensor_id: str
    status: str
    is_present: bool
    name: str | None
    output_id: str | None
    output_label: str | None


@dataclass(frozen=True)
class SetupMeasurementResult:
    sensor_id: str
    temperature: float | None


@dataclass(frozen=False)
class SetupSensorDraft:
    sensor_id: str
    name: str | None = None
    output_id: str | None = None
    mode: str | None = None
    protection: str | None = None
    setpoint_min: float = -40.0
    setpoint_max: float = 80.0
    hysteresis_min: float = HYSTERESIS_LIMIT_MIN
    hysteresis_max: float = 5.0
    hysteresis: float = 1.0
    paused_limit_step: int | None = None


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader rejecting duplicate keys, including merged mappings."""

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict:
        self.flatten_mapping(node)
        mapping: dict = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as error:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found an unhashable key",
                    key_node.start_mark,
                ) from error
            if duplicate:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


class AppSettingsStore:
    """Read YAML with unique keys and publish settings atomically."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            with self.path.open(encoding="utf-8") as source:
                data = yaml.load(source, Loader=_UniqueKeyLoader)
        except yaml.YAMLError as error:
            raise ValueError(f"Invalid YAML in {self.path}: {error}") from error
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ValueError(f"App settings in {self.path} must be a mapping.")
        return dict(data)

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_path = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f"{self.path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as target:
                yaml.safe_dump(data, target, sort_keys=False, allow_unicode=True)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary_path, self.path)
        except Exception:
            try:
                os.remove(temporary_path)
            except FileNotFoundError:
                pass
            raise

    def update_room_name(self, room_name: str) -> None:
        data = self.load()
        data["room_name"] = room_name
        self.save(data)

    def update_sensor_value(self, sensor_id: str, field: str, value: object) -> None:
        data = self.load()
        sensors_data = data.get("sensors")
        if not isinstance(sensors_data, dict):
            sensors_data = {}
        sensor_data = sensors_data.get(sensor_id)
        if not isinstance(sensor_data, dict):
            sensor_data = {}
        if field == FIELD_SENSOR_CONFIG:
            if not isinstance(value, dict):
                raise ValueError("Sensor configuration payload must be a mapping.")
            sensor_data.update(value)
            sensors_data[sensor_id] = sensor_data
            data["sensors"] = sensors_data
            self.save(data)
            return
        if field == FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED:
            if not isinstance(value, dict):
                raise ValueError("Sensor configuration payload must be a mapping.")
            sensor_payload = value.get("sensor")
            confirmed_payload = value.get("setpoint_confirmed")
            if not isinstance(sensor_payload, dict):
                raise ValueError("Sensor configuration payload must include 'sensor' mapping.")
            if not isinstance(confirmed_payload, bool):
                raise ValueError("Sensor configuration payload must include boolean 'setpoint_confirmed'.")
            sensor_data.update(sensor_payload)
            sensors_data[sensor_id] = sensor_data
            data["sensors"] = sensors_data
            confirmed = data.get("setpoint_confirmed")
            if not isinstance(confirmed, dict):
                confirmed = {}
            confirmed[sensor_id] = confirmed_payload
            data["setpoint_confirmed"] = confirmed
            self.save(data)
            return
        if field == FIELD_SETPOINT:
            sensor_data["threshold"] = float(value)
            confirmed = data.get("setpoint_confirmed")
            if not isinstance(confirmed, dict):
                confirmed = {}
            confirmed[sensor_id] = True
            data["setpoint_confirmed"] = confirmed
        elif field == FIELD_HYSTERESIS:
            sensor_data["hysteresis"] = float(value)
        elif field == FIELD_PROTECTION:
            sensor_data["protection"] = _normalize_protection(value)
        elif field == FIELD_SETPOINT_CONFIRMED:
            confirmed = data.get("setpoint_confirmed")
            if not isinstance(confirmed, dict):
                confirmed = {}
            confirmed[sensor_id] = bool(value)
            data["setpoint_confirmed"] = confirmed
            self.save(data)
            return
        else:
            raise ValueError(f"Unknown settings field: {field!r}")
        sensors_data[sensor_id] = sensor_data
        data["sensors"] = sensors_data
        self.save(data)


def device_settings_path() -> Path:
    return Path.home() / ".config" / "TempCtrl" / "tempctrl_app_setup.yaml"


class DeviceSettingsStore(AppSettingsStore):
    """Complete device settings, independent of the program and simulation fixtures."""

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path if path is not None else device_settings_path())

    def load_config(self) -> AppConfig:
        data = self.load()
        if any(key in data for key in ("button", "outputs", "rotary", "display")):
            raise ValueError("Hardware settings belong in config/hardware.yaml.")
        if "setpoint_confirmed" in data:
            raise ValueError("Put setpoint_confirmed inside each device sensor.")
        known = {"room_name", "setup_code_enabled", "setup_code", "sensors", "ignored_sensor_outputs"}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Unknown device setting: {next(iter(unknown))!r}")
        raw_sensors = data.get("sensors", {})
        ignored = data.get("ignored_sensor_outputs", {})
        if not isinstance(raw_sensors, dict) or not isinstance(ignored, dict):
            raise ValueError("Invalid sensor mappings.")
        sensors = {}
        confirmed = {}
        for sensor_id, raw in raw_sensors.items():
            if not isinstance(sensor_id, str) or not sensor_id.strip() or not isinstance(raw, dict):
                raise ValueError("Invalid sensor ID or configuration.")
            values = dict(raw)
            if "setpoint_confirmed" in values:
                flag = values.pop("setpoint_confirmed")
                if not isinstance(flag, bool):
                    raise ValueError("Invalid setpoint confirmation.")
                confirmed[sensor_id] = flag
            try:
                sensor = SensorConfig(sensor_id=sensor_id, **values)
            except TypeError as error:
                raise ValueError(f"Invalid settings for sensor {sensor_id}.") from error
            if not isinstance(sensor.name, str) or not sensor.name.strip() or sensor.mode not in (HEATING, COOLING):
                raise ValueError(f"Invalid name or mode for {sensor_id}.")
            if not isinstance(sensor.protection, str):
                raise ValueError(f"Invalid protection for {sensor_id}.")
            numbers = (sensor.threshold, sensor.hysteresis, sensor.setpoint_min, sensor.setpoint_max,
                       sensor.hysteresis_min, sensor.hysteresis_max)
            if any(type(n) not in (int, float) or not math.isfinite(n) for n in numbers):
                raise ValueError(f"Invalid numeric setting for {sensor_id}.")
            if not isinstance(sensor.output_id, str) or not sensor.output_id.strip():
                raise ValueError(f"Invalid output for {sensor_id}.")
            _setpoint_selectable_bounds(sensor.setpoint_min, sensor.setpoint_max)
            if sensor.hysteresis_min > sensor.hysteresis_max:
                raise ValueError(f"Invalid hysteresis range for {sensor_id}.")
            sensors[sensor_id] = _normalize_sensor_config(sensor)
        if any(not isinstance(key, str) or not key.strip() or not isinstance(value, str)
               for key, value in ignored.items()):
            raise ValueError("Invalid ignored sensor reservation.")
        config = AppConfig(
            room_name=data.get("room_name"),
            setup_code_enabled=data.get("setup_code_enabled", True),
            setup_code=data.get("setup_code", "1234"),
            sensors=sensors,
            ignored_sensor_outputs=ignored,
            setpoint_confirmed=confirmed,
        )
        _validate_setup_access_settings(config)
        _normalize_room_name_for_startup(config.room_name)
        return config

    def save(self, data: dict) -> None:
        # The shared store passes confirmation updates separately. Publish both in one file.
        data = dict(data)
        data.setdefault("room_name", "")
        data.setdefault("setup_code_enabled", True)
        data.setdefault("setup_code", "1234")
        data.setdefault("ignored_sensor_outputs", {})
        sensors = data.setdefault("sensors", {})
        for sensor_id, confirmed in data.pop("setpoint_confirmed", {}).items():
            sensors[sensor_id]["setpoint_confirmed"] = confirmed
        super().save(data)


class OutputAssignmentRules:
    """Validate and query logical output reservations for sensor setup."""

    def __init__(self, hardware: HardwareConfig) -> None:
        self._hardware = hardware
        self._choices = tuple(
            OutputChoice(output_id=output.output_id, display_label=output.display_label)
            for output in hardware.outputs
        )
        self._output_ids = {choice.output_id for choice in self._choices}

    def ordered_choices(self) -> tuple[OutputChoice, ...]:
        return self._choices

    def validate_reservations(
        self,
        saved_assignments: dict[str, str],
        *,
        ignored_assignments: dict[str, str] | None = None,
    ) -> None:
        combined = self._combined_assignments(saved_assignments, ignored_assignments)
        reservations: dict[str, str] = {}
        for sensor_id, output_id in combined.items():
            if not isinstance(output_id, str) or not output_id.strip():
                raise ValueError(f"Sensor '{sensor_id}' must reserve exactly one output.")
            if output_id not in self._output_ids:
                raise ValueError(f"Unknown output reference '{output_id}' for sensor '{sensor_id}'.")
            reserved_sensor = reservations.get(output_id)
            if reserved_sensor is not None and reserved_sensor != sensor_id:
                raise ValueError(
                    f"Output '{output_id}' is reserved by both '{reserved_sensor}' and '{sensor_id}'."
                )
            reservations[output_id] = sensor_id

    def available_choices_for_sensor(
        self,
        sensor_id: str,
        *,
        saved_assignments: dict[str, str],
        ignored_assignments: dict[str, str] | None = None,
    ) -> tuple[OutputChoice, ...]:
        combined = self._combined_assignments(saved_assignments, ignored_assignments)
        current_output = combined.get(sensor_id)
        if current_output is not None and current_output not in self._output_ids:
            raise ValueError(f"Unknown output reference '{current_output}' for sensor '{sensor_id}'.")
        reserved_by_others = {
            output_id
            for other_sensor_id, output_id in combined.items()
            if other_sensor_id != sensor_id
        }
        return tuple(
            choice
            for choice in self._choices
            if choice.output_id == current_output or choice.output_id not in reserved_by_others
        )

    def visible_choices_for_sensor(
        self,
        sensor_id: str,
        *,
        saved_assignments: dict[str, str],
        ignored_assignments: dict[str, str] | None = None,
    ) -> tuple[str, ...]:
        choices = self.available_choices_for_sensor(
            sensor_id,
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )
        if choices:
            return tuple(choice.display_label for choice in choices)
        return (NO_OUTPUT_AVAILABLE_LABEL,)

    def assign_output(
        self,
        sensor_id: str,
        output_id: str,
        *,
        saved_assignments: dict[str, str],
        ignored_assignments: dict[str, str] | None = None,
    ) -> dict[str, str]:
        prospective = dict(saved_assignments)
        prospective[sensor_id] = output_id
        self.validate_reservations(prospective, ignored_assignments=ignored_assignments)
        return prospective

    def delete_assignment(self, sensor_id: str, *, saved_assignments: dict[str, str]) -> dict[str, str]:
        prospective = dict(saved_assignments)
        prospective.pop(sensor_id, None)
        return prospective

    @staticmethod
    def _combined_assignments(
        saved_assignments: dict[str, str],
        ignored_assignments: dict[str, str] | None,
    ) -> dict[str, str]:
        combined = dict(saved_assignments)
        if ignored_assignments is not None:
            for sensor_id, output_id in ignored_assignments.items():
                if sensor_id in combined and combined[sensor_id] != output_id:
                    raise ValueError(
                        f"Sensor '{sensor_id}' has conflicting output reservations."
                    )
                combined[sensor_id] = output_id
        return combined


class SetupSensorMeasurementWorker:
    """Measure setup sensor temperatures on a background thread."""

    def __init__(self, measure_sensor: Callable[[str], float | None]) -> None:
        self._measure_sensor = measure_sensor
        self._requests: Queue[str] = Queue()
        self._results: Queue[SetupMeasurementResult] = Queue()
        self._pending: set[str] = set()
        self._lock = Lock()
        self._stop_event = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = Thread(target=self._run, name="setup-sensor-measure", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        with self._lock:
            self._pending.clear()
        while True:
            try:
                self._requests.get_nowait()
            except Empty:
                break

    def request(self, sensor_id: str) -> None:
        with self._lock:
            if sensor_id in self._pending:
                return
            self._pending.add(sensor_id)
        self._requests.put(sensor_id)

    def poll_results(self) -> list[SetupMeasurementResult]:
        results: list[SetupMeasurementResult] = []
        while True:
            try:
                result = self._results.get_nowait()
            except Empty:
                break
            results.append(result)
        return results

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                sensor_id = self._requests.get(timeout=0.1)
            except Empty:
                continue
            try:
                measured = self._measure_sensor(sensor_id)
                result = SetupMeasurementResult(
                    sensor_id=sensor_id,
                    temperature=_normalize_setup_temperature(measured),
                )
            except Exception:
                result = SetupMeasurementResult(sensor_id=sensor_id, temperature=None)
            with self._lock:
                self._pending.discard(sensor_id)
            self._results.put(result)


class FooterTextEditor:
    """Reusable 15-character footer editor rendered in fixed 8px cells.

    The editor always uses the first configured allowed character as the pending
    character for a new empty position. Existing unsupported characters are kept
    in the accepted text until explicitly overwritten at their cursor position.
    """

    def __init__(
        self,
        *,
        initial_text: str,
        allowed_characters: Sequence[str],
        max_characters: int = 15,
    ) -> None:
        if not 1 <= max_characters <= 15:
            raise ValueError("max_characters must be between 1 and 15.")
        if len(initial_text) > max_characters:
            raise ValueError("initial_text exceeds max_characters.")
        normalized_allowed = _normalize_allowed_characters(allowed_characters)
        if not normalized_allowed:
            raise ValueError("allowed_characters must not be empty.")
        self._max_characters = max_characters
        self._allowed_characters = normalized_allowed
        self._allowed_index = {character: index for index, character in enumerate(normalized_allowed)}
        self._accepted_characters: list[str] = list(initial_text)
        self._cursor = 0
        self._pending_index = 0
        self._pending_modified = False
        self._reset_pending_for_cursor()

    @property
    def text(self) -> str:
        return "".join(self._accepted_characters)

    @property
    def max_characters(self) -> int:
        return self._max_characters

    @property
    def cursor(self) -> int:
        return self._cursor

    def handle_event(self, event: AppEvent) -> str | None:
        if event.name == "rotate" and event.payload in (1, -1):
            self._rotate(int(event.payload))
            return None
        if event.name == "click":
            self._accept_pending()
            return None
        if event.name == "double_click":
            self._delete_left()
            return None
        if event.name == "long_click":
            return self.text
        return None

    def render(self, footer_region: DisplayRegion, font: Font | None = None) -> None:
        selected_font = font if font is not None else footer_region.default_font
        footer_region.clear()
        cell_count = self._max_characters + 1
        for cell_index in range(cell_count):
            cell_x = cell_index * 8
            if cell_x >= footer_region.width:
                break
            active = cell_index == self._cursor
            if active:
                fill_rect(footer_region, cell_x, 0, 8, min(8, footer_region.height), value=True)
            if cell_index == self._max_characters:
                continue
            character = self._character_for_cell(cell_index)
            _draw_character_in_cell(
                footer_region,
                selected_font,
                character,
                cell_x=cell_x,
                cell_y=0,
                cell_width=8,
                cell_height=min(8, footer_region.height),
                inverted=active,
            )

    def _is_end_cell_active(self) -> bool:
        return self._cursor == self._max_characters

    def _character_for_cell(self, cell_index: int) -> str:
        if cell_index < len(self._accepted_characters):
            if cell_index == self._cursor and self._pending_modified:
                return self._allowed_characters[self._pending_index]
            return self._accepted_characters[cell_index]
        if cell_index == self._cursor and cell_index < self._max_characters:
            return self._allowed_characters[self._pending_index]
        return " "

    def _reset_pending_for_cursor(self) -> None:
        self._pending_modified = False
        if self._is_end_cell_active():
            self._pending_index = 0
            return
        if self._cursor < len(self._accepted_characters):
            current_character = self._accepted_characters[self._cursor]
            self._pending_index = self._allowed_index.get(current_character, 0)
            return
        self._pending_index = 0

    def _rotate(self, direction: int) -> None:
        if self._is_end_cell_active():
            return
        count = len(self._allowed_characters)
        self._pending_index = (self._pending_index + direction) % count
        self._pending_modified = True

    def _accept_pending(self) -> None:
        if self._is_end_cell_active():
            return
        pending_character = self._allowed_characters[self._pending_index]
        if self._cursor < len(self._accepted_characters):
            if self._pending_modified:
                self._accepted_characters[self._cursor] = pending_character
            self._cursor += 1
        elif self._cursor < self._max_characters:
            self._accepted_characters.append(pending_character)
            self._cursor += 1
        self._reset_pending_for_cursor()

    def _delete_left(self) -> None:
        if self._cursor > 0:
            delete_index = self._cursor - 1
            if delete_index < len(self._accepted_characters):
                del self._accepted_characters[delete_index]
            self._cursor -= 1
        self._reset_pending_for_cursor()


class ModalMessageDialog:
    CATEGORIES = {"Info", "Warning", "Error"}

    def __init__(
        self,
        *,
        category: str,
        message: str,
        actions: Sequence[DialogAction],
        initial_action_id: str | None = None,
    ) -> None:
        if category not in self.CATEGORIES:
            raise ValueError("category must be one of: Info, Warning, Error.")
        if not message:
            raise ValueError("message must not be empty.")
        if not 1 <= len(actions) <= 3:
            raise ValueError("actions must contain between one and three entries.")
        seen_ids: set[str] = set()
        for action in actions:
            if not action.action_id:
                raise ValueError("action_id must not be empty.")
            if not action.label:
                raise ValueError("action label must not be empty.")
            if action.display_label is not None and not action.display_label:
                raise ValueError("display_label must not be empty when provided.")
            if action.action_id in seen_ids:
                raise ValueError(f"Duplicate action_id: {action.action_id!r}")
            seen_ids.add(action.action_id)
        self.category = category
        self.message = message
        self.actions = tuple(actions)
        _validate_visible_labels(
            [action.display_label if action.display_label is not None else action.label for action in self.actions]
        )
        if initial_action_id is None:
            self._selected_index = 0
        else:
            self._selected_index = _resolve_action_index(self.actions, initial_action_id)

    @classmethod
    def ok(
        cls,
        *,
        category: str,
        message: str,
        action_id: str = "ok",
        label: str = "OK",
    ) -> "ModalMessageDialog":
        return cls(
            category=category,
            message=message,
            actions=[DialogAction(action_id=action_id, label=label)],
            initial_action_id=action_id,
        )

    @classmethod
    def ok_cancel(
        cls,
        *,
        category: str,
        message: str,
        ok_action_id: str = "ok",
        ok_label: str = "OK",
        cancel_action_id: str = "cancel",
        cancel_label: str = "Cancel",
        initial_action_id: str | None = None,
    ) -> "ModalMessageDialog":
        return cls(
            category=category,
            message=message,
            actions=[
                DialogAction(action_id=ok_action_id, label=ok_label),
                DialogAction(action_id=cancel_action_id, label=cancel_label),
            ],
            initial_action_id=initial_action_id if initial_action_id is not None else ok_action_id,
        )

    def handle_event(self, event: AppEvent) -> DialogEventResult:
        if event.name == "rotate" and event.payload in (1, -1):
            if len(self.actions) > 1:
                self._selected_index = (self._selected_index + int(event.payload)) % len(self.actions)
            return DialogEventResult(consumed=True)
        if event.name == "click":
            return DialogEventResult(
                consumed=True,
                selected_action_id=self.actions[self._selected_index].action_id,
            )
        return DialogEventResult(consumed=True)

    def render(self, display: Display) -> None:
        header = display.region("header")
        main = display.region("main")
        footer = display.region("footer")
        header.clear()
        main.clear(value=True)
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, self.category, align="left")
        _draw_dialog_icon(main, self.category)
        lines = wrap_text_lines_with_breaks(
            font_8,
            self.message,
            max_width=104,
            max_lines=6,
        )
        for line_index, line in enumerate(lines):
            main.draw_text(24, line_index * 8, line, font=font_8, align="left", invert=True)
        self._render_actions(footer, font_8)

    def _render_actions(self, footer: DisplayRegion, font: Font) -> None:
        labels = [action.display_label if action.display_label is not None else action.label for action in self.actions]
        slots = _layout_dialog_action_slots(font=font, footer_width=footer.width, labels=labels)
        for action_index, slot in enumerate(slots):
            selected = action_index == self._selected_index
            if selected:
                fill_rect(footer, slot.start_x, 0, slot.width, min(8, footer.height), value=True)
            if slot.use_cell_rendering:
                _draw_label_cells(
                    footer,
                    font,
                    slot.text,
                    slot_start_x=slot.start_x,
                    slot_width=slot.width,
                    inverted=selected,
                )
                continue
            text_center_x = slot.start_x + (slot.width // 2)
            footer.draw_text(
                text_center_x,
                0,
                slot.text,
                font=font,
                align="center",
                invert=selected,
            )


class QueueInputAdapter:
    """Translate rotary/button queue payloads to app events."""

    def __init__(
        self,
        rotary_queue: Queue | None = None,
        button_queue: Queue | None = None,
        rotary_factory: Callable[[Queue], object] | None = None,
        button_factory: Callable[[Queue], object] | None = None,
    ) -> None:
        self._rotary_queue = rotary_queue if rotary_queue is not None else Queue()
        self._button_queue = button_queue if button_queue is not None else Queue()
        self._rotary_factory = rotary_factory
        self._button_factory = button_factory
        self._rotary = None
        self._button = None
        self._started = False

    @property
    def rotary_queue(self) -> Queue:
        return self._rotary_queue

    @property
    def button_queue(self) -> Queue:
        return self._button_queue

    def start(self) -> None:
        if self._started:
            return
        try:
            if self._rotary_factory is not None and self._rotary is None:
                self._rotary = self._rotary_factory(self._rotary_queue)
            if self._rotary is not None:
                self._start_rotary(self._rotary)
            if self._button_factory is not None and self._button is None:
                self._button = self._button_factory(self._button_queue)
            if self._button is not None:
                self._start_button(self._button)
            self._started = True
        except Exception:
            cleanup_errors: list[Exception] = []
            # Always clean up every acquired producer. A start() call may
            # have allocated resources before raising.
            cleanup_errors.extend(self._stop_button_collect_errors())
            cleanup_errors.extend(self._stop_rotary_collect_errors())
            self._started = False
            if cleanup_errors:
                for cleanup_error in cleanup_errors:
                    logger.exception(
                        "Input cleanup after start failure failed: %s",
                        cleanup_error,
                    )
            raise

    def stop(self) -> None:
        errors: list[Exception] = []
        errors.extend(self._stop_button_collect_errors())
        errors.extend(self._stop_rotary_collect_errors())
        self._started = False
        if errors:
            raise RuntimeError(
                "Input cleanup failed: "
                + ", ".join(f"{type(error).__name__}: {error}" for error in errors)
            )

    def _stop_rotary_collect_errors(self) -> list[Exception]:
        errors: list[Exception] = []
        if self._rotary is not None:
            try:
                self._stop_rotary(self._rotary)
            except Exception as error:
                errors.append(error)
            self._rotary = None
        return errors

    def _stop_button_collect_errors(self) -> list[Exception]:
        errors: list[Exception] = []
        if self._button is not None:
            try:
                self._stop_button(self._button)
            except Exception as error:
                errors.append(error)
            self._button = None
        return errors

    @staticmethod
    def _start_rotary(rotary: object) -> None:
        if not hasattr(rotary, "start"):
            raise TypeError("Rotary producer must provide start().")
        rotary.start()

    @staticmethod
    def _start_button(button: object) -> None:
        if not hasattr(button, "start"):
            raise TypeError("Button producer must provide start().")
        button.start()

    @staticmethod
    def _stop_button(button: object) -> None:
        worker = getattr(button, "buttonWorker", None)
        if worker is not None and hasattr(worker, "stop"):
            worker.stop()
            running = getattr(worker, "is_running", 0)
            if running:
                raise RuntimeError("Button worker thread is still running after stop.")
            return
        if not hasattr(button, "stop"):
            raise TypeError("Button producer must provide stop().")
        button.stop()

    @staticmethod
    def _stop_rotary(rotary: object) -> None:
        # The current Tools RotarySwitch.stop() calls a missing FSM attribute.
        # Stop the FSM worker directly to avoid that compatibility bug.
        fsm = getattr(rotary, "fsm", None)
        if fsm is not None and hasattr(fsm, "stop"):
            fsm.stop()
            worker = getattr(fsm, "RotarySwitchWorker", None)
            if worker is None:
                raise RuntimeError("Rotary FSM has no worker handle after stop.")
            running = getattr(worker, "is_running", 0)
            if running:
                raise RuntimeError("Rotary worker thread is still running after stop.")
            return
        if not hasattr(rotary, "stop"):
            raise TypeError("Rotary producer must provide stop().")
        rotary.stop()

    def poll_events(self) -> list[AppEvent]:
        events: list[AppEvent] = []
        while True:
            try:
                rotary_payload = self._rotary_queue.get_nowait()
            except Empty:
                break
            if rotary_payload in (1, -1):
                events.append(AppEvent("rotate", int(rotary_payload)))
        while True:
            try:
                button_payload = self._button_queue.get_nowait()
            except Empty:
                break
            event = self._map_button_payload(button_payload)
            if event is not None:
                events.append(event)
        return events

    @staticmethod
    def _map_button_payload(payload: object) -> AppEvent | None:
        if (
            not isinstance(payload, tuple)
            or len(payload) < 2
            or not isinstance(payload[1], int)
        ):
            return None
        activity = payload[1]
        if activity == BUTTON_CLICK:
            return AppEvent("click")
        if activity == BUTTON_DOUBLE_CLICK:
            return AppEvent("double_click")
        if activity == BUTTON_LONG_CLICK:
            return AppEvent("long_click")
        if activity == BUTTON_EXTRA_LONG_CLICK:
            return AppEvent("extra_long_click")
        return None


class SimulatedOutputWriter:
    """Simulation output sink used by startup and tests."""

    def __init__(self) -> None:
        self.last_written: dict[str, int] = {}

    def __call__(self, levels: dict[str, int]) -> None:
        self.last_written = dict(levels)


class SensorSettings:
    """Shared saved values. Successful writes are ordered by this service.

    A persistence callback runs under the lock and must not call this service.
    A failed callback leaves the previously committed configuration available.
    """

    def __init__(
        self,
        config: AppConfig,
        persist: Callable[[str, str, object], None] | None = None,
        persist_room_name: Callable[[str], None] | None = None,
    ) -> None:
        self._room_name = config.room_name
        self._sensors = {
            sensor_id: _normalize_sensor_config(sensor_cfg)
            for sensor_id, sensor_cfg in config.sensors.items()
        }
        self._setup_code_enabled = config.setup_code_enabled
        self._setup_code = config.setup_code
        self._ignored_sensor_outputs = dict(config.ignored_sensor_outputs)
        self._setpoint_confirmed = dict(config.setpoint_confirmed)
        self._persist = persist
        self._persist_room_name = persist_room_name
        self._lock = Lock()

    def snapshot(self) -> AppConfig:
        with self._lock:
            return AppConfig(
                self._room_name,
                self._sensors.copy(),
                setup_code_enabled=self._setup_code_enabled,
                setup_code=self._setup_code,
                ignored_sensor_outputs=self._ignored_sensor_outputs.copy(),
                setpoint_confirmed=self._setpoint_confirmed.copy(),
            )

    def get(self, sensor_id: str) -> SensorConfig:
        with self._lock:
            return self._sensors[sensor_id]

    def save_room_name(self, room_name: str) -> str:
        normalized = room_name.strip()
        if not normalized:
            raise ValueError("Room name must not be empty.")
        with self._lock:
            if self._persist_room_name is not None:
                self._persist_room_name(normalized)
            self._room_name = normalized
            return normalized

    def save(self, sensor_id: str, field: str, value: object) -> float | str:
        with self._lock:
            config = self._sensors[sensor_id]
            if field == FIELD_SETPOINT:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError("The setting must be a finite number.")
                minimum, maximum = config.setpoint_min, config.setpoint_max
                attribute = "threshold"
                committed = _normalize_setpoint_candidate(value, minimum, maximum)
            elif field == FIELD_HYSTERESIS:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError("The setting must be a finite number.")
                minimum, maximum = config.hysteresis_min, config.hysteresis_max
                attribute = "hysteresis"
                committed = _step_with_bounds(value, 0, minimum, maximum)
            elif field == FIELD_PROTECTION:
                attribute = "protection"
                committed = _normalize_protection(value)
            else:
                raise ValueError(f"Unknown settings field: {field!r}")
            updated = replace(config, **{attribute: committed})
            if self._persist is not None:
                self._persist(sensor_id, field, committed)
            if field == FIELD_SETPOINT:
                self._setpoint_confirmed[sensor_id] = True
            self._sensors[sensor_id] = updated
            return committed

    def rename_sensor(self, sensor_id: str, name: str) -> None:
        with self._lock:
            updated = replace(self._sensors[sensor_id], name=name)
            if self._persist is not None:
                self._persist(sensor_id, FIELD_SENSOR_CONFIG, {"name": name})
            self._sensors[sensor_id] = updated

    def save_public_setpoint(self, sensor_id: str, value: float) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("The setting must be a finite number.")
        with self._lock:
            config = self._sensors[sensor_id]
            if _normalize_protection(config.protection) != PROTECTION_PUBLIC:
                return None
            committed = _normalize_setpoint_candidate(value, config.setpoint_min, config.setpoint_max)
            updated = replace(config, threshold=committed)
            if self._persist is not None:
                self._persist(sensor_id, FIELD_SETPOINT, committed)
            self._setpoint_confirmed[sensor_id] = True
            self._sensors[sensor_id] = updated
            return committed

    def is_setpoint_confirmed(self, sensor_id: str) -> bool:
        with self._lock:
            config = self._sensors.get(sensor_id)
            if config is None:
                return False
            return self._is_setpoint_confirmed_unlocked(sensor_id, config)

    def _is_setpoint_confirmed_unlocked(self, sensor_id: str, config: SensorConfig) -> bool:
        explicit = self._setpoint_confirmed.get(sensor_id)
        if explicit is False:
            return False
        try:
            lower, upper = _setpoint_selectable_bounds(config.setpoint_min, config.setpoint_max)
        except ValueError:
            return False
        normalized = _normalize_setpoint_candidate(config.threshold, config.setpoint_min, config.setpoint_max)
        grid_valid = abs(config.threshold - normalized) <= 1e-9
        in_range = (config.threshold >= lower - 1e-9) and (config.threshold <= upper + 1e-9)
        if explicit is True:
            return grid_valid and in_range
        return grid_valid and in_range

    def save_limits(
        self,
        sensor_id: str,
        *,
        setpoint_min: float,
        setpoint_max: float,
        hysteresis_min: float,
        hysteresis_max: float,
        require_setpoint_reconfirmation: bool,
    ) -> SensorConfig:
        values = (setpoint_min, setpoint_max, hysteresis_min, hysteresis_max)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values):
            raise ValueError("Limits must be finite numbers.")
        if setpoint_min > setpoint_max:
            raise ValueError("Setpoint min must not be greater than setpoint max.")
        if hysteresis_min > hysteresis_max:
            raise ValueError("Hyst. min must not be greater than hyst. max.")
        if hysteresis_min < HYSTERESIS_LIMIT_MIN:
            raise ValueError(f"Hyst. min must be at least {HYSTERESIS_LIMIT_MIN} C.")
        _setpoint_selectable_bounds(setpoint_min, setpoint_max)
        with self._lock:
            config = self._sensors[sensor_id]
            updated = replace(
                config,
                setpoint_min=float(setpoint_min),
                setpoint_max=float(setpoint_max),
                hysteresis_min=float(hysteresis_min),
                hysteresis_max=float(hysteresis_max),
                threshold=_normalize_setpoint_candidate(config.threshold, float(setpoint_min), float(setpoint_max)),
                hysteresis=_clamp(config.hysteresis, float(hysteresis_min), float(hysteresis_max)),
            )
            threshold_changed = abs(updated.threshold - config.threshold) > 1e-9
            if require_setpoint_reconfirmation and threshold_changed:
                confirmed = False
            else:
                confirmed = self._is_setpoint_confirmed_unlocked(sensor_id, updated)
            if self._persist is not None:
                self._persist(
                    sensor_id,
                    FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED,
                    {
                        "sensor": _sensor_to_persisted_dict(updated),
                        "setpoint_confirmed": bool(confirmed),
                    },
                )
            self._sensors[sensor_id] = updated
            self._setpoint_confirmed[sensor_id] = bool(confirmed)
            return updated

    def ensure_sensor(
        self,
        sensor_config: SensorConfig,
        *,
        setpoint_confirmed: bool | None,
    ) -> SensorConfig:
        normalized = _normalize_sensor_config(sensor_config)
        with self._lock:
            if self._persist is not None:
                if setpoint_confirmed is not None:
                    self._persist(
                        normalized.sensor_id,
                        FIELD_SENSOR_CONFIG_AND_SETPOINT_CONFIRMED,
                        {
                            "sensor": _sensor_to_persisted_dict(normalized),
                            "setpoint_confirmed": bool(setpoint_confirmed),
                        },
                    )
                else:
                    self._persist(
                        normalized.sensor_id,
                        FIELD_SENSOR_CONFIG,
                        _sensor_to_persisted_dict(normalized),
                    )
            self._sensors[normalized.sensor_id] = normalized
            if setpoint_confirmed is not None:
                self._setpoint_confirmed[normalized.sensor_id] = bool(setpoint_confirmed)
            return normalized


class TempCtrlApp:
    """Run startup FSM and handle the first display/input mode."""

    def __init__(
        self,
        *,
        display: Display,
        input_adapter: QueueInputAdapter,
        discover_sensor_ids: Callable[[], list[str]],
        load_config: Callable[[], AppConfig] | None = None,
        read_initial_values: Callable[[list[str]], dict[str, float | None]],
        apply_output_levels: Callable[[dict[str, int]], None],
        load_hardware_config: Callable[[], HardwareConfig] | None = None,
        read_setup_sensor_value: Callable[[str], float | None] | None = None,
        save_sensor_config_value: Callable[[str, str, object], None] | None = None,
        save_room_name: Callable[[str], None] | None = None,
        editor_small_font: Font | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.display = display
        self.input_adapter = input_adapter
        self.discover_sensor_ids = discover_sensor_ids
        if load_config is None:
            store = DeviceSettingsStore()
            load_config = store.load_config
            save_sensor_config_value = store.update_sensor_value
            save_room_name = store.update_room_name
        self.load_config = load_config
        self.read_initial_values = read_initial_values
        self.apply_output_levels = apply_output_levels
        self._read_setup_sensor_value = (
            read_setup_sensor_value
            if read_setup_sensor_value is not None
            else lambda sensor_id: self.read_initial_values([sensor_id]).get(sensor_id)
        )
        self._load_hardware_config = (
            load_hardware_config
            if load_hardware_config is not None
            else lambda: load_hardware_config_from_file()
        )
        self._persist_sensor_value = save_sensor_config_value
        self._persist_room_name = save_room_name
        self.settings: SensorSettings | None = None
        self.clock = clock if clock is not None else datetime.now
        self.screen = SCREEN_DISPLAY_ERROR
        self.failure_reason: str | None = None
        self._sensors: list[SensorRuntime] = []
        self._room_name = ""
        self._selected_index = 0
        self._running = False
        self._last_clock_label = ""
        self._edit_active_field: str = FIELD_SETPOINT
        self._editor_context: str = "public"
        self._edit_sensor_index: int | None = None
        self._setpoint_draft = 0.0
        self._hysteresis_draft = 0.0
        self._setpoint_confirmation_pending = False
        self._active_footer_editor: FooterTextEditor | None = None
        self._active_dialog: ModalMessageDialog | None = None
        self._footer_editor_result: str | None = None
        self._dialog_result: str | None = None
        self._setup_phase: str | None = None
        self._setup_prompt: str = ""
        self._setup_warning_reasons: list[str] = []
        self._startup_discovered_ids: list[str] = []
        self._setup_requires_code: bool = True
        self._setup_code: str = "1234"
        self._setup_error_after_dialog: str | None = None
        self._hardware_config: HardwareConfig | None = None
        self._output_assignment_rules: OutputAssignmentRules | None = None
        self._setup_sensor_entries: list[SetupSensorEntry] = []
        self._setup_sensor_index: int = 0
        self._setup_sensor_action_index: int | None = None
        self._setup_sensor_temps: dict[str, float | None] = {}
        self._setup_sensor_name_drafts: dict[str, str] = {}
        self._setup_sensor_config_drafts: dict[str, SensorConfig] = {}
        self._setup_new_sensor_drafts: dict[str, SetupSensorDraft] = {}
        self._setup_name_edit_sensor_id: str | None = None
        self._setup_name_edit_return_to_setpoint = False
        self._setup_new_sensor_target_id: str | None = None
        self._setup_output_choices: tuple[OutputChoice, ...] = ()
        self._setup_output_choice_index: int = 0
        self._setup_mode_choice_index: int = 0
        self._setup_protection_choice_index: int = 0
        self._setup_limits_sensor_id: str | None = None
        self._setup_limits_step_index: int = 0
        self._setup_limits_new_sensor_flow: bool = False
        self._error_retry_action: Callable[[], None] | None = None
        self._error_cancel_action: Callable[[], None] | None = None
        self._setup_measurement_worker: SetupSensorMeasurementWorker | None = None
        self._setup_measurement_last_request_monotonic: float = 0.0
        self._setup_preferred_sensor_id: str | None = None
        self._startup_pending_setpoint_sensor_id: str | None = None
        self._basic_focus_footer = False
        self._basic_origin_sensor_id: str | None = None
        self._room_name_charset = (
            " ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_/"
        )
        self._editor_small_font: Font = (
            editor_small_font
            if editor_small_font is not None
            else self.display.region("header").default_font
        )

    @property
    def selected_sensor(self) -> SensorRuntime | None:
        if not self._sensors:
            return None
        return self._sensors[self._selected_index]

    @property
    def sensors(self) -> tuple[SensorRuntime, ...]:
        return tuple(self._sensors)

    def _selected_setup_sensor_entry(self) -> SetupSensorEntry | None:
        if not self._setup_sensor_entries:
            return None
        return self._setup_sensor_entries[self._setup_sensor_index]

    def setup_output_choices(self) -> tuple[OutputChoice, ...]:
        if self._output_assignment_rules is None:
            return ()
        return self._output_assignment_rules.ordered_choices()

    def setup_available_outputs_for_sensor(
        self,
        sensor_id: str,
        *,
        saved_assignments: dict[str, str] | None = None,
        ignored_assignments: dict[str, str] | None = None,
    ) -> tuple[OutputChoice, ...]:
        if self._output_assignment_rules is None:
            raise RuntimeError("Hardware outputs are not initialized.")
        saved_assignments, ignored_assignments = self._resolve_setup_assignment_defaults(
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )
        return self._output_assignment_rules.available_choices_for_sensor(
            sensor_id,
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )

    def setup_visible_output_labels_for_sensor(
        self,
        sensor_id: str,
        *,
        saved_assignments: dict[str, str] | None = None,
        ignored_assignments: dict[str, str] | None = None,
    ) -> tuple[str, ...]:
        if self._output_assignment_rules is None:
            raise RuntimeError("Hardware outputs are not initialized.")
        saved_assignments, ignored_assignments = self._resolve_setup_assignment_defaults(
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )
        return self._output_assignment_rules.visible_choices_for_sensor(
            sensor_id,
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )

    def setup_assign_output(
        self,
        sensor_id: str,
        output_id: str,
        *,
        saved_assignments: dict[str, str] | None = None,
        ignored_assignments: dict[str, str] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        return self.setup_assign_output_drafts(
            sensor_id,
            output_id,
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )

    def setup_assign_output_drafts(
        self,
        sensor_id: str,
        output_id: str,
        *,
        saved_assignments: dict[str, str] | None = None,
        ignored_assignments: dict[str, str] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        if self._output_assignment_rules is None:
            raise RuntimeError("Hardware outputs are not initialized.")
        resolved_saved, resolved_ignored = self._resolve_setup_assignment_defaults(
            saved_assignments=saved_assignments,
            ignored_assignments=ignored_assignments,
        )
        updated_saved = dict(resolved_saved)
        updated_ignored = dict(resolved_ignored)
        if sensor_id in resolved_ignored and sensor_id not in resolved_saved:
            updated_ignored[sensor_id] = output_id
        else:
            updated_saved[sensor_id] = output_id
        self._output_assignment_rules.validate_reservations(
            updated_saved,
            ignored_assignments=updated_ignored,
        )
        return updated_saved, updated_ignored

    def setup_delete_assignment(self, sensor_id: str, *, saved_assignments: dict[str, str]) -> dict[str, str]:
        if self._output_assignment_rules is None:
            raise RuntimeError("Hardware outputs are not initialized.")
        return self._output_assignment_rules.delete_assignment(sensor_id, saved_assignments=saved_assignments)

    def _resolve_setup_assignment_defaults(
        self,
        *,
        saved_assignments: dict[str, str] | None,
        ignored_assignments: dict[str, str] | None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        resolved_saved = saved_assignments
        resolved_ignored = ignored_assignments
        if resolved_saved is None or resolved_ignored is None:
            if self.settings is None:
                raise RuntimeError("Setup state not initialized.")
            snapshot = self.settings.snapshot()
            if resolved_saved is None:
                resolved_saved = {
                    existing_sensor_id: sensor_cfg.output_id
                    for existing_sensor_id, sensor_cfg in snapshot.sensors.items()
                }
            if resolved_ignored is None:
                resolved_ignored = dict(snapshot.ignored_sensor_outputs)
        return dict(resolved_saved), dict(resolved_ignored)

    def run_startup(self) -> str:
        self.failure_reason = None
        try:
            discovered_ids = self.discover_sensor_ids()
            if self.settings is None:
                self.settings = SensorSettings(
                    self.load_config(),
                    self._persist_sensor_value,
                    self._persist_room_name,
                )
            settings = self.settings
            config = settings.snapshot()
        except Exception as error:
            self._show_display_error(str(error))
            return self.screen

        try:
            setup_code_enabled, setup_code = _validate_setup_access_settings(config)
        except Exception as error:
            self._show_display_error(str(error))
            return self.screen
        self._setup_requires_code = setup_code_enabled
        self._setup_code = setup_code
        self._startup_discovered_ids = list(discovered_ids)
        try:
            hardware_config = self._load_hardware_config()
            assignment_rules = OutputAssignmentRules(hardware_config)
            saved_assignments = {
                sensor_id: sensor_cfg.output_id
                for sensor_id, sensor_cfg in config.sensors.items()
            }
            assignment_rules.validate_reservations(
                saved_assignments,
                ignored_assignments=config.ignored_sensor_outputs,
            )
        except ValueError as error:
            self._show_display_error(str(error))
            return self.screen
        self._hardware_config = hardware_config
        self._output_assignment_rules = assignment_rules

        ignored_sensor_ids = set(config.ignored_sensor_outputs)
        active_discovered_ids = [
            sensor_id
            for sensor_id in discovered_ids
            if sensor_id not in ignored_sensor_ids
        ]
        active_discovered_set = set(active_discovered_ids)
        active_saved_set = {
            sensor_id
            for sensor_id in config.sensors
            if sensor_id not in ignored_sensor_ids
        }
        try:
            room_name = _normalize_room_name_for_startup(config.room_name)
        except ValueError as error:
            self._show_display_error(str(error))
            return self.screen
        no_sensors = not discovered_ids
        no_active_sensors = bool(discovered_ids) and not active_discovered_ids
        ids_mismatch = active_discovered_set != active_saved_set
        room_name_missing = not room_name
        pending_confirmation_ids = [
            sensor_id
            for sensor_id in active_discovered_ids
            if sensor_id in config.sensors and not settings.is_setpoint_confirmed(sensor_id)
        ]
        setpoint_unconfirmed = bool(pending_confirmation_ids)
        reasons: list[str] = []
        if no_sensors:
            reasons.append("no_sensors")
        if no_active_sensors:
            reasons.append("no_active_sensors")
        if ids_mismatch:
            reasons.append("ids_mismatch")
        if room_name_missing:
            reasons.append("room_name_missing")
        if setpoint_unconfirmed:
            reasons.append("setpoint_unconfirmed")
        if reasons:
            self._startup_pending_setpoint_sensor_id = pending_confirmation_ids[0] if pending_confirmation_ids else None
            self._begin_setup_startup_flow(
                reasons,
                _startup_warning_message(
                    no_sensors=no_sensors,
                    no_active_sensors=no_active_sensors,
                    ids_mismatch=ids_mismatch,
                    room_name_missing=room_name_missing,
                    setpoint_unconfirmed=setpoint_unconfirmed,
                ),
            )
            return self.screen
        self._startup_pending_setpoint_sensor_id = None

        try:
            measured_values = self.read_initial_values(active_discovered_ids)
            runtime: list[SensorRuntime] = []
            output_levels: dict[str, int] = {}
            for sensor_id in active_discovered_ids:
                sensor_cfg = config.sensors[sensor_id]
                temperature = measured_values.get(sensor_id)
                if temperature is None:
                    raise RuntimeError(f"No valid startup reading for sensor '{sensor_id}'.")
                if (
                    isinstance(temperature, bool)
                    or not isinstance(temperature, (int, float))
                    or not math.isfinite(temperature)
                ):
                    raise RuntimeError(f"Invalid startup reading for sensor '{sensor_id}': {temperature!r}")
                rounded_temperature = _round_temperature_tenths(float(temperature))
                level = initial_output_level(
                    mode=sensor_cfg.mode,
                    threshold=sensor_cfg.threshold,
                    hysteresis=sensor_cfg.hysteresis,
                    temperature=rounded_temperature,
                )
                output_levels[sensor_cfg.output_id] = level
                runtime.append(
                    SensorRuntime(
                        sensor_id=sensor_id,
                        settings=settings,
                        temperature=rounded_temperature,
                        output_level=level,
                    )
                )
            self.apply_output_levels(output_levels)
        except Exception as error:
            self._show_display_error(str(error))
            return self.screen

        self._room_name = room_name
        self._sensors = runtime
        self._selected_index = 0
        self.screen = SCREEN_DEFAULT
        self.render()
        return self.screen

    def start(self) -> str:
        screen = self.run_startup()
        try:
            self.input_adapter.start()
            self._running = True
        except Exception as startup_error:
            cleanup_errors = self._cleanup_components()
            self._running = False
            for cleanup_error in cleanup_errors:
                logger.exception(
                    "Cleanup failure after startup error: %s",
                    cleanup_error,
                )
            raise startup_error
        return screen

    def run(self, *, runtime_seconds: float | None = None, poll_interval: float = 0.05) -> str:
        deadline = None if runtime_seconds is None else time.monotonic() + runtime_seconds
        runtime_error: Exception | None = None
        try:
            self.start()
            while self._running:
                for event in self.input_adapter.poll_events():
                    self.handle_event(event)
                self._service_setup_sensor_measurements()
                if self.screen == SCREEN_DEFAULT:
                    self._refresh_clock_if_needed()
                if hasattr(self.display._backend, "is_closed") and self.display._backend.is_closed:  # noqa: SLF001
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    break
                time.sleep(poll_interval)
        except Exception as error:
            runtime_error = error
        finally:
            try:
                self.shutdown()
            except Exception as cleanup_error:
                logger.exception("Cleanup during shutdown failed: %s", cleanup_error)
                if runtime_error is None:
                    raise
        if runtime_error is not None:
            raise runtime_error
        return self.screen

    def shutdown(self) -> None:
        self._running = False
        cleanup_errors = self._cleanup_components()
        if cleanup_errors:
            raise RuntimeError(
                "Shutdown cleanup failed: "
                + ", ".join(f"{type(error).__name__}: {error}" for error in cleanup_errors)
            )

    def _cleanup_components(self) -> list[Exception]:
        cleanup_errors: list[Exception] = []
        if self._setup_measurement_worker is not None:
            try:
                self._setup_measurement_worker.stop()
            except Exception as error:
                cleanup_errors.append(error)
            self._setup_measurement_worker = None
        try:
            self.input_adapter.stop()
        except Exception as error:
            cleanup_errors.append(error)
        try:
            self._close_display()
        except Exception as error:
            cleanup_errors.append(error)
        return cleanup_errors

    def handle_event(self, event: AppEvent) -> None:
        # Only the Default Screen assigns a separate action to an extra-long press.
        if event.name == "extra_long_click" and self.screen != SCREEN_DEFAULT:
            event = AppEvent("long_click")
        if self._active_dialog is not None:
            dialog_result = self._active_dialog.handle_event(event)
            if dialog_result.selected_action_id is not None:
                self._dialog_result = dialog_result.selected_action_id
                self._handle_dialog_selection(dialog_result.selected_action_id)
            if dialog_result.consumed:
                self.render()
                return
        if self._active_footer_editor is not None and event.name in {
            "rotate",
            "click",
            "double_click",
            "long_click",
        }:
            footer_result = self._active_footer_editor.handle_event(event)
            if footer_result is not None:
                self._footer_editor_result = footer_result
                self._handle_footer_submit(footer_result)
            self.render()
            return
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensors_empty":
            if event.name == "click":
                self._retry_setup_sensor_discovery()
                self.render()
            return
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensors":
            if event.name == "rotate" and event.payload in (1, -1):
                self._handle_setup_sensor_rotate(int(event.payload))
                self.render()
                return
            if event.name == "click":
                self._handle_setup_sensor_click()
                self.render()
                return
            if event.name == "long_click":
                if self._setup_sensor_action_index is not None:
                    self._setup_sensor_action_index = None
                    self.render()
                    return
                self._attempt_complete_setup_from_browser()
                self.render()
                return
            return
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensor_output_select":
            self._handle_setup_output_select_event(event)
            return
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensor_mode_select":
            self._handle_setup_mode_select_event(event)
            return
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensor_protection_select":
            self._handle_setup_protection_select_event(event)
            return
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensor_limits_edit":
            self._handle_setup_limits_edit_event(event)
            return
        if self.screen == SCREEN_DEFAULT:
            if event.name == "rotate" and event.payload in (1, -1):
                self._cycle_sensor(event.payload)
                self.render()
                return
            if event.name == "long_click":
                self._enter_public_editor()
                return
            if event.name == "extra_long_click":
                self._open_basic_settings()
                return
            return
        if self.screen == SCREEN_BASIC_SETTINGS:
            self._handle_basic_settings_event(event)
            return
        if self.screen == SCREEN_SETUP_ACCESS and self._setup_phase == "warning":
            return
        if self.screen == SCREEN_SETUP_ACCESS and self._setup_phase == "code_error":
            return
        if self.screen == SCREEN_SETUP_ACCESS and self._setup_phase == "room_save_error":
            return
        if self.screen == SCREEN_SETPOINT:
            self._handle_editor_event(event)
            return

    def render(self) -> None:
        if self.screen == SCREEN_DEFAULT:
            self._render_default_screen()
        elif self.screen == SCREEN_SETPOINT:
            self._render_editor_screen()
        elif self.screen == SCREEN_DISPLAY_ERROR:
            self._render_display_error()
        elif self.screen == SCREEN_BASIC_SETTINGS:
            self._render_basic_settings_screen()
        elif self.screen in {SCREEN_SETUP_SENSORS, SCREEN_SETUP_ACCESS}:
            if self._setup_phase in {"code_entry", "room_name_entry", "basic_code_entry"}:
                self._render_setup_entry_screen()
            elif self._setup_phase == "setup_sensors_empty":
                self._render_setup_sensors_empty_screen()
            elif self._setup_phase == "setup_sensors":
                self._render_setup_sensors_browser_screen()
            elif self._setup_phase == "setup_sensor_name_edit":
                self._render_setup_sensor_name_editor_screen()
            elif self._setup_phase in {
                "setup_sensor_output_select",
                "setup_sensor_mode_select",
                "setup_sensor_protection_select",
            }:
                self._render_setup_new_sensor_choice_screen()
            elif self._setup_phase == "setup_sensor_limits_edit":
                self._render_setup_limits_editor_screen()
            elif self._setup_phase == "setup_sensor_edit":
                self._render_editor_screen()
            else:
                self._render_not_implemented(self.screen)
        if self._active_footer_editor is not None:
            self._active_footer_editor.render(self.display.region("footer"))
        if self._active_dialog is not None:
            self._active_dialog.render(self.display)
        self.display.update()

    def show_footer_editor(self, editor: FooterTextEditor) -> None:
        self._active_footer_editor = editor
        self._footer_editor_result = None
        self.render()

    def close_footer_editor(self) -> None:
        self._active_footer_editor = None
        self.render()

    def take_footer_editor_result(self) -> str | None:
        result = self._footer_editor_result
        self._footer_editor_result = None
        return result

    def show_modal_dialog(self, dialog: ModalMessageDialog) -> None:
        self._active_dialog = dialog
        self._dialog_result = None
        self.render()

    def close_modal_dialog(self) -> None:
        self._active_dialog = None
        self.render()

    def take_dialog_result(self) -> str | None:
        result = self._dialog_result
        self._dialog_result = None
        return result

    def _refresh_clock_if_needed(self) -> None:
        now = self.clock()
        clock_label = now.strftime("%H:%M")
        if clock_label == self._last_clock_label:
            return
        self.render()

    def _begin_setup_startup_flow(self, reasons: list[str], warning_message: str) -> None:
        self._setup_warning_reasons = list(reasons)
        self._setup_phase = "warning"
        self._setup_prompt = "Acknowledge startup warning."
        self.screen = SCREEN_SETUP_ACCESS
        self.show_modal_dialog(
            ModalMessageDialog.ok(
                category="Warning",
                message=warning_message,
            )
        )

    def _handle_dialog_selection(self, selected_action_id: str) -> None:
        if self._setup_phase == "warning":
            self._active_dialog = None
            self._after_startup_warning_ack()
            return
        if self._setup_phase == "code_error":
            self._active_dialog = None
            self._dialog_result = None
            self._open_setup_code_entry(reset=True, show_hint=False)
            return
        if self._setup_phase == "room_save_error":
            self._active_dialog = None
            self._dialog_result = None
            self._setup_phase = "room_name_entry"
            self._setup_prompt = "Saving failed.\nLong-click to retry."
            return
        if selected_action_id == "retry":
            retry_action = self._error_retry_action
            self._active_dialog = None
            self._error_retry_action = None
            self._error_cancel_action = None
            if retry_action is not None:
                retry_action()
            return
        if selected_action_id == "cancel":
            cancel_action = self._error_cancel_action
            self._active_dialog = None
            self._error_retry_action = None
            self._error_cancel_action = None
            if cancel_action is not None:
                cancel_action()
            return
        self._active_dialog = None
        self._error_retry_action = None
        self._error_cancel_action = None

    def _show_retry_cancel_error(
        self,
        *,
        message: str,
        retry_action: Callable[[], None],
        cancel_action: Callable[[], None] | None = None,
    ) -> None:
        self._error_retry_action = retry_action
        self._error_cancel_action = cancel_action
        self.show_modal_dialog(
            ModalMessageDialog(
                category="Error",
                message=message,
                actions=(
                    DialogAction(action_id="retry", label="Retry"),
                    DialogAction(action_id="cancel", label="Cancel"),
                ),
                initial_action_id="retry",
            )
        )

    def _after_startup_warning_ack(self) -> None:
        config = self.settings.snapshot() if self.settings is not None else None
        if config is None:
            room_name = ""
        else:
            try:
                room_name = _normalize_room_name_for_startup(config.room_name)
            except ValueError as error:
                self._show_display_error(str(error))
                return
        if self._setup_requires_code:
            self._open_setup_code_entry(reset=True, show_hint=True)
            return
        self._continue_after_code_bypass(room_name)

    def _open_setup_code_entry(self, *, reset: bool, show_hint: bool) -> None:
        if reset or self._active_footer_editor is None:
            self._active_footer_editor = FooterTextEditor(
                initial_text="",
                allowed_characters="0123456789",
                max_characters=4,
            )
        self._setup_phase = "code_entry"
        self.screen = SCREEN_SETUP_ACCESS
        self._setup_prompt = "Enter setup code"
        if show_hint:
            self._setup_prompt = "Enter setup code\n4 digits required."

    def _continue_after_code_bypass(self, room_name: str) -> None:
        if room_name:
            self._open_setup_sensors_from_discovery(preferred_sensor_id=self._startup_pending_setpoint_sensor_id)
            return
        self._open_room_name_entry()

    def _open_setup_sensors_from_discovery(self, *, preferred_sensor_id: str | None = None) -> None:
        self.screen = SCREEN_SETUP_SENSORS
        self._active_footer_editor = None
        self._setup_preferred_sensor_id = preferred_sensor_id
        if self._startup_discovered_ids:
            self._setup_phase = "setup_sensors"
            self._initialize_setup_sensor_browser()
        else:
            self._setup_phase = "setup_sensors_empty"

    def _open_room_name_entry(self) -> None:
        self._setup_phase = "room_name_entry"
        self.screen = SCREEN_SETUP_ACCESS
        if self._active_footer_editor is None or self._active_footer_editor.max_characters != 15:
            self._active_footer_editor = FooterTextEditor(
                initial_text="",
                allowed_characters=self._room_name_charset,
                max_characters=15,
            )
        self._setup_prompt = "Enter room name"

    def _handle_footer_submit(self, accepted_text: str) -> None:
        if self._setup_phase == "code_entry":
            if len(accepted_text) < 4:
                self._setup_prompt = "Enter setup code\n4 digits required."
                return
            if accepted_text != self._setup_code:
                self._setup_phase = "code_error"
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Warning",
                        message="Incorrect code.",
                    )
                )
                return
            config = self.settings.snapshot() if self.settings is not None else None
            if config is None:
                room_name = ""
            else:
                try:
                    room_name = _normalize_room_name_for_startup(config.room_name)
                except ValueError as error:
                    self._show_display_error(str(error))
                    return
            self._continue_after_code_bypass(room_name)
            return
        if self._setup_phase == "room_name_entry":
            normalized = accepted_text.strip()
            if not normalized:
                self._setup_prompt = "Enter room name\nMust not be empty."
                return
            if self.settings is None:
                self._show_display_error("Setup is not initialized.")
                return
            try:
                saved_name = self.settings.save_room_name(normalized)
            except Exception:
                self._setup_phase = "room_save_error"
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Error",
                        message="Saving failed.\nPlease try again.",
                    )
                )
                return
            self._room_name = saved_name
            self._open_setup_sensors_from_discovery()
            return
        if self._setup_phase == "setup_sensor_name_edit":
            normalized = accepted_text.strip()
            if not normalized:
                self._setup_prompt = "Enter name\nMust not be empty."
                return
            sensor_id = self._setup_name_edit_sensor_id
            if sensor_id is None:
                self._show_display_error("Missing setup sensor.")
                return
            if self.settings is not None and sensor_id in self.settings.snapshot().sensors:
                try:
                    self.settings.rename_sensor(sensor_id, normalized)
                except OSError:
                    self._setup_prompt = "Save failed.\\nLong-click to retry."
                    return
            self._setup_sensor_name_drafts[sensor_id] = normalized
            self._apply_setup_name_drafts()
            self._active_footer_editor = None
            self._setup_name_edit_sensor_id = None
            self._setup_sensor_action_index = None
            if self._setup_name_edit_return_to_setpoint and sensor_id is not None:
                self._setup_name_edit_return_to_setpoint = False
                self._continue_new_sensor_setpoint_flow(sensor_id)
            else:
                self._setup_phase = "setup_sensors"
                self._request_setup_sensor_measurement(force=True)
            return

        if self._setup_phase == "basic_code_entry":
            if len(accepted_text) < 4:
                self._setup_prompt = "Enter setup code\n4 digits required."
                return
            if accepted_text != self._setup_code:
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Warning",
                        message="Incorrect code.",
                    )
                )
                return
            self._open_setup_sensors_from_discovery(preferred_sensor_id=self._basic_origin_sensor_id)
            return

    def _retry_setup_sensor_discovery(self) -> None:
        try:
            discovered_ids = self.discover_sensor_ids()
        except Exception as error:
            self._show_display_error(str(error))
            return
        self._startup_discovered_ids = list(discovered_ids)
        if discovered_ids:
            self._setup_phase = "setup_sensors"
            self._initialize_setup_sensor_browser()
            return
        self._setup_phase = "setup_sensors_empty"

    def _render_setup_entry_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        if self._setup_phase in {"code_entry", "basic_code_entry"}:
            header.draw_text(1, 0, "Setup Code", align="left")
        else:
            header.draw_text(1, 0, "Room Name", align="left")
        lines = wrap_text_lines_with_breaks(
            font_8,
            self._setup_prompt,
            max_width=main.width - 2,
            max_lines=6,
        )
        for line_index, line in enumerate(lines):
            main.draw_text(1, line_index * 8, line, font=font_8, align="left")

    def _render_setup_sensors_empty_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, SCREEN_SETUP_SENSORS, align="left")
        main_text = "No sensors"
        action_text = "Retry scan"
        if font_8.text_width(main_text) > main.width:
            raise RuntimeError("Setup sensors empty text does not fit display font.")
        if font_8.text_width(action_text) > footer.width:
            raise RuntimeError("Setup sensors action does not fit display font.")
        main.draw_text(main.width // 2, max(0, (main.height - font_8.height) // 2), main_text, font=font_8, align="center")
        fill_rect(footer, 0, 0, footer.width, min(8, footer.height), value=True)
        footer.draw_text(footer.width // 2, 0, action_text, font=font_8, align="center", invert=True)

    def _initialize_setup_sensor_browser(self) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        previous_sensor_id = self._setup_preferred_sensor_id
        selected_entry = self._selected_setup_sensor_entry()
        if selected_entry is not None:
            previous_sensor_id = selected_entry.sensor_id
        snapshot = self.settings.snapshot()
        entries = _build_setup_sensor_entries(
            discovered_ids=self._startup_discovered_ids,
            saved_sensors=snapshot.sensors,
            ignored_sensor_outputs=snapshot.ignored_sensor_outputs,
            hardware_config=self._hardware_config,
        )
        self._setup_sensor_entries = entries
        self._apply_setup_name_drafts()
        if not entries:
            self._setup_sensor_index = 0
        elif previous_sensor_id is None:
            self._setup_sensor_index = 0
        else:
            self._setup_sensor_index = next(
                (index for index, entry in enumerate(entries) if entry.sensor_id == previous_sensor_id),
                0,
            )
        self._setup_preferred_sensor_id = None
        self._setup_sensor_action_index = None
        self._setup_measurement_last_request_monotonic = 0.0
        if self._setup_measurement_worker is None:
            self._setup_measurement_worker = SetupSensorMeasurementWorker(self._read_setup_sensor_value)
            self._setup_measurement_worker.start()
        self._request_setup_sensor_measurement(force=True)

    def _apply_setup_name_drafts(self) -> None:
        if not self._setup_sensor_name_drafts:
            return
        updated_entries: list[SetupSensorEntry] = []
        for entry in self._setup_sensor_entries:
            draft_name = self._setup_sensor_name_drafts.get(entry.sensor_id)
            if draft_name is None:
                updated_entries.append(entry)
                continue
            updated_entries.append(replace(entry, name=draft_name))
        self._setup_sensor_entries = updated_entries

    def _render_setup_sensors_browser_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        total = len(self._setup_sensor_entries)
        position = 0 if total == 0 else self._setup_sensor_index + 1
        header.draw_text(1, 0, "S.Config", align="left")
        header.draw_text(127, 0, f"{position}/{total}", align="right")
        if total == 0:
            main.draw_text(1, 0, "No IDs", font=font_8, align="left")
            return
        entry = self._setup_sensor_entries[self._setup_sensor_index]
        protection_text = "-"
        if self.settings is not None:
            snapshot = self.settings.snapshot()
            sensor_cfg = snapshot.sensors.get(entry.sensor_id)
            if sensor_cfg is not None:
                protection_text = _normalize_protection(sensor_cfg.protection)
        id_lines = _split_sensor_id_lines(entry.sensor_id, font_8, main.width)
        while len(id_lines) < 2:
            id_lines.append("")
        name_text = _fit_text_for_width(font_8, entry.name or "-", main.width)
        temp_text = _fit_text_for_width(font_8, f"Temp: {_format_setup_temperature(self._setup_sensor_temps.get(entry.sensor_id))}", main.width)
        status_text = _fit_text_for_width(font_8, f"{_visible_status(entry.status)} {protection_text}", main.width)
        output_text = _fit_text_for_width(font_8, entry.output_label or "-", main.width)
        lines = [id_lines[0], id_lines[1], name_text, temp_text, status_text, output_text]
        for line_index, line in enumerate(lines):
            main.draw_text(1, line_index * 8, line, font=font_8, align="left")
        if self._setup_sensor_action_index is not None:
            actions = _visible_setup_actions_for_status(entry.status)
            label = actions[self._setup_sensor_action_index][1]
            if font_8.text_width(label) > footer.width:
                raise RuntimeError(f"Setup action '{label}' does not fit footer width.")
            fill_rect(footer, 0, 0, footer.width, min(8, footer.height), value=True)
            footer.draw_text(footer.width // 2, 0, label, font=font_8, align="center", invert=True)

    def _render_setup_sensor_name_editor_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, "S.Config", align="left")
        sensor_id = self._setup_name_edit_sensor_id
        lines: list[str] = []
        if sensor_id is not None:
            lines = _split_sensor_id_lines(sensor_id, font_8, main.width - 2)
        prompt_lines = wrap_text_lines_with_breaks(
            font_8,
            self._setup_prompt,
            max_width=main.width - 2,
            max_lines=2,
        )
        row = 0
        for line in prompt_lines:
            if row >= 6:
                break
            main.draw_text(1, row * 8, line, font=font_8, align="left")
            row += 1
        if row < 6:
            main.draw_text(1, row * 8, "ID:", font=font_8, align="left")
            row += 1
        for sensor_line in lines:
            if row >= 6:
                break
            main.draw_text(1, row * 8, sensor_line, font=font_8, align="left")
            row += 1

    def _render_setup_new_sensor_choice_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, "S.Config", align="left")
        sensor_id = self._setup_new_sensor_target_id or "-"
        prompt_lines = wrap_text_lines_with_breaks(
            font_8,
            self._setup_prompt,
            max_width=main.width - 2,
            max_lines=4,
        )
        for line_index, line in enumerate(prompt_lines):
            main.draw_text(1, line_index * 8, line, font=font_8, align="left")
        main.draw_text(1, 32, f"ID: {sensor_id}", font=font_8, align="left")
        choice = ""
        if self._setup_phase == "setup_sensor_output_select":
            if self._setup_output_choices:
                choice = self._setup_output_choices[self._setup_output_choice_index].display_label
            else:
                choice = NO_OUTPUT_AVAILABLE_LABEL
        elif self._setup_phase == "setup_sensor_mode_select":
            choice = (HEATING, COOLING)[self._setup_mode_choice_index]
        elif self._setup_phase == "setup_sensor_protection_select":
            choice = (PROTECTION_PROTECTED, PROTECTION_PUBLIC)[self._setup_protection_choice_index]
        main.draw_text(1, 40, _fit_text_for_width(font_8, choice, main.width), font=font_8, align="left")
        fill_rect(footer, 0, 0, footer.width, min(8, footer.height), value=True)
        footer.draw_text(footer.width // 2, 0, "Click: Select", font=font_8, align="center", invert=True)

    def _render_setup_limits_editor_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear(value=True)
        footer.clear()
        sensor_id = self._setup_limits_sensor_id
        if sensor_id is None:
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        label, attribute_name, _minimum, _maximum = self._limit_step_spec(self._setup_limits_step_index)
        value = getattr(draft, attribute_name)
        precision = 1
        text = _format_edit_value(value, precision)
        header.draw_text(1, 0, label, align="left")
        main_layout = _layout_field(
            region_width=main.width,
            region_height=main.height,
            font=main.default_font,
            candidate_texts=[text, "+125.0°", "-55.0°"],
            gap=2,
            preferred_x=None,
        )
        main.draw_text(
            main_layout.value_x,
            main_layout.value_y,
            text,
            font=main_layout.font,
            align="left",
            invert=True,
        )
        footer_text = self._limit_editor_footer_text(sensor_id)
        footer.draw_text(1, 0, _fit_text_for_width(footer.default_font, footer_text, footer.width), align="left")

    def _limit_editor_footer_text(self, sensor_id: str) -> str:
        if self.settings is None:
            return sensor_id
        snapshot = self.settings.snapshot()
        sensor = snapshot.sensors.get(sensor_id)
        if sensor is not None and sensor.name.strip():
            return sensor.name
        draft_name = self._setup_sensor_name_drafts.get(sensor_id)
        if draft_name:
            return draft_name
        return sensor_id

    def _limit_step_spec(self, step_index: int) -> tuple[str, str, float, float]:
        specs = (
            ("Setpoint min", "setpoint_min", SETPOINT_LIMIT_MIN, SETPOINT_LIMIT_MAX),
            ("Setpoint max", "setpoint_max", SETPOINT_LIMIT_MIN, SETPOINT_LIMIT_MAX),
            ("Hyst. min", "hysteresis_min", HYSTERESIS_LIMIT_MIN, HYSTERESIS_LIMIT_MAX),
            ("Hyst. max", "hysteresis_max", HYSTERESIS_LIMIT_MIN, HYSTERESIS_LIMIT_MAX),
        )
        return specs[max(0, min(step_index, len(specs) - 1))]

    def _handle_setup_limits_edit_event(self, event: AppEvent) -> None:
        sensor_id = self._setup_limits_sensor_id
        if sensor_id is None:
            self._show_display_error("Missing setup sensor.")
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        if event.name == "rotate" and event.payload in (1, -1):
            _label, attribute_name, minimum, maximum = self._limit_step_spec(self._setup_limits_step_index)
            previous = getattr(draft, attribute_name)
            stepped = _step_tenths_with_bounds(previous, int(event.payload), minimum, maximum)
            setattr(draft, attribute_name, stepped)
            self.render()
            return
        if event.name == "double_click":
            self._setup_limits_step_index = max(0, self._setup_limits_step_index - 1)
            self.render()
            return
        if event.name == "long_click":
            draft.paused_limit_step = self._setup_limits_step_index
            self._setup_phase = "setup_sensors"
            self._setup_sensor_action_index = None
            self.render()
            return
        if event.name != "click":
            return
        if not self._accept_limit_step(sensor_id):
            self.render()
            return
        if self._setup_limits_step_index < 3:
            self._setup_limits_step_index += 1
            self.render()
            return
        if self._setup_limits_new_sensor_flow:
            self._publish_new_sensor_from_draft(sensor_id)
        else:
            self._save_limits_for_existing_sensor(sensor_id)
        self.render()

    def _accept_limit_step(self, sensor_id: str) -> bool:
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        step = self._setup_limits_step_index
        if step >= 1:
            if draft.setpoint_min > draft.setpoint_max:
                self._setup_limits_step_index = 0
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Warning",
                        message="Setpoint min must not exceed setpoint max.",
                    )
                )
                return False
            try:
                _setpoint_selectable_bounds(draft.setpoint_min, draft.setpoint_max)
            except ValueError as error:
                self._setup_limits_step_index = 0
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Warning",
                        message=str(error),
                    )
                )
                return False
        if step >= 3:
            if draft.hysteresis_min < HYSTERESIS_LIMIT_MIN:
                self._setup_limits_step_index = 2
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Warning",
                        message=f"Hyst. min must be at least {HYSTERESIS_LIMIT_MIN} C.",
                    )
                )
                return False
            if draft.hysteresis_min > draft.hysteresis_max:
                self._setup_limits_step_index = 2
                self.show_modal_dialog(
                    ModalMessageDialog.ok(
                        category="Warning",
                        message="Hyst. min must not exceed hyst. max.",
                    )
                )
                return False
        return True

    def _handle_setup_output_select_event(self, event: AppEvent) -> None:
        if event.name == "rotate" and event.payload in (1, -1):
            if self._setup_output_choices:
                self._setup_output_choice_index = (
                    self._setup_output_choice_index + int(event.payload)
                ) % len(self._setup_output_choices)
            self.render()
            return
        if event.name == "long_click":
            self._return_to_setup_browser_from_choice()
            return
        if event.name != "click":
            return
        sensor_id = self._setup_new_sensor_target_id
        if sensor_id is None:
            self._show_display_error("Missing setup sensor.")
            return
        if not self._setup_output_choices:
            self._show_output_unavailable_dialog()
            return
        selected_output = self._setup_output_choices[self._setup_output_choice_index].output_id
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        draft.output_id = selected_output
        self._continue_new_sensor_setpoint_flow(sensor_id)

    def _handle_setup_mode_select_event(self, event: AppEvent) -> None:
        if event.name == "rotate" and event.payload in (1, -1):
            self._setup_mode_choice_index = (self._setup_mode_choice_index + int(event.payload)) % 2
            self.render()
            return
        if event.name == "long_click":
            self._return_to_setup_browser_from_choice()
            return
        if event.name != "click":
            return
        sensor_id = self._setup_new_sensor_target_id
        if sensor_id is None:
            self._show_display_error("Missing setup sensor.")
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        draft.mode = (HEATING, COOLING)[self._setup_mode_choice_index]
        self._continue_new_sensor_setpoint_flow(sensor_id)

    def _handle_setup_protection_select_event(self, event: AppEvent) -> None:
        if event.name == "rotate" and event.payload in (1, -1):
            self._setup_protection_choice_index = (self._setup_protection_choice_index + int(event.payload)) % 2
            self.render()
            return
        if event.name == "long_click":
            self._return_to_setup_browser_from_choice()
            return
        if event.name != "click":
            return
        sensor_id = self._setup_new_sensor_target_id
        if sensor_id is None:
            self._show_display_error("Missing setup sensor.")
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        draft.protection = (PROTECTION_PROTECTED, PROTECTION_PUBLIC)[self._setup_protection_choice_index]
        self._continue_new_sensor_setpoint_flow(sensor_id)

    def _return_to_setup_browser_from_choice(self) -> None:
        self._setup_phase = "setup_sensors"
        self._setup_new_sensor_target_id = None
        self._setup_sensor_action_index = None
        self.render()

    def _handle_setup_sensor_rotate(self, direction: int) -> None:
        if not self._setup_sensor_entries:
            return
        if self._setup_sensor_action_index is None:
            previous_index = self._setup_sensor_index
            self._setup_sensor_index = (self._setup_sensor_index + direction) % len(self._setup_sensor_entries)
            if self._setup_sensor_index != previous_index:
                self._request_setup_sensor_measurement(force=True)
            return
        entry = self._setup_sensor_entries[self._setup_sensor_index]
        actions = _visible_setup_actions_for_status(entry.status)
        self._setup_sensor_action_index = (self._setup_sensor_action_index + direction) % len(actions)

    def _handle_setup_sensor_click(self) -> None:
        if not self._setup_sensor_entries:
            return
        if self._setup_sensor_action_index is None:
            self._setup_sensor_action_index = 0
            return
        entry = self._setup_sensor_entries[self._setup_sensor_index]
        actions = _visible_setup_actions_for_status(entry.status)
        action_id, _action_label = actions[self._setup_sensor_action_index]
        if action_id == "keep":
            self._setup_sensor_action_index = None
            return
        if action_id in {"rename", "name"}:
            self._open_setup_sensor_name_editor(entry)
            return
        if action_id == "protection":
            self._toggle_setup_sensor_protection(entry.sensor_id)
            self._setup_sensor_action_index = None
            return
        if action_id == "limits":
            self._open_setup_limits_editor(entry.sensor_id, new_sensor_flow=False)
            return
        if action_id == "edit":
            self._enter_setup_editor(entry.sensor_id)
            return

    def _open_setup_sensor_name_editor(self, entry: SetupSensorEntry) -> None:
        self._setup_name_edit_return_to_setpoint = False
        if entry.status == "OK":
            initial_name = self._setup_sensor_name_drafts.get(entry.sensor_id, entry.name or "")
            self._setup_prompt = "Rename sensor"
        else:
            initial_name = self._setup_sensor_name_drafts.get(entry.sensor_id, "")
            self._setup_prompt = "Enter name"
        self._setup_name_edit_sensor_id = entry.sensor_id
        self._active_footer_editor = FooterTextEditor(
            initial_text=initial_name,
            allowed_characters=self._room_name_charset,
            max_characters=15,
        )
        self._setup_phase = "setup_sensor_name_edit"

    def _enter_setup_editor(self, sensor_id: str) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        snapshot = self.settings.snapshot()
        if sensor_id not in snapshot.sensors:
            self._continue_new_sensor_setpoint_flow(sensor_id)
            return
        selected = self._ensure_runtime_sensor_for_setup(sensor_id)
        if selected is None:
            self._show_display_error("Selected sensor is not available in Setup.")
            return
        self._editor_context = "setup"
        self._edit_sensor_index = self._selected_index
        self._edit_active_field = FIELD_SETPOINT
        self._setup_sensor_action_index = None
        config = selected.config
        try:
            _setpoint_selectable_bounds(config.setpoint_min, config.setpoint_max)
        except ValueError as error:
            self.show_modal_dialog(
                ModalMessageDialog.ok(
                    category="Warning",
                    message=str(error),
                )
            )
            self._open_setup_limits_editor(sensor_id, new_sensor_flow=False)
            return
        self._setpoint_draft = _normalize_setpoint_candidate(config.threshold, config.setpoint_min, config.setpoint_max)
        self._hysteresis_draft = config.hysteresis
        self._setpoint_confirmation_pending = not selected.settings.is_setpoint_confirmed(sensor_id)
        self.screen = SCREEN_SETPOINT
        self._setup_phase = "setup_sensor_edit"
        self.render()

    def _get_or_create_new_sensor_draft(self, sensor_id: str) -> SetupSensorDraft:
        draft = self._setup_new_sensor_drafts.get(sensor_id)
        if draft is not None:
            return draft
        draft = SetupSensorDraft(sensor_id=sensor_id)
        if sensor_id in self._setup_sensor_name_drafts:
            draft.name = self._setup_sensor_name_drafts[sensor_id]
        self._setup_new_sensor_drafts[sensor_id] = draft
        return draft

    def _draft_saved_assignments(self, *, sensor_id: str | None = None) -> dict[str, str]:
        if self.settings is None:
            return {}
        snapshot = self.settings.snapshot()
        assignments = {
            existing_sensor_id: sensor_cfg.output_id
            for existing_sensor_id, sensor_cfg in snapshot.sensors.items()
        }
        for draft_sensor_id, draft in self._setup_new_sensor_drafts.items():
            if draft.output_id is None:
                continue
            if sensor_id is not None and draft_sensor_id == sensor_id:
                continue
            assignments[draft_sensor_id] = draft.output_id
        return assignments

    def _show_output_unavailable_dialog(self) -> None:
        self.show_modal_dialog(
            ModalMessageDialog.ok(
                category="Warning",
                message="No output available.\nAdjust assignments in S.Config.",
            )
        )

    def _continue_new_sensor_setpoint_flow(self, sensor_id: str) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        if sensor_id in self._setup_sensor_name_drafts:
            draft.name = self._setup_sensor_name_drafts[sensor_id]
        if not (draft.name and draft.name.strip()):
            entry = self._selected_setup_sensor_entry()
            if entry is None or entry.sensor_id != sensor_id:
                entry = SetupSensorEntry(
                    sensor_id=sensor_id,
                    status="NEU",
                    is_present=True,
                    name=None,
                    output_id=None,
                    output_label=None,
                )
            self._open_setup_sensor_name_editor(entry)
            self._setup_name_edit_return_to_setpoint = True
            self._setup_prompt = "Enter name"
            self.render()
            return
        if draft.output_id is None:
            available = self.setup_available_outputs_for_sensor(
                sensor_id,
                saved_assignments=self._draft_saved_assignments(sensor_id=sensor_id),
            )
            self._setup_new_sensor_target_id = sensor_id
            self._setup_output_choices = available
            self._setup_output_choice_index = 0
            self._setup_phase = "setup_sensor_output_select"
            self._setup_prompt = "Select output"
            if not available:
                self._show_output_unavailable_dialog()
            self.render()
            return
        if draft.mode not in {HEATING, COOLING}:
            self._setup_new_sensor_target_id = sensor_id
            self._setup_mode_choice_index = 0
            self._setup_phase = "setup_sensor_mode_select"
            self._setup_prompt = "Select mode"
            self.render()
            return
        if draft.protection not in {PROTECTION_PUBLIC, PROTECTION_PROTECTED}:
            self._setup_new_sensor_target_id = sensor_id
            self._setup_protection_choice_index = 0
            self._setup_phase = "setup_sensor_protection_select"
            self._setup_prompt = "Select protection"
            self.render()
            return
        try:
            self.setup_assign_output_drafts(
                sensor_id,
                draft.output_id,
                saved_assignments=self._draft_saved_assignments(sensor_id=sensor_id),
            )
        except ValueError:
            self._setup_new_sensor_target_id = sensor_id
            self._setup_phase = "setup_sensor_output_select"
            self._setup_prompt = "Output changed. Select again."
            self.show_modal_dialog(
                ModalMessageDialog.ok(
                    category="Warning",
                    message="Selected output is no longer available.",
                )
            )
            return
        self._open_setup_limits_editor(sensor_id, new_sensor_flow=True)

    def _open_setup_limits_editor(self, sensor_id: str, *, new_sensor_flow: bool) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        if not new_sensor_flow and draft.paused_limit_step is None:
            config = self.settings.get(sensor_id)
            draft.name = config.name
            draft.output_id = config.output_id
            draft.mode = config.mode
            draft.protection = config.protection
            draft.setpoint_min = config.setpoint_min
            draft.setpoint_max = config.setpoint_max
            draft.hysteresis_min = config.hysteresis_min
            draft.hysteresis_max = config.hysteresis_max
            draft.hysteresis = config.hysteresis
        self._setup_limits_sensor_id = sensor_id
        self._setup_limits_new_sensor_flow = new_sensor_flow
        self._setup_limits_step_index = draft.paused_limit_step or 0
        self._setup_phase = "setup_sensor_limits_edit"
        self.screen = SCREEN_SETUP_SENSORS
        self._setup_sensor_action_index = None
        self.render()

    def _build_sensor_config_from_draft(self, sensor_id: str) -> SensorConfig:
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        proposed = _initial_setpoint_proposal(draft.setpoint_min, draft.setpoint_max)
        created = SensorConfig(
            sensor_id=sensor_id,
            name=draft.name.strip(),
            output_id=draft.output_id,
            mode=draft.mode,
            threshold=proposed,
            hysteresis=_clamp(draft.hysteresis, draft.hysteresis_min, draft.hysteresis_max),
            protection=_normalize_protection(draft.protection),
            setpoint_min=draft.setpoint_min,
            setpoint_max=draft.setpoint_max,
            hysteresis_min=draft.hysteresis_min,
            hysteresis_max=draft.hysteresis_max,
        )
        return created

    def _publish_new_sensor_from_draft(self, sensor_id: str) -> None:
        try:
            created = self._build_sensor_config_from_draft(sensor_id)
        except ValueError as error:
            self.show_modal_dialog(
                ModalMessageDialog.ok(
                    category="Warning",
                    message=str(error),
                )
            )
            self._open_setup_limits_editor(sensor_id, new_sensor_flow=True)
            return
        try:
            persisted = self.settings.ensure_sensor(created, setpoint_confirmed=False)
        except Exception:
            logger.exception("Saving new sensor draft failed for %s", sensor_id)
            self._show_retry_cancel_error(
                message="Save failed.",
                retry_action=lambda: self._publish_new_sensor_from_draft(sensor_id),
            )
            return
        self._setup_new_sensor_drafts.pop(sensor_id, None)
        self._setup_sensor_config_drafts[sensor_id] = persisted
        self._initialize_setup_sensor_browser()
        self._setup_new_sensor_target_id = None
        self._setup_output_choices = ()
        self._setup_limits_sensor_id = None
        self._setup_limits_step_index = 0
        self._setup_limits_new_sensor_flow = False
        selected = self._ensure_runtime_sensor_for_setup(sensor_id)
        if selected is None:
            self._show_display_error("Selected sensor is not available in Setup.")
            return
        self._editor_context = "setup"
        self._edit_sensor_index = self._selected_index
        self._edit_active_field = FIELD_SETPOINT
        self._setup_sensor_action_index = None
        config = selected.config
        self._setpoint_draft = _normalize_setpoint_candidate(config.threshold, config.setpoint_min, config.setpoint_max)
        self._hysteresis_draft = config.hysteresis
        self._setpoint_confirmation_pending = True
        self.screen = SCREEN_SETPOINT
        self._setup_phase = "setup_sensor_edit"
        self.render()

    def _save_limits_for_existing_sensor(self, sensor_id: str) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        draft = self._get_or_create_new_sensor_draft(sensor_id)
        try:
            updated = self.settings.save_limits(
                sensor_id,
                setpoint_min=draft.setpoint_min,
                setpoint_max=draft.setpoint_max,
                hysteresis_min=draft.hysteresis_min,
                hysteresis_max=draft.hysteresis_max,
                require_setpoint_reconfirmation=False,
            )
        except Exception:
            logger.exception("Saving limits failed for %s", sensor_id)
            self._show_retry_cancel_error(
                message="Save failed.",
                retry_action=lambda: self._save_limits_for_existing_sensor(sensor_id),
            )
            return
        self._setup_new_sensor_drafts.pop(sensor_id, None)
        self._setup_sensor_config_drafts[sensor_id] = updated
        self._setup_limits_sensor_id = None
        self._setup_limits_step_index = 0
        self._setup_limits_new_sensor_flow = False
        self._enter_setup_editor(sensor_id)

    def _ensure_runtime_sensor_for_setup(self, sensor_id: str) -> SensorRuntime | None:
        for index, sensor in enumerate(self._sensors):
            if sensor.sensor_id == sensor_id:
                self._selected_index = index
                return sensor
        if self.settings is None:
            return None
        snapshot = self.settings.snapshot()
        if sensor_id not in snapshot.sensors:
            return None
        runtime = SensorRuntime(
            sensor_id=sensor_id,
            settings=self.settings,
            temperature=self._setup_sensor_temps.get(sensor_id),
            output_level=0,
        )
        self._sensors.append(runtime)
        self._selected_index = len(self._sensors) - 1
        return runtime

    def _toggle_setup_sensor_protection(self, sensor_id: str) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        config = self.settings.get(sensor_id)
        next_value = PROTECTION_PUBLIC if _normalize_protection(config.protection) == PROTECTION_PROTECTED else PROTECTION_PROTECTED
        self.settings.save(sensor_id, FIELD_PROTECTION, next_value)
        self._initialize_setup_sensor_browser()

    def _show_setup_pending_message(self, message: str, *, sensor_id: str | None = None) -> None:
        if sensor_id is not None:
            self._setup_preferred_sensor_id = sensor_id
            self._initialize_setup_sensor_browser()
        self.show_modal_dialog(
            ModalMessageDialog.ok(
                category="Warning",
                message=message,
            )
        )

    def _is_hysteresis_band(self, *, mode: str, threshold: float, hysteresis: float, temperature: float) -> bool:
        if mode == HEATING:
            return (threshold - hysteresis) <= temperature < threshold
        if mode == COOLING:
            return threshold < temperature <= (threshold + hysteresis)
        return False

    def _attempt_complete_setup_from_browser(self) -> None:
        if self.settings is None:
            self._show_display_error("Setup is not initialized.")
            return
        if self._setup_sensor_action_index is not None:
            self._setup_sensor_action_index = None
            return
        previously_selected_id = self.selected_sensor.sensor_id if self.selected_sensor is not None else None
        try:
            discovered_ids = self.discover_sensor_ids()
        except Exception as error:
            self._show_display_error(str(error))
            return
        self._startup_discovered_ids = list(discovered_ids)
        if not discovered_ids:
            self._setup_phase = "setup_sensors_empty"
            self.screen = SCREEN_SETUP_SENSORS
            return
        snapshot = self.settings.snapshot()
        try:
            normalized_room_name = _normalize_room_name_for_startup(snapshot.room_name)
        except ValueError as error:
            self._show_display_error(str(error))
            return
        if not normalized_room_name:
            self._show_setup_pending_message("Room name missing")
            return
        try:
            if self._output_assignment_rules is None:
                raise RuntimeError("Hardware outputs are not initialized.")
            self._output_assignment_rules.validate_reservations(
                {sensor_id: sensor_cfg.output_id for sensor_id, sensor_cfg in snapshot.sensors.items()},
                ignored_assignments=snapshot.ignored_sensor_outputs,
            )
        except Exception as error:
            self._show_display_error(str(error))
            return
        ignored_sensor_ids = set(snapshot.ignored_sensor_outputs)
        active_discovered_ids = [sensor_id for sensor_id in discovered_ids if sensor_id not in ignored_sensor_ids]
        if not active_discovered_ids:
            self._show_setup_pending_message("Only ignored sensors detected")
            return
        active_discovered_set = set(active_discovered_ids)
        active_saved_set = {
            sensor_id
            for sensor_id in snapshot.sensors
            if sensor_id not in ignored_sensor_ids
        }
        if active_discovered_set != active_saved_set:
            missing = sorted(active_discovered_set - active_saved_set)
            self._show_setup_pending_message(
                "Sensor IDs differ",
                sensor_id=missing[0] if missing else None,
            )
            return
        pending_confirmation_ids = [
            sensor_id
            for sensor_id in active_discovered_ids
            if sensor_id in snapshot.sensors and not self.settings.is_setpoint_confirmed(sensor_id)
        ]
        if pending_confirmation_ids:
            self._show_setup_pending_message(
                "Setpoint confirmation required",
                sensor_id=pending_confirmation_ids[0],
            )
            return
        previous_levels = {sensor.sensor_id: sensor.output_level for sensor in self._sensors}
        previous_configs = {sensor.sensor_id: sensor.config for sensor in self._sensors}
        try:
            measured_values = self.read_initial_values(active_discovered_ids)
            runtime: list[SensorRuntime] = []
            output_levels: dict[str, int] = {}
            for sensor_id in active_discovered_ids:
                sensor_cfg = snapshot.sensors[sensor_id]
                temperature = measured_values.get(sensor_id)
                if temperature is None:
                    raise RuntimeError(f"No valid startup reading for sensor '{sensor_id}'.")
                if (
                    isinstance(temperature, bool)
                    or not isinstance(temperature, (int, float))
                    or not math.isfinite(temperature)
                ):
                    raise RuntimeError(f"Invalid startup reading for sensor '{sensor_id}': {temperature!r}")
                rounded_temperature = _round_temperature_tenths(float(temperature))
                if (
                    sensor_id in previous_configs
                    and previous_configs[sensor_id] == sensor_cfg
                    and self._is_hysteresis_band(
                        mode=sensor_cfg.mode,
                        threshold=sensor_cfg.threshold,
                        hysteresis=sensor_cfg.hysteresis,
                        temperature=rounded_temperature,
                    )
                ):
                    level = previous_levels.get(sensor_id, 1)
                else:
                    level = initial_output_level(
                        mode=sensor_cfg.mode,
                        threshold=sensor_cfg.threshold,
                        hysteresis=sensor_cfg.hysteresis,
                        temperature=rounded_temperature,
                    )
                output_levels[sensor_cfg.output_id] = level
                runtime.append(
                    SensorRuntime(
                        sensor_id=sensor_id,
                        settings=self.settings,
                        temperature=rounded_temperature,
                        output_level=level,
                    )
                )
            self.apply_output_levels(output_levels)
        except Exception as error:
            self._show_display_error(str(error))
            return
        self._room_name = normalized_room_name
        self._sensors = runtime
        selected_id = previously_selected_id or self._setup_preferred_sensor_id
        self._selected_index = 0
        if selected_id is not None:
            for index, sensor in enumerate(self._sensors):
                if sensor.sensor_id == selected_id:
                    self._selected_index = index
                    break
        if self._setup_measurement_worker is not None:
            self._setup_measurement_worker.stop()
            self._setup_measurement_worker = None
        self._setup_phase = None
        self._active_footer_editor = None
        self._active_dialog = None
        self.screen = SCREEN_DEFAULT

    def _service_setup_sensor_measurements(self) -> None:
        worker = self._setup_measurement_worker
        if worker is None:
            return
        should_render = False
        for result in worker.poll_results():
            self._setup_sensor_temps[result.sensor_id] = result.temperature
            selected = self._selected_setup_sensor_entry()
            if selected is not None and selected.sensor_id == result.sensor_id:
                should_render = True
        if self.screen == SCREEN_SETUP_SENSORS and self._setup_phase == "setup_sensors":
            self._request_setup_sensor_measurement(force=False)
            if should_render:
                self.render()

    def _request_setup_sensor_measurement(self, *, force: bool) -> None:
        worker = self._setup_measurement_worker
        selected = self._selected_setup_sensor_entry()
        if worker is None or selected is None or not selected.is_present:
            return
        now = time.monotonic()
        if not force and (now - self._setup_measurement_last_request_monotonic) < 1.0:
            return
        self._setup_measurement_last_request_monotonic = now
        worker.request(selected.sensor_id)

    def _cycle_sensor(self, direction: int) -> None:
        if not self._sensors:
            return
        self._selected_index = (self._selected_index + direction) % len(self._sensors)

    def _show_placeholder(self, screen: str) -> None:
        self.screen = screen
        self.render()

    def _show_display_error(self, reason: str) -> None:
        self.screen = SCREEN_DISPLAY_ERROR
        self.failure_reason = reason
        self.render()

    def _enter_public_editor(self) -> None:
        selected = self.selected_sensor
        if selected is None:
            return
        if _normalize_protection(selected.config.protection) != PROTECTION_PUBLIC:
            return
        self._editor_context = "public"
        self._edit_sensor_index = self._selected_index
        self._edit_active_field = FIELD_SETPOINT
        config = selected.config
        self._setpoint_draft = _normalize_setpoint_candidate(config.threshold, config.setpoint_min, config.setpoint_max)
        self._hysteresis_draft = config.hysteresis
        self._setpoint_confirmation_pending = False
        self.screen = SCREEN_SETPOINT
        self.render()

    def _handle_editor_event(self, event: AppEvent) -> None:
        if self._edit_sensor_index is None:
            self._exit_editor(discard_unsaved=True)
            return
        if event.name == "rotate" and event.payload in (1, -1):
            self._apply_editor_step(int(event.payload))
            self.render()
            return
        if event.name == "double_click":
            if self._editor_context == "public":
                return
            self._edit_active_field = (
                FIELD_HYSTERESIS
                if self._edit_active_field == FIELD_SETPOINT
                else FIELD_SETPOINT
            )
            self.render()
            return
        if event.name == "click":
            self._save_active_editor_field()
            self.render()
            return
        if event.name == "long_click":
            self._exit_editor(discard_unsaved=True)
            return

    def _apply_editor_step(self, detent: int) -> None:
        selected = self.selected_sensor
        if selected is None:
            return
        if self._edit_active_field == FIELD_SETPOINT:
            self._setpoint_draft = _step_setpoint_with_bounds(
                self._setpoint_draft,
                detent,
                selected.config.setpoint_min,
                selected.config.setpoint_max,
            )
            return
        self._hysteresis_draft = _step_with_bounds(
            self._hysteresis_draft,
            detent,
            selected.config.hysteresis_min,
            selected.config.hysteresis_max,
        )

    def _save_active_editor_field(self) -> None:
        selected = self.selected_sensor
        if selected is None:
            return
        field = self._edit_active_field
        value = self._setpoint_draft if field == FIELD_SETPOINT else self._hysteresis_draft
        self._attempt_save_editor_field(sensor_id=selected.sensor_id, field=field, value=value)

    def _attempt_save_editor_field(self, *, sensor_id: str, field: str, value: float) -> None:
        selected = self.selected_sensor
        if selected is None or selected.sensor_id != sensor_id:
            selected = self._ensure_runtime_sensor_for_setup(sensor_id)
        if selected is None:
            self._show_display_error("Selected sensor is not available in Setup.")
            return
        try:
            if self._editor_context == "public":
                committed = selected.settings.save_public_setpoint(sensor_id, value)
                if committed is None:
                    self._exit_editor(discard_unsaved=True)
                    return
            else:
                committed = selected.settings.save(sensor_id, field, value)
        except Exception:
            logger.exception("Saving %s failed for %s", field, sensor_id)
            self._show_retry_cancel_error(
                message="Save failed.",
                retry_action=lambda: self._attempt_save_editor_field(sensor_id=sensor_id, field=field, value=value),
            )
            return
        if field == FIELD_SETPOINT:
            self._setpoint_draft = committed
            self._setpoint_confirmation_pending = False
        else:
            self._hysteresis_draft = committed

    def _exit_editor(self, *, discard_unsaved: bool) -> None:
        if self._edit_sensor_index is not None:
            self._selected_index = self._edit_sensor_index
        self._edit_sensor_index = None
        if self._editor_context == "setup":
            self.screen = SCREEN_SETUP_SENSORS
            self._setup_phase = "setup_sensors"
            self._setup_sensor_action_index = None
        else:
            self.screen = SCREEN_DEFAULT
        if discard_unsaved:
            self._setpoint_draft = 0.0
            self._hysteresis_draft = 0.0
            self._setpoint_confirmation_pending = False
        self.render()

    def _render_default_screen(self) -> None:
        now = self.clock()
        self._last_clock_label = now.strftime("%H:%M")
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()

        selected = self.selected_sensor
        if selected is None:
            sensor_name = "-"
            temperature_text = "--"
            level = 0
        else:
            sensor_name = selected.config.name
            temperature_text = f"{selected.temperature:+.1f}\N{DEGREE SIGN}" if selected.temperature is not None else "--"
            level = selected.output_level

        header.draw_text(1, 0, now.strftime("%d.%m.%y"), align="left")
        header.draw_text(127, 0, now.strftime("%H:%M"), align="right")
        main.draw_line(0, 0, 127, 0, value=True)
        main.draw_line(0, 47, 127, 47, value=True)
        main.draw_text(1, 5, sensor_name, font=header.default_font, align="left")
        main.draw_text(127, 18, temperature_text, align="right")
        footer.draw_text(1, 0, self._room_name, align="left")
        draw_output_square(footer, SQUARE_X, SQUARE_Y, SQUARE_SIZE, filled=(level == 1))

    def _render_editor_screen(self) -> None:
        selected = self.selected_sensor
        if selected is None:
            self._exit_editor(discard_unsaved=True)
            return
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear(value=self._edit_active_field == FIELD_SETPOINT)
        footer.clear(value=self._edit_active_field == FIELD_HYSTERESIS)

        font_8 = header.default_font
        mode_label = "Setpoint" if self._edit_active_field == FIELD_SETPOINT else "Hysteresis"
        header.draw_text(1, 0, mode_label, align="left")

        setpoint_precision = 1
        hysteresis_precision = 1
        setpoint_text = _format_edit_value(self._setpoint_draft, setpoint_precision)
        hysteresis_text = _format_edit_value(self._hysteresis_draft, hysteresis_precision)
        main_layout = _layout_main_editor_field(
            region_width=main.width,
            region_height=main.height,
            preferred_font=main.default_font,
            fallback_font=self._editor_small_font,
            sensor=selected,
            field=FIELD_SETPOINT,
            precision=setpoint_precision,
        )
        main.draw_text(
            main_layout.value_x,
            main_layout.value_y,
            setpoint_text,
            font=main_layout.font,
            align="left",
            invert=self._edit_active_field == FIELD_SETPOINT,
        )
        if _is_unsaved(self._setpoint_draft, selected.saved_setpoint):
            main.draw_text(
                main_layout.star_x,
                main_layout.value_y,
                "*",
                font=main_layout.font,
                align="left",
                invert=self._edit_active_field == FIELD_SETPOINT,
            )

        if self._editor_context == "setup":
            footer_layout = _layout_footer_editor_field(
                region_width=footer.width,
                font=font_8,
                sensor=selected,
                field=FIELD_HYSTERESIS,
                precision=hysteresis_precision,
            )
            footer.draw_text(
                footer_layout.value_x,
                footer_layout.value_y,
                hysteresis_text,
                font=font_8,
                align="left",
                invert=self._edit_active_field == FIELD_HYSTERESIS,
            )
            if _is_unsaved(self._hysteresis_draft, selected.saved_hysteresis):
                footer.draw_text(
                    footer_layout.star_x,
                    footer_layout.value_y,
                    "*",
                    font=font_8,
                    align="left",
                    invert=self._edit_active_field == FIELD_HYSTERESIS,
                )
        if self._setpoint_confirmation_pending and self._edit_active_field == FIELD_SETPOINT:
            main.draw_text(
                main_layout.star_x,
                main_layout.value_y,
                "*",
                font=main_layout.font,
                align="left",
                invert=True,
            )

    def _render_not_implemented(self, screen_name: str) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, screen_name, align="left")
        draw_exclamation(main, x=6, y=8, height=30)
        main.draw_text(20, 18, "Not implemented", font=font_8, align="left")

    def _render_display_error(self) -> None:
        reason = self.failure_reason or "Unknown startup error"
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, SCREEN_DISPLAY_ERROR, align="left")
        draw_exclamation(main, x=6, y=8, height=30)
        main.draw_text(20, 10, "Startup failed", font=font_8, align="left")
        reason_lines = wrap_text_lines(font_8, reason, max_width=107, max_lines=4)
        for line_index, line in enumerate(reason_lines):
            main.draw_text(20, 18 + (line_index * 8), line, font=font_8, align="left")

    def _open_basic_settings(self) -> None:
        selected = self.selected_sensor
        self._basic_origin_sensor_id = selected.sensor_id if selected is not None else None
        self._basic_focus_footer = False
        self._active_footer_editor = None
        self._setup_phase = "basic_settings"
        self.screen = SCREEN_BASIC_SETTINGS
        self.render()

    def _set_basic_footer_focus(self, focused: bool) -> None:
        self._basic_focus_footer = focused
        if focused:
            self._active_footer_editor = FooterTextEditor(
                initial_text="",
                allowed_characters="0123456789",
                max_characters=4,
            )
            self._setup_phase = "basic_code_entry"
            self._setup_prompt = "Enter setup code"
        else:
            self._active_footer_editor = None
            self._setup_phase = "basic_settings"

    def _handle_basic_settings_event(self, event: AppEvent) -> None:
        if event.name == "double_click":
            self._set_basic_footer_focus(not self._basic_focus_footer)
            self.render()
            return
        if event.name == "long_click":
            self.screen = SCREEN_DEFAULT
            self._setup_phase = None
            self._active_footer_editor = None
            self.render()
            return
        if event.name == "click" and not self._basic_focus_footer:
            if self._setup_requires_code:
                self._set_basic_footer_focus(True)
                self.render()
                return
            self._open_setup_sensors_from_discovery(preferred_sensor_id=self._basic_origin_sensor_id)
            self.render()
            return

    def _render_basic_settings_screen(self) -> None:
        header = self.display.region("header")
        main = self.display.region("main")
        footer = self.display.region("footer")
        header.clear()
        main.clear()
        footer.clear()
        font_8 = header.default_font
        header.draw_text(1, 0, SCREEN_BASIC_SETTINGS, align="left")
        main.draw_text(1, 0, "Setup access", font=font_8, align="left")
        main.draw_text(1, 8, "Double click: code", font=font_8, align="left")
        main.draw_text(1, 16, "Click: open Setup", font=font_8, align="left")
        if self._basic_focus_footer:
            fill_rect(footer, 0, 0, footer.width, min(8, footer.height), value=True)

    def _close_display(self) -> None:
        backend = self.display._backend  # noqa: SLF001
        if hasattr(backend, "close"):
            backend.close()


def draw_output_square(region, x: int, y: int, size: int, *, filled: bool) -> None:
    if filled:
        for line in range(size):
            region.draw_line(x, y + line, x + size - 1, y + line, value=True)
        return
    region.draw_line(x, y, x + size - 1, y, value=True)
    region.draw_line(x, y + size - 1, x + size - 1, y + size - 1, value=True)
    region.draw_line(x, y, x, y + size - 1, value=True)
    region.draw_line(x + size - 1, y, x + size - 1, y + size - 1, value=True)


def draw_exclamation(region, x: int, y: int, height: int) -> None:
    stem_height = max(4, height - 6)
    for offset in range(2):
        region.draw_line(x + offset, y, x + offset, y + stem_height - 1, value=True)
    region.draw_line(x, y + stem_height + 2, x + 1, y + stem_height + 2, value=True)


def fill_rect(
    region: DisplayRegion,
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    value: bool,
) -> None:
    if width <= 0 or height <= 0:
        return
    for row in range(height):
        region.draw_line(x, y + row, x + width - 1, y + row, value=value)


def _normalize_allowed_characters(characters: Sequence[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for character in characters:
        if not isinstance(character, str) or len(character) != 1:
            raise ValueError("allowed_characters entries must be single characters.")
        if character in seen:
            continue
        seen.add(character)
        normalized.append(character)
    return tuple(normalized)


def _resolve_action_index(actions: Sequence[DialogAction], action_id: str) -> int:
    for index, action in enumerate(actions):
        if action.action_id == action_id:
            return index
    raise ValueError(f"Unknown initial action id: {action_id!r}")


def _layout_dialog_action_slots(
    *,
    font: Font,
    footer_width: int,
    labels: Sequence[str],
) -> list[DialogActionSlot]:
    count = len(labels)
    if count == 0:
        return []
    horizontal_padding = 2
    gap = 2
    label_widths = [font.text_width(label) for label in labels]
    required = sum(width + (2 * horizontal_padding) for width in label_widths) + (gap * (count - 1))
    if required <= footer_width:
        slots: list[DialogActionSlot] = []
        cursor = max(0, (footer_width - required) // 2)
        for index, label in enumerate(labels):
            slot_width = label_widths[index] + (2 * horizontal_padding)
            slots.append(DialogActionSlot(start_x=cursor, width=slot_width, text=label))
            cursor += slot_width + gap
        _validate_visible_labels([slot.text for slot in slots])
        return slots
    equal_slots = _equal_width_slots(footer_width, count)
    if _labels_fit_full_cell_width(labels, equal_slots) and _labels_are_distinguishable(labels):
        slots = [
            DialogActionSlot(
                start_x=slot.start_x,
                width=slot.width,
                text=label,
                use_cell_rendering=True,
            )
            for label, slot in zip(labels, equal_slots, strict=True)
        ]
        _validate_visible_labels([slot.text for slot in slots])
        return slots
    fitted = [
        fit_text_with_ellipsis(font, label, max_width=max(0, slot.width - 2))
        for label, slot in zip(labels, equal_slots, strict=True)
    ]
    if _labels_are_distinguishable(fitted):
        slots = [
            DialogActionSlot(
                start_x=slot.start_x,
                width=slot.width,
                text=text,
                use_cell_rendering=False,
            )
            for slot, text in zip(equal_slots, fitted, strict=True)
        ]
        _validate_visible_labels([slot.text for slot in slots])
        return slots
    cell_fitted = [
        _fit_label_to_cell_width(label, max(1, slot.width // 8))
        for label, slot in zip(labels, equal_slots, strict=True)
    ]
    if not _labels_are_distinguishable(cell_fitted):
        raise ValueError(
            "Dialog action labels are not distinguishable in footer width. "
            "Provide concise display_label values."
        )
    slots = [
        DialogActionSlot(
            start_x=slot.start_x,
            width=slot.width,
            text=text,
            use_cell_rendering=True,
        )
        for slot, text in zip(equal_slots, cell_fitted, strict=True)
    ]
    _validate_visible_labels([slot.text for slot in slots])
    return slots


def _equal_width_slots(footer_width: int, count: int) -> list[DialogActionSlot]:
    slots: list[DialogActionSlot] = []
    for action_index in range(count):
        start_x = action_index * footer_width // count
        end_x = ((action_index + 1) * footer_width // count) - 1
        width = max(0, end_x - start_x + 1)
        slots.append(DialogActionSlot(start_x=start_x, width=width, text=""))
    return slots


def _labels_are_distinguishable(labels: Sequence[str]) -> bool:
    return all(label != "" for label in labels) and len(set(labels)) == len(labels)


def _validate_visible_labels(labels: Sequence[str]) -> None:
    normalized = [label.strip() for label in labels]
    if any(label == "" for label in normalized):
        raise ValueError("Dialog action labels must render as non-blank visible choices.")
    if len(set(normalized)) != len(normalized):
        raise ValueError("Dialog action labels must render as distinct visible choices.")


def _labels_fit_full_cell_width(labels: Sequence[str], slots: Sequence[DialogActionSlot]) -> bool:
    return all(
        len(label) <= max(1, slot.width // 8)
        for label, slot in zip(labels, slots, strict=True)
    )


def _fit_label_to_cell_width(label: str, max_cells: int) -> str:
    if max_cells <= 0:
        return ""
    if len(label) <= max_cells:
        return label
    if max_cells == 1:
        return label[0]
    if max_cells == 2:
        return label[:2]
    return f"{label[: max_cells - 1]}."


def _draw_label_cells(
    region: DisplayRegion,
    font: Font,
    label: str,
    *,
    slot_start_x: int,
    slot_width: int,
    inverted: bool,
) -> None:
    if not label:
        return
    rendered = label
    max_cells = max(1, slot_width // 8)
    if len(rendered) > max_cells:
        rendered = rendered[:max_cells]
    label_pixel_width = len(rendered) * 8
    start_x = slot_start_x + max(0, (slot_width - label_pixel_width) // 2)
    for index, character in enumerate(rendered):
        _draw_character_in_cell(
            region,
            font,
            character,
            cell_x=start_x + (index * 8),
            cell_y=0,
            cell_width=8,
            cell_height=min(8, region.height),
            inverted=inverted,
        )


def _draw_character_in_cell(
    region: DisplayRegion,
    font: Font,
    character: str,
    *,
    cell_x: int,
    cell_y: int,
    cell_width: int,
    cell_height: int,
    inverted: bool,
) -> None:
    if character == " " or cell_width <= 0 or cell_height <= 0:
        return
    glyph = font.resolve_glyph(ord(character))
    if glyph is None:
        return
    draw_width = min(glyph.width, cell_width)
    draw_height = min(font.height, cell_height)
    y_offset = max(0, (cell_height - draw_height) // 2)
    for glyph_x in range(draw_width):
        for glyph_y in range(draw_height):
            page = glyph_y // 8
            bit = glyph_y % 8
            data_index = glyph_x * font.page_count + page
            if data_index >= len(glyph.data):
                continue
            if glyph.data[data_index] & (1 << bit):
                region.set_pixel(
                    cell_x + glyph_x,
                    cell_y + y_offset + glyph_y,
                    value=not inverted,
                )


def _draw_circle_outline(
    region: DisplayRegion,
    center_x: int,
    center_y: int,
    radius: int,
    *,
    value: bool,
) -> None:
    x = radius
    y = 0
    decision = 1 - radius
    while y <= x:
        points = (
            (center_x + x, center_y + y),
            (center_x + y, center_y + x),
            (center_x - y, center_y + x),
            (center_x - x, center_y + y),
            (center_x - x, center_y - y),
            (center_x - y, center_y - x),
            (center_x + y, center_y - x),
            (center_x + x, center_y - y),
        )
        for px, py in points:
            region.set_pixel(px, py, value=value)
        y += 1
        if decision <= 0:
            decision += (2 * y) + 1
        else:
            x -= 1
            decision += (2 * (y - x)) + 1


def _draw_dialog_icon(main: DisplayRegion, category: str) -> None:
    icon_center_x = 10
    icon_center_y = 24
    if category == "Info":
        _draw_circle_outline(main, icon_center_x, icon_center_y, 8, value=False)
        main.draw_line(icon_center_x, icon_center_y - 3, icon_center_x, icon_center_y + 4, value=False)
        main.set_pixel(icon_center_x, icon_center_y - 6, value=False)
        return
    if category == "Warning":
        top = (icon_center_x, 11)
        left = (2, 35)
        right = (18, 35)
        main.draw_line(top[0], top[1], left[0], left[1], value=False)
        main.draw_line(top[0], top[1], right[0], right[1], value=False)
        main.draw_line(left[0], left[1], right[0], right[1], value=False)
        main.draw_line(icon_center_x, 18, icon_center_x, 27, value=False)
        main.set_pixel(icon_center_x, 31, value=False)
        return
    _draw_circle_outline(main, icon_center_x, icon_center_y, 8, value=False)
    main.draw_line(icon_center_x - 3, icon_center_y - 3, icon_center_x + 3, icon_center_y + 3, value=False)
    main.draw_line(icon_center_x - 3, icon_center_y + 3, icon_center_x + 3, icon_center_y - 3, value=False)


def fit_text_with_ellipsis(font: Font, text: str, *, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if font.text_width(text) <= max_width:
        return text
    ellipsis = "..."
    ellipsis_width = font.text_width(ellipsis)
    if ellipsis_width > max_width:
        return ""
    fitted = ""
    for character in text:
        candidate = fitted + character
        if font.text_width(candidate) + ellipsis_width > max_width:
            break
        fitted = candidate
    return f"{fitted}{ellipsis}" if fitted else ellipsis


def wrap_text_lines_with_breaks(
    font: Font,
    text: str,
    *,
    max_width: int,
    max_lines: int,
) -> list[str]:
    if max_lines <= 0:
        return []
    if not text:
        return [""]
    lines: list[str] = []
    paragraphs = text.split("\n")
    for paragraph in paragraphs:
        wrapped = wrap_text_lines(font, paragraph, max_width=max_width, max_lines=10_000)
        lines.extend(wrapped)
    truncated = len(lines) > max_lines
    if truncated:
        lines = lines[:max_lines]
    return _truncate_lines(
        font,
        lines,
        max_width,
        max_lines,
        truncated=truncated,
    )


def wrap_text_lines(font: Font, text: str, *, max_width: int, max_lines: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    index = 0
    truncated = False
    while index < len(words):
        candidate = words[index] if not current else f"{current} {words[index]}"
        if font.text_width(candidate) <= max_width:
            current = candidate
            index += 1
            continue
        if current:
            lines.append(current)
            current = ""
            if len(lines) >= max_lines:
                truncated = True
                break
            continue
        lines.append(_fit_word(font, words[index], max_width))
        index += 1
        if len(lines) >= max_lines:
            truncated = True
            break
    if not truncated and index < len(words):
        truncated = True
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    return _truncate_lines(font, lines, max_width, max_lines, truncated=truncated)


def _fit_word(font: Font, word: str, max_width: int) -> str:
    if font.text_width(word) <= max_width:
        return word
    ellipsis = "..."
    width = font.text_width(ellipsis)
    if width > max_width:
        return ""
    fitted = ""
    for character in word:
        candidate = fitted + character
        if font.text_width(candidate) + width > max_width:
            break
        fitted = candidate
    return f"{fitted}{ellipsis}" if fitted else ellipsis


def _truncate_lines(
    font: Font,
    lines: list[str],
    max_width: int,
    max_lines: int,
    *,
    truncated: bool,
) -> list[str]:
    if not lines:
        return [""]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    if not truncated:
        return lines
    ellipsis = "..."
    last = lines[-1]
    if font.text_width(last) <= max_width and last.endswith("..."):
        return lines
    while last and font.text_width(f"{last}{ellipsis}") > max_width:
        last = last[:-1]
    lines[-1] = f"{last}{ellipsis}" if last else ellipsis
    return lines


def _step_with_bounds(value: float, detent: int, minimum: float, maximum: float) -> float:
    value_tenths = _to_tenths(value)
    minimum_tenths = _to_tenths(minimum)
    maximum_tenths = _to_tenths(maximum)
    stepped_tenths = value_tenths + (5 * detent)
    if stepped_tenths < minimum_tenths:
        return _from_tenths(minimum_tenths)
    if stepped_tenths > maximum_tenths:
        return _from_tenths(maximum_tenths)
    return _from_tenths(stepped_tenths)


def _step_tenths_with_bounds(value: float, detent: int, minimum: float, maximum: float) -> float:
    value_tenths = _to_tenths(value)
    minimum_tenths = _to_tenths(minimum)
    maximum_tenths = _to_tenths(maximum)
    stepped_tenths = value_tenths + detent
    if stepped_tenths < minimum_tenths:
        return _from_tenths(minimum_tenths)
    if stepped_tenths > maximum_tenths:
        return _from_tenths(maximum_tenths)
    return _from_tenths(stepped_tenths)


def _setpoint_validation_message(minimum: float, maximum: float) -> str:
    return (
        "Setpoint limits do not contain a valid 0.5 degC grid point. "
        f"Adjust limits (min={minimum:.1f}, max={maximum:.1f})."
    )


def _setpoint_selectable_bounds(minimum: float, maximum: float) -> tuple[float, float]:
    minimum_decimal = Decimal(str(minimum))
    maximum_decimal = Decimal(str(maximum))
    if minimum_decimal > maximum_decimal:
        raise ValueError(_setpoint_validation_message(minimum, maximum))
    lower_steps = (minimum_decimal / SETPOINT_GRID_STEP).to_integral_value(rounding=ROUND_CEILING)
    upper_steps = (maximum_decimal / SETPOINT_GRID_STEP).to_integral_value(rounding=ROUND_FLOOR)
    lower = lower_steps * SETPOINT_GRID_STEP
    upper = upper_steps * SETPOINT_GRID_STEP
    if lower > upper:
        raise ValueError(_setpoint_validation_message(minimum, maximum))
    return float(lower), float(upper)


def _round_to_setpoint_grid(value: float) -> float:
    scaled = Decimal(str(value)) / SETPOINT_GRID_STEP
    lower = int(scaled.to_integral_value(rounding=ROUND_FLOOR))
    upper = lower + 1
    lower_distance = scaled - Decimal(lower)
    upper_distance = Decimal(upper) - scaled
    chosen_step = upper if lower_distance >= upper_distance else lower
    return float(Decimal(chosen_step) * SETPOINT_GRID_STEP)


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def _normalize_setpoint_candidate(value: float, minimum: float, maximum: float) -> float:
    lower, upper = _setpoint_selectable_bounds(minimum, maximum)
    rounded = _round_to_setpoint_grid(value)
    return _clamp(rounded, lower, upper)


def _step_setpoint_with_bounds(value: float, detent: int, minimum: float, maximum: float) -> float:
    lower, upper = _setpoint_selectable_bounds(minimum, maximum)
    snapped = _clamp(_round_to_setpoint_grid(value), lower, upper)
    stepped = snapped + (float(SETPOINT_GRID_STEP) * detent)
    return _clamp(stepped, lower, upper)


def _initial_setpoint_proposal(minimum: float, maximum: float) -> float:
    midpoint = (Decimal(str(minimum)) + Decimal(str(maximum))) / Decimal("2")
    return _normalize_setpoint_candidate(float(midpoint), minimum, maximum)


def _is_unsaved(draft: float, saved: float) -> bool:
    return abs(draft - saved) > 1e-9


def _format_edit_value(value: float, precision: int) -> str:
    return f"{value:+.{precision}f}\N{DEGREE SIGN}"


def _decimal_places(value: float) -> int:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    if "." not in text:
        return 0
    return len(text.split(".", 1)[1])


def _editor_precision(sensor: SensorRuntime, field: str, *values: float) -> int:
    if field == FIELD_SETPOINT:
        candidates = [sensor.config.setpoint_min, sensor.config.setpoint_max, *values]
    else:
        candidates = [sensor.config.hysteresis_min, sensor.config.hysteresis_max, *values]
    return max(1, max(_decimal_places(candidate) for candidate in candidates))


def _to_tenths(value: float) -> int:
    decimal_value = Decimal(str(value)) * Decimal("10")
    return int(decimal_value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _from_tenths(value_tenths: int) -> float:
    return float(Decimal(value_tenths) / Decimal("10"))


def _round_temperature_tenths(value: float) -> float:
    return _from_tenths(_to_tenths(value))


def _candidate_texts(sensor: SensorRuntime, field: str, precision: int) -> list[str]:
    if field == FIELD_SETPOINT:
        values = [sensor.config.setpoint_min, sensor.config.setpoint_max, sensor.saved_setpoint]
    else:
        values = [sensor.config.hysteresis_min, sensor.config.hysteresis_max, sensor.saved_hysteresis]
    return [_format_edit_value(value, precision) for value in values]


def _layout_main_editor_field(
    *,
    region_width: int,
    region_height: int,
    preferred_font: Font,
    fallback_font: Font,
    sensor: SensorRuntime,
    field: str,
    precision: int,
) -> EditorFieldLayout:
    texts = _candidate_texts(sensor, field, precision)
    for candidate_font in (preferred_font, fallback_font):
        max_width = max(candidate_font.text_width(text) for text in texts)
        star_width = candidate_font.text_width("*")
        if (max_width + 2 + star_width) <= (region_width - 2):
            return _layout_field(
                region_width=region_width,
                region_height=region_height,
                font=candidate_font,
                candidate_texts=texts,
                gap=2,
                preferred_x=None,
            )
    return _layout_field(
        region_width=region_width,
        region_height=region_height,
        font=fallback_font,
        candidate_texts=texts,
        gap=2,
        preferred_x=1,
    )


def _layout_footer_editor_field(
    *,
    region_width: int,
    font: Font,
    sensor: SensorRuntime,
    field: str,
    precision: int,
) -> EditorFieldLayout:
    return _layout_field(
        region_width=region_width,
        region_height=8,
        font=font,
        candidate_texts=_candidate_texts(sensor, field, precision),
        gap=1,
        preferred_x=20,
    )


def _layout_field(
    *,
    region_width: int,
    region_height: int,
    font: Font,
    candidate_texts: list[str],
    gap: int,
    preferred_x: int | None,
) -> EditorFieldLayout:
    max_value_width = max(font.text_width(text) for text in candidate_texts)
    star_width = font.text_width("*")
    reserved_width = max_value_width + gap + star_width
    if preferred_x is None:
        value_x = max(1, (region_width - reserved_width) // 2)
    else:
        value_x = max(1, min(preferred_x, region_width - reserved_width - 1))
    value_y = max(0, (region_height - font.height) // 2)
    star_x = value_x + max_value_width + gap
    return EditorFieldLayout(
        font=font,
        value_x=value_x,
        value_y=value_y,
        max_value_width=max_value_width,
        star_x=star_x,
    )


def initial_output_level(*, mode: str, threshold: float, hysteresis: float, temperature: float) -> int:
    if mode == HEATING:
        if temperature >= threshold:
            return 0
        if temperature < (threshold - hysteresis):
            return 1
        return 1
    if mode == COOLING:
        if temperature <= threshold:
            return 0
        if temperature > (threshold + hysteresis):
            return 1
        return 1
    raise ValueError(f"Unsupported mode: {mode!r}")


def _normalize_protection(value: object) -> str:
    if value is None:
        return PROTECTION_PROTECTED
    if value in {PROTECTION_PUBLIC, PROTECTION_PROTECTED}:
        return str(value)
    raise ValueError(f"Invalid protection value: {value!r}. Expected '{PROTECTION_PUBLIC}' or '{PROTECTION_PROTECTED}'.")


def _normalize_sensor_config(config: SensorConfig) -> SensorConfig:
    # Older configurations allowed zero for both limits and the saved value.
    minimum = max(HYSTERESIS_LIMIT_MIN, config.hysteresis_min)
    maximum = max(minimum, config.hysteresis_max)
    return replace(
        config,
        protection=_normalize_protection(config.protection),
        hysteresis_min=minimum,
        hysteresis_max=maximum,
        hysteresis=_clamp(config.hysteresis, minimum, maximum),
    )


def _sensor_to_persisted_dict(config: SensorConfig) -> dict[str, object]:
    return {
        "name": config.name,
        "output_id": config.output_id,
        "mode": config.mode,
        "threshold": config.threshold,
        "hysteresis": config.hysteresis,
        "protection": config.protection,
        "setpoint_min": config.setpoint_min,
        "setpoint_max": config.setpoint_max,
        "hysteresis_min": config.hysteresis_min,
        "hysteresis_max": config.hysteresis_max,
    }


def _validate_setup_access_settings(config: AppConfig) -> tuple[bool, str]:
    setup_code_enabled = config.setup_code_enabled
    setup_code = config.setup_code
    if not isinstance(setup_code_enabled, bool):
        raise ValueError("Invalid setup access configuration.")
    if not setup_code_enabled:
        return False, "1234"
    if not isinstance(setup_code, str):
        raise ValueError("Invalid setup access configuration.")
    if re.fullmatch(r"[0-9]{4}", setup_code) is None:
        raise ValueError("Invalid setup access configuration.")
    return True, setup_code


def _normalize_room_name_for_startup(room_name: object) -> str:
    if room_name is None:
        return ""
    if not isinstance(room_name, str):
        raise ValueError(
            f"Invalid room_name type in configuration: {type(room_name).__name__}."
        )
    return room_name.strip()


def _startup_warning_message(
    *,
    no_sensors: bool,
    no_active_sensors: bool = False,
    ids_mismatch: bool,
    room_name_missing: bool,
    setpoint_unconfirmed: bool = False,
) -> str:
    lines: list[str] = []
    if no_sensors:
        lines.append("No sensors detected")
    if no_active_sensors:
        lines.append("Only ignored sensors detected")
    if ids_mismatch:
        lines.append("Sensor IDs differ")
    if room_name_missing:
        lines.append("Room name missing")
    if setpoint_unconfirmed:
        lines.append("Setpoint confirmation required")
    return "\n".join(lines)


def _build_setup_sensor_entries(
    *,
    discovered_ids: list[str],
    saved_sensors: dict[str, SensorConfig],
    ignored_sensor_outputs: dict[str, str],
    hardware_config: HardwareConfig | None,
) -> list[SetupSensorEntry]:
    ordered_ids: list[str] = []
    seen: set[str] = set()
    for sensor_id in discovered_ids:
        if sensor_id not in seen:
            ordered_ids.append(sensor_id)
            seen.add(sensor_id)
    for sensor_id in saved_sensors:
        if sensor_id not in seen:
            ordered_ids.append(sensor_id)
            seen.add(sensor_id)
    for sensor_id in ignored_sensor_outputs:
        if sensor_id not in seen:
            ordered_ids.append(sensor_id)
            seen.add(sensor_id)
    discovered_set = set(discovered_ids)
    entries: list[SetupSensorEntry] = []
    for sensor_id in ordered_ids:
        is_present = sensor_id in discovered_set
        is_ignored = sensor_id in ignored_sensor_outputs
        sensor_cfg = saved_sensors.get(sensor_id)
        if is_ignored:
            status = "IGN"
            output_id = ignored_sensor_outputs[sensor_id]
        elif sensor_cfg is not None and is_present:
            status = "OK"
            output_id = sensor_cfg.output_id
        elif sensor_cfg is not None:
            status = "N/A"
            output_id = sensor_cfg.output_id
        else:
            status = "NEU"
            output_id = None
        entries.append(
            SetupSensorEntry(
                sensor_id=sensor_id,
                status=status,
                is_present=is_present,
                name=sensor_cfg.name if sensor_cfg is not None else None,
                output_id=output_id,
                output_label=_resolve_output_label(output_id, hardware_config),
            )
        )
    return entries


def _resolve_output_label(output_id: str | None, hardware_config: HardwareConfig | None) -> str | None:
    if output_id is None:
        return None
    if hardware_config is None:
        return output_id
    try:
        output = hardware_config.output_by_id(output_id)
    except KeyError:
        return output_id
    return output.display_label


def _setup_actions_for_status(status: str) -> tuple[str, ...]:
    if status == "NEU":
        return ("Name", "Ignore", "Output", "Setpoint")
    if status == "OK":
        return ("Keep", "Rename", "Output", "Delete", "Limits", "Setpoint")
    if status == "N/A":
        return ("Delete", "Keep", "Output")
    if status == "IGN":
        return ("Keep", "Activate", "Output")
    return ("Keep",)


def _visible_setup_actions_for_status(status: str) -> tuple[tuple[str, str], ...]:
    if status == "NEU":
        return (("name", "Name"), ("edit", "Setpoint"))
    if status == "OK":
        return (
            ("keep", "Keep"),
            ("rename", "Rename"),
            ("protection", "Protection"),
            ("limits", "Limits"),
            ("edit", "Setpoint"),
        )
    if status in {"N/A", "IGN"}:
        return (("keep", "Keep"),)
    return (("keep", "Keep"),)


def _visible_status(status: str) -> str:
    mapping = {
        "NEU": "NEW",
        "OK": "OK",
        "N/A": "N/A",
        "IGN": "IGN",
    }
    return mapping.get(status, status)


def _split_sensor_id_lines(sensor_id: str, font: Font, max_width: int) -> list[str]:
    if len(sensor_id) == 16:
        return [sensor_id[:8], sensor_id[8:]]
    max_chars = max(1, max_width // 8)
    if font.text_width(sensor_id) <= max_width:
        return [sensor_id]
    lines: list[str] = []
    remaining = sensor_id
    for _ in range(2):
        if not remaining:
            break
        lines.append(remaining[:max_chars])
        remaining = remaining[max_chars:]
    if remaining:
        lines[-1] = _fit_text_for_width(font, lines[-1] + remaining, max_width)
    return lines


def _fit_text_for_width(font: Font, text: str, max_width: int) -> str:
    if font.text_width(text) <= max_width:
        return text
    ellipsis = "..."
    fitted = text
    while fitted and font.text_width(f"{fitted}{ellipsis}") > max_width:
        fitted = fitted[:-1]
    return f"{fitted}{ellipsis}" if fitted else ellipsis


def _normalize_setup_temperature(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return _round_temperature_tenths(float(value))


def _format_setup_temperature(value: float | None) -> str:
    if value is None:
        return "--.-"
    return f"{value:+.1f}"


def _merge_simulated_sensor_overrides(
    defaults: dict[str, SensorConfig],
    sensor_overrides: object,
) -> dict[str, SensorConfig]:
    if not isinstance(sensor_overrides, dict):
        return defaults
    merged = dict(defaults)
    if merged:
        template = next(iter(merged.values()))
    else:
        template = SensorConfig(
            sensor_id="template",
            name="Sensor",
            output_id="OUT1",
            mode=HEATING,
            threshold=20.0,
            hysteresis=1.0,
            protection=PROTECTION_PROTECTED,
        )
    for sensor_id, raw in sensor_overrides.items():
        if not isinstance(raw, dict):
            continue
        base = merged.get(sensor_id, replace(template, sensor_id=sensor_id))
        name = raw.get("name", base.name)
        output_id = raw.get("output_id", base.output_id)
        mode = raw.get("mode", base.mode)
        setpoint_min = raw.get("setpoint_min", base.setpoint_min)
        setpoint_max = raw.get("setpoint_max", base.setpoint_max)
        hysteresis_min = raw.get("hysteresis_min", base.hysteresis_min)
        hysteresis_max = raw.get("hysteresis_max", base.hysteresis_max)
        threshold = raw.get("threshold", base.threshold)
        hysteresis = raw.get("hysteresis", base.hysteresis)
        if not isinstance(name, str) or not name.strip():
            name = base.name
        if not isinstance(output_id, str) or not output_id.strip():
            output_id = base.output_id
        if mode not in {HEATING, COOLING}:
            mode = base.mode
        if isinstance(setpoint_min, bool) or not isinstance(setpoint_min, (int, float)):
            setpoint_min = base.setpoint_min
        if isinstance(setpoint_max, bool) or not isinstance(setpoint_max, (int, float)):
            setpoint_max = base.setpoint_max
        if isinstance(hysteresis_min, bool) or not isinstance(hysteresis_min, (int, float)):
            hysteresis_min = base.hysteresis_min
        if isinstance(hysteresis_max, bool) or not isinstance(hysteresis_max, (int, float)):
            hysteresis_max = base.hysteresis_max
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            threshold = base.threshold
        if isinstance(hysteresis, bool) or not isinstance(hysteresis, (int, float)):
            hysteresis = base.hysteresis
        merged[sensor_id] = replace(
            base,
            name=name,
            output_id=output_id,
            mode=mode,
            threshold=float(threshold),
            hysteresis=float(hysteresis),
            protection=_normalize_protection(raw.get("protection", base.protection)),
            setpoint_min=float(setpoint_min),
            setpoint_max=float(setpoint_max),
            hysteresis_min=float(hysteresis_min),
            hysteresis_max=float(hysteresis_max),
        )
    return merged


def default_hardware_config_path() -> Path:
    return Path(__file__).resolve().parents[1] / "config" / "hardware.yaml"


def load_hardware_config_from_file(path: str | Path | None = None) -> HardwareConfig:
    config_path = Path(path) if path is not None else default_hardware_config_path()
    if not config_path.exists():
        raise ValueError(f"Hardware configuration missing: {config_path}")
    try:
        with config_path.open(encoding="utf-8") as source:
            data = yaml.load(source, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid YAML in {config_path}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("Hardware configuration must be a mapping.")
    return _parse_hardware_outputs(data)


def _parse_hardware_outputs(data: dict) -> HardwareConfig:
    outputs_raw = data.get("outputs")
    if not isinstance(outputs_raw, dict):
        raise ValueError("Hardware configuration requires an 'outputs' mapping.")
    if len(outputs_raw) != 6:
        raise ValueError("Hardware configuration must define exactly six outputs.")
    parsed_outputs: list[HardwareOutput] = []
    seen_gpios: set[int] = set()
    relay_numbers: set[int] = set()
    relay_count = 0
    gpio_count = 0
    for output_id, raw_definition in outputs_raw.items():
        if not isinstance(output_id, str) or not output_id.strip():
            raise ValueError("Hardware output IDs must be non-empty strings.")
        if not isinstance(raw_definition, dict):
            raise ValueError(f"Hardware output '{output_id}' must be a mapping.")
        output_type = raw_definition.get("type")
        gpio = raw_definition.get("gpio")
        if output_type not in {"relay", "gpio"}:
            raise ValueError(f"Hardware output '{output_id}' has invalid type.")
        if isinstance(gpio, bool) or not isinstance(gpio, int):
            raise ValueError(f"Hardware output '{output_id}' requires integer gpio.")
        if gpio in seen_gpios:
            raise ValueError(f"Hardware output gpio '{gpio}' is used multiple times.")
        seen_gpios.add(gpio)
        if output_type == "relay":
            relay_count += 1
            relay_number = raw_definition.get("relay_number")
            if isinstance(relay_number, bool) or not isinstance(relay_number, int):
                raise ValueError(f"Hardware relay '{output_id}' requires integer relay_number.")
            if relay_number not in {1, 2}:
                raise ValueError(f"Hardware relay '{output_id}' must use relay_number 1 or 2.")
            if relay_number in relay_numbers:
                raise ValueError(f"Hardware relay number '{relay_number}' is duplicated.")
            relay_numbers.add(relay_number)
            display_label = f"Relay {relay_number}"
        else:
            gpio_count += 1
            if "relay_number" in raw_definition:
                raise ValueError(f"GPIO output '{output_id}' must not define relay_number.")
            relay_number = None
            display_label = f"GPIO {gpio}"
        parsed_outputs.append(
            HardwareOutput(
                output_id=output_id,
                type=output_type,
                gpio=gpio,
                relay_number=relay_number,
                display_label=display_label,
            )
        )
    if relay_count != 2 or relay_numbers != {1, 2}:
        raise ValueError("Hardware configuration must define exactly two relays (1 and 2).")
    if gpio_count != 4:
        raise ValueError("Hardware configuration must define exactly four direct GPIO outputs.")
    output_by_id = {output.output_id: output for output in parsed_outputs}
    out1 = output_by_id.get("OUT1")
    out2 = output_by_id.get("OUT2")
    if out1 is None or out1.type != "relay" or out1.relay_number != 1:
        raise ValueError("Hardware output OUT1 must be relay 1.")
    if out2 is None or out2.type != "relay" or out2.relay_number != 2:
        raise ValueError("Hardware output OUT2 must be relay 2.")
    return HardwareConfig(outputs=tuple(parsed_outputs))


def load_fonts() -> tuple[Font, Font, Font]:
    repo_root = Path(__file__).resolve().parents[1]
    font_dir = repo_root.parent / "DisplayLibrary" / "fonts"
    return (
        Font.from_file(font_dir / "font8x8_basic_graphicsLib.json"),
        Font.from_file(font_dir / "arial_12.json"),
        Font.from_file(font_dir / "arial_24.json"),
    )


def build_display(zoom: int = 8, *, backend=None) -> Display:
    font_8, _font_12, font_24 = load_fonts()
    if backend is None:
        backend = WindowDisplayBackend(width=128, height=64, zoom=zoom)
    return Display(
        backend=backend,
        regions=[
            RegionSpec("header", 8, font_8),
            RegionSpec("main", 48, font_24),
            RegionSpec("footer", 8, font_8),
        ],
    )


def simulation_settings_path() -> Path:
    return Path(__file__).resolve().parents[1] / "sim_config" / "tempctrl_app.yaml"


def device_i2c_bus() -> str:
    display = AppSettingsStore(default_hardware_config_path()).load().get("display")
    if not isinstance(display, dict) or not isinstance(display.get("i2c_bus"), str) or not display["i2c_bus"].strip():
        raise ValueError("Missing or invalid display.i2c_bus in hardware.yaml.")
    return display["i2c_bus"].strip()


@dataclass(frozen=True)
class ButtonConfig:
    gpio: str
    active_high: bool
    scan_rate_ms: int
    debounce_ms: int
    doubleclick_ms: int
    longclick_ms: int
    extralongclick_ms: int


def _input_gpio(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"GPIO(?:0|[1-9][0-9]*)", value):
        raise ValueError("Expected a GPIO name such as GPIO26.")
    return value


def load_button_config(
    path: Path | None = None, *, simulation: bool = False, active_high: bool | None = None
) -> ButtonConfig:
    path = path if path is not None else default_hardware_config_path()
    return _parse_button(AppSettingsStore(path).load().get("button"), simulation, active_high)


def _parse_button(button: object, simulation: bool, active_high: bool | None) -> ButtonConfig:
    if not isinstance(button, dict):
        raise ValueError("Missing or invalid hardware button section.")
    gpio = _input_gpio(button.get("gpio"))
    if active_high is None:
        if simulation:
            sim_path = simulation_settings_path().with_name("input.yaml")
            active_high = AppSettingsStore(sim_path).load().get("button", {}).get("active_high")
        else:
            active_high = button.get("active_high")
    if not isinstance(active_high, bool):
        raise ValueError("button.active_high must be true or false.")
    timings = {}
    for key in ("scan_rate_ms", "debounce_ms", "doubleclick_ms", "longclick_ms", "extralongclick_ms"):
        value = button.get(key)
        if type(value) is not int or value <= 0:
            raise ValueError(f"button.{key} must be a positive integer in milliseconds.")
        timings[key] = value
    if not timings["debounce_ms"] < timings["doubleclick_ms"] < timings["longclick_ms"] < timings["extralongclick_ms"]:
        raise ValueError("Button timings must satisfy debounce < double click < long click < extra long click.")
    if any(value % timings["scan_rate_ms"] for value in timings.values()):
        raise ValueError("Button timings must be multiples of scan_rate_ms.")
    return ButtonConfig(gpio=gpio.strip(), active_high=active_high, **timings)


def make_button(button_queue: Queue, config: ButtonConfig) -> object:
    from Tools.Buttons.ButtonHandler import ButtonHandler

    handler = ButtonHandler(queue2Main=button_queue, scanRate_ms=config.scan_rate_ms)
    handler.add_button(
        name="EncoderButton",
        gpio=config.gpio,
        polarity=config.active_high,
        debounce_ms=config.debounce_ms,
        doubleclick_ms=config.doubleclick_ms,
        longclick_ms=config.longclick_ms,
        extralongclick_ms=config.extralongclick_ms,
    )
    return handler


def make_hardware_input_adapter(*, simulation: bool = True, active_high: bool | None = None) -> QueueInputAdapter:
    hardware = AppSettingsStore(default_hardware_config_path()).load()
    config = _parse_button(hardware.get("button"), simulation, active_high)
    rotary = hardware.get("rotary")
    if not isinstance(rotary, dict):
        raise ValueError("Missing rotary section in hardware.yaml.")
    pin_a = _input_gpio(rotary.get("a"))
    pin_b = _input_gpio(rotary.get("b"))
    pins = [pin_a, pin_b, config.gpio]
    output_pins = {f"GPIO{output.gpio}" for output in _parse_hardware_outputs(hardware).outputs}
    if len(set(pins)) != len(pins) or output_pins.intersection(pins):
        raise ValueError("Input and output GPIOs must be distinct.")

    def rotary_factory(rotary_queue: Queue) -> object:
        from Tools.RotarySwitch.RotarySwitch import RotarySwitch
        return RotarySwitch(A=pin_a, B=pin_b, Queue2Main=rotary_queue)

    if simulation:
        os.environ.setdefault("PERIPHERY_SIM_CONFIG", str(Path(__file__).resolve().parents[1] / "sim_config" / "tempctrl.txt"))
    return QueueInputAdapter(
        rotary_factory=rotary_factory,
        button_factory=lambda queue: make_button(queue, config),
    )


def build_windows_simulation_app(
    *,
    zoom: int = 8,
    settings_path: str | Path | None = None,
) -> tuple[TempCtrlApp, SimulatedOutputWriter]:
    _font_8, font_12, _font_24 = load_fonts()
    sensors = {
        "28-000001": SensorConfig(
            sensor_id="28-000001",
            name="Window",
            output_id="OUT1",
            mode=HEATING,
            threshold=21.0,
            hysteresis=1.0,
            setpoint_min=15.0,
            setpoint_max=30.0,
            hysteresis_min=0.5,
            hysteresis_max=5.0,
        ),
        "28-000002": SensorConfig(
            sensor_id="28-000002",
            name="Radiator",
            output_id="OUT2",
            mode=COOLING,
            threshold=24.0,
            hysteresis=1.0,
            setpoint_min=18.0,
            setpoint_max=35.0,
            hysteresis_min=0.5,
            hysteresis_max=5.0,
        ),
    }
    store = AppSettingsStore(settings_path if settings_path is not None else simulation_settings_path())
    if store.path.resolve() == device_settings_path().resolve():
        raise ValueError("Simulation requires its own settings file.")

    def load_config() -> AppConfig:
        data = store.load()
        return AppConfig(
            room_name=data.get("room_name"),
            sensors=_merge_simulated_sensor_overrides(sensors, data.get("sensors", {})),
            setup_code_enabled=data.get("setup_code_enabled", True),
            setup_code=data.get("setup_code", "1234"),
            ignored_sensor_outputs=data.get("ignored_sensor_outputs", {}),
            setpoint_confirmed=data.get("setpoint_confirmed", {}),
        )

    readings = {
        "28-000001": 21.5,  # Heating => OFF
        "28-000002": 26.0,  # Cooling => ON
    }

    output_writer = SimulatedOutputWriter()
    app = TempCtrlApp(
        display=build_display(zoom=zoom),
        input_adapter=make_hardware_input_adapter(),
        discover_sensor_ids=lambda: list(readings),
        load_config=load_config,
        read_initial_values=lambda _ids: dict(readings),
        apply_output_levels=output_writer,
        save_room_name=store.update_room_name,
        save_sensor_config_value=lambda sensor_id, field, value: store.update_sensor_value(sensor_id, field, value),
        editor_small_font=font_12,
    )
    return app, output_writer


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-seconds", type=float, default=None,
                        help="optional auto-exit runtime for simulation smoke tests")
    parser.add_argument("--zoom", type=int, default=8, help="window zoom for simulated display")
    parser.add_argument("--log-level", default="INFO", help="logging level")
    parser.add_argument(
        "--settings-path",
        default=str(simulation_settings_path()),
        help="YAML settings file for room name and setup access",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO))

    app, output_writer = build_windows_simulation_app(
        zoom=args.zoom,
        settings_path=args.settings_path,
    )
    try:
        app.run(runtime_seconds=args.runtime_seconds)
    except KeyboardInterrupt:
        logger.info("Stopped by user")
    logger.info("Startup outputs: %s", output_writer.last_written)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
