"""Load and validate matrix-based operating mode configuration."""

from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe loader that rejects duplicate keys, including merged mappings."""

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Any, Any]:
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as error:
                raise ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    "found an unhashable key", key_node.start_mark,
                ) from error
            if duplicate:
                raise ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    f"duplicate key {key!r}", key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


class OpModeConfig:
    """Validated, immutable configuration with a shared mode-column ordering."""

    def __init__(self, data: object) -> None:
        if not isinstance(data, dict):
            raise ValueError("configuration must be a mapping")

        modes = data.get("opmodes")
        if not isinstance(modes, list) or not modes:
            raise ValueError("opmodes must be a nonempty sequence of mode names")
        for index, mode in enumerate(modes):
            if not isinstance(mode, str) or not mode.strip():
                raise ValueError(f"opmodes column {index} must be a nonempty string")
        if len(set(modes)) != len(modes):
            raise ValueError("opmodes contains duplicate mode names")
        self._modes = tuple(modes)
        self._mode_indexes = MappingProxyType(
            {mode: index for index, mode in enumerate(self._modes)}
        )

        initial = data.get("initial_mode")
        if not isinstance(initial, str) or initial not in self._mode_indexes:
            raise ValueError(f"initial_mode {initial!r} must be a declared mode")
        self._initial_mode = initial

        workers = self._rows(data, "workers")
        for worker_id, row in workers.items():
            for index, cell in enumerate(row):
                if type(cell) is not int or cell not in (0, 1):
                    raise ValueError(
                        f"workers row {worker_id!r}, column {self._modes[index]!r} "
                        "must be integer 0 or 1"
                    )
        self._workers = MappingProxyType(workers)

        transitions = self._rows(data, "transitions")
        for event, row in transitions.items():
            for index, cell in enumerate(row):
                if cell is not None and (
                    not isinstance(cell, str) or cell not in self._mode_indexes
                ):
                    raise ValueError(
                        f"transitions row {event!r}, column {self._modes[index]!r} "
                        f"must be a declared mode or null, got {cell!r}"
                    )
        self._transitions = MappingProxyType(transitions)

    def _rows(self, data: dict, field: str) -> dict[str, tuple]:
        rows = data.get(field)
        if not isinstance(rows, dict):
            raise ValueError(f"{field} must be a mapping")
        validated = {}
        for name, row in rows.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"{field} row key {name!r} must be a nonempty string")
            if not isinstance(row, list):
                raise ValueError(f"{field} row {name!r} must be a sequence")
            if len(row) != len(self._modes):
                raise ValueError(
                    f"{field} row {name!r} has {len(row)} columns; "
                    f"expected {len(self._modes)}"
                )
            validated[name] = tuple(row)
        return validated

    @classmethod
    def from_file(cls, path: str | Path) -> "OpModeConfig":
        """Load a UTF-8 YAML file; invalid YAML or configuration raises ValueError."""
        try:
            with open(path, encoding="utf-8") as source:
                data = yaml.load(source, Loader=_UniqueKeyLoader)
        except yaml.YAMLError as error:
            raise ValueError(f"Invalid YAML in {path}: {error}") from error
        return cls(data)

    @property
    def initial_mode(self) -> str:
        return self._initial_mode

    @property
    def opmodes(self) -> tuple[str, ...]:
        return self._modes

    @property
    def worker_ids(self) -> tuple[str, ...]:
        return tuple(self._workers)

    def active_workers(self, mode: str) -> tuple[str, ...]:
        """Return active worker IDs in YAML row order for a declared mode."""
        column = self._column(mode)
        return tuple(
            worker_id for worker_id, row in self._workers.items() if row[column] == 1
        )

    def target_mode(self, source_mode: str, event: str) -> str | None:
        """Return an event's target, or None for unknown events and null cells."""
        column = self._column(source_mode)
        row = self._transitions.get(event)
        return None if row is None else row[column]

    def _column(self, mode: str) -> int:
        try:
            return self._mode_indexes[mode]
        except (KeyError, TypeError):
            raise ValueError(f"Unknown source mode: {mode!r}") from None
