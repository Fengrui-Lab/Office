"""Create finite Jev choices from SmartOffice tools and public observations."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from smartoffice.shared.tool_utils import AppTool, AppToolArg

MAX_CHOICE_OPTIONS = 255
DONE_OPTION = "done"

# JEV 生成工具参数菜单时用的查表规则
_DEVICE_TYPE_BY_TOOL_METHOD = {
    "set_hvac": "hvac",
    "set_humidifier": "humidifier",
    "set_air_purifier": "air_purifier",
    "set_ventilation": "ventilation",
    "set_lighting": "lighting",
    "set_projector": "projector",
    "set_audio_system": "audio",
    "set_printer_power": "printer",
    "submit_print_job": "printer",
}
_ENTITY_SOURCE_BY_ARGUMENT = {
    "room_id": ("rooms", "room_id"),
    "zone_id": ("zones", "zone_id"),
    "person_id": ("people", "person_id"),
    "organizer_id": ("people", "person_id"),
    "requester_id": ("people", "person_id"),
    "requested_by": ("people", "person_id"),
    "meeting_id": ("meetings", "meeting_id"),
}
_UNIT_PATTERNS_BY_ARGUMENT = {
    "target_temperature_c": r"°\s*c|℃|摄氏度|degrees?\s*celsius",
    "color_temperature_k": r"k\b|开尔文",
    "brightness_pct": r"[%％]",
    "volume_pct": r"[%％]",
    "seconds": r"s\b|seconds?\b|秒",
    "minutes": r"min\b|minutes?\b|分钟",
    "hours": r"h\b|hours?\b|小时",
    "days": r"d\b|days?\b|天",
    "timeout": r"s\b|seconds?\b|秒",
}
_PYTHON_TYPES_BY_JSON_TYPE = {
    "string": (str,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}

# 无观测候选时使用的兜底值；温度默认值与建筑控制代码的惯例一致。
_DEFAULT_HVAC_TARGET_C = 24.0
_PREPARE_TASK_LABEL = "prepare meeting devices"
_FREE_TEXT_DEFAULTS = {"input_source": "hdmi", "scene": "general"}
_ON_MODE_BY_DEVICE_TYPE = {
    "ventilation": "outdoor_air",
    "humidifier": "on",
    "air_purifier": "on",
    "projector": "ready",
    "audio": "ready",
    "printer": "ready",
}
_FAILED_OUTCOMES = {"exception", "error", "failed", "rejected", "blocked", "not_found"}


class EmptyMenuError(ValueError):
    """The tool or argument has no finite candidate to offer Jev."""


class ChoiceQuestion(TypedDict):
    type: Literal["choice"]
    instructions: str
    criteria: dict[str, str | None]


@dataclass(frozen=True)
class ToolOption:
    """One selectable tool and the metadata needed to build its arguments."""

    tool_name: str
    description: str
    argument_definitions: tuple[AppToolArg, ...]
    required_device_type: str | None


@dataclass(frozen=True)
class ArgMenu:
    """The selectable values for one tool argument."""

    argument_name: str
    values_by_option_id: dict[str, Any]

    def to_question(self, instructions: str | None = None) -> ChoiceQuestion:
        descriptions = {
            option_id: _format_option_value(value)
            for option_id, value in self.values_by_option_id.items()
        }
        return _choice_question(
            instructions or f"Choose a value for {self.argument_name}.", descriptions
        )


def build_tool_options(tools_map: Mapping[str, AppTool]) -> dict[str, ToolOption]:
    """Keep actual tool names and schemas for the first stage of selection."""
    return {
        tool_name: ToolOption(
            tool_name=tool_name,
            description=(
                tool.function_description or tool.name.replace("_", " ")
            ).split("\n\n", 1)[0],
            argument_definitions=tuple(tool.args),
            required_device_type=_DEVICE_TYPE_BY_TOOL_METHOD.get(tool.name),
        )
        for tool_name, tool in tools_map.items()
        if (tool.class_name, tool.name)
        != ("AgentUserInterface", "send_message_to_agent")
    }


# 构建选用工具的问题
def build_tool_question(
    tool_options: Mapping[str, ToolOption], *, allow_done: bool = False
) -> ChoiceQuestion:
    """Build the first Choice. The caller determines whether completion is available."""
    criteria: dict[str, str | None] = {
        tool_name: option.description for tool_name, option in tool_options.items()
    }
    if allow_done:
        criteria[DONE_OPTION] = (
            "Finish the task with the completion evidence already collected."
        )
    return _choice_question(
        "Choose the next tool for the task and current state.", criteria
    )


def closeout_device_ids_by_tool(
    tool_options: Mapping[str, ToolOption], snapshot: Mapping[str, Any]
) -> dict[str, list[str]] | None:
    """Find available power controls when powered devices are the last blocker."""
    status = snapshot.get("operational_status") or {}
    blockers = status.get("blockers", ())
    if len(blockers) != 1 or blockers[0]["code"] != "devices_still_on":
        return None

    active_ids = set(blockers[0]["device_ids"])
    devices_by_type: dict[str, list[str]] = {}
    for device in snapshot.get("building_overview", {}).get("devices", ()):
        if device["device_id"] in active_ids and device["health"] == "online":
            devices_by_type.setdefault(device["device_type"], []).append(
                device["device_id"]
            )

    return {
        name: devices_by_type[device_type]
        for name, option in tool_options.items()
        if (device_type := option.required_device_type) is not None
        and device_type in devices_by_type
        and {"device_id", "power_on"}
        <= {arg.name for arg in option.argument_definitions}
    }


def _schema_default_candidates(schema: Mapping[str, Any], depth: int = 0) -> list[Any]:
    """Synthesize one schema-valid value when observations offer none."""
    if depth > 3:
        return []
    if "anyOf" in schema:
        for branch in schema["anyOf"]:
            values = _schema_default_candidates(branch, depth + 1)
            if values:
                return values[:1]
        return []
    if "const" in schema:
        return [schema["const"]]
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        return [enum[0]]
    schema_type = schema.get("type")
    if schema_type == "boolean":
        return [False]
    if schema_type in {"integer", "number"}:
        value: int | float = 0 if schema_type == "integer" else 0.0
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool):
            value = max(value, minimum)
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
            value = min(value, maximum)
        return [math.ceil(value) if schema_type == "integer" else value]
    if schema_type == "string":
        # 自由文本没有可信默认值：宁可保持菜单为空，也不编造空 ID 或空标签。
        return []
    if schema_type == "array":
        item_defaults = _schema_default_candidates(schema.get("items", {}), depth + 1)
        return [item_defaults[:1]] if item_defaults else [[]]
    if schema_type == "object":
        properties = schema.get("properties", {})
        value: dict[str, Any] = {}
        for key in schema.get("required", ()):
            defaults = _schema_default_candidates(properties.get(key, {}), depth + 1)
            if not defaults:
                return []
            value[key] = defaults[0]
        return [value]
    return []


def _default_device_goal(device: Mapping[str, Any]) -> dict[str, Any]:
    """Build a feasible powered-on goal from a publicly observed device."""
    goal: dict[str, Any] = {"device_id": device["device_id"], "power_on": True}
    device_type = device.get("device_type")
    if device_type == "hvac":
        goal.update(
            mode="cooling",
            target_temperature_c=_DEFAULT_HVAC_TARGET_C,
            level=2,
        )
    elif device_type in _ON_MODE_BY_DEVICE_TYPE:
        goal.update(
            mode=_ON_MODE_BY_DEVICE_TYPE[device_type],
            level=1 if device_type in {"projector", "audio", "printer"} else 2,
        )
    elif device_type == "lighting":
        goal["level"] = 2
    return goal


def _readiness_goal_defaults(snapshot: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Derive device goals from the latest readiness or commitment observations."""
    devices_by_id = {
        row["device_id"]: row
        for row in snapshot.get("building_overview", {}).get("devices", ())
        if isinstance(row, Mapping) and isinstance(row.get("device_id"), str)
    }
    by_room: dict[str, list[dict[str, Any]]] = {}
    for call in snapshot.get("recent_tool_calls", ()):
        result = call.get("result")
        if not isinstance(result, Mapping):
            continue
        if call.get("outcome") in _FAILED_OUTCOMES:
            continue
        if result.get("ready") is not False and not result.get("missing_device_ids"):
            continue
        room_id = result.get("room_id")
        if not isinstance(room_id, str):
            continue
        device_ids: list[str] = []
        for row in result.get("checklist", ()):
            if (
                isinstance(row, Mapping)
                and row.get("exists")
                and not row.get("ready")
                and isinstance(row.get("device_id"), str)
            ):
                device_ids.append(row["device_id"])
        device_ids.extend(
            item
            for item in result.get("missing_device_ids", ())
            if isinstance(item, str)
        )
        for device_id in device_ids:
            device = devices_by_id.get(device_id)
            if device is None:
                continue
            if any(
                goal["device_id"] == device_id for goal in by_room.get(room_id, ())
            ):
                continue
            by_room.setdefault(room_id, []).append(_default_device_goal(device))
    return by_room


def _default_arg_candidates(
    tool_option: ToolOption,
    argument: Any,
    snapshot: Mapping[str, Any],
    selected_arguments: Mapping[str, Any],
) -> list[Any]:
    """Provide a valid default for every argument menu that has no candidates."""
    name = argument.name
    if name == "expected_devices":
        by_room = _readiness_goal_defaults(snapshot)
        room_id = selected_arguments.get("room_id")
        goals = (
            by_room.get(room_id, [])
            if isinstance(room_id, str)
            else [goal for room_goals in by_room.values() for goal in room_goals]
        )
        if goals:
            return [goals]
        return _schema_default_candidates(argument.json_schema or {})
    if name == "room_tasks":
        by_room = _readiness_goal_defaults(snapshot)
        tasks = [
            {
                "room_id": room_id,
                "task": _PREPARE_TASK_LABEL,
                "expected_devices": goals,
            }
            for room_id, goals in by_room.items()
            if goals
        ]
        if tasks:
            return [tasks]
        return _schema_default_candidates(argument.json_schema or {})
    if name == "target_temperature_c":
        return [_DEFAULT_HVAC_TARGET_C]
    if name in _FREE_TEXT_DEFAULTS:
        return [_FREE_TEXT_DEFAULTS[name]]
    return _schema_default_candidates(argument.json_schema or {})


def build_arg_menu(
    tool_option: ToolOption,
    argument_name: str,
    snapshot: Mapping[str, Any],
    *,
    selected_arguments: Mapping[str, Any] | None = None,
    explicit_candidates: Iterable[Any] = (),
) -> ArgMenu:
    """Build the next argument's options after selecting the tool.

    Explicit candidates support values obtained elsewhere by the caller, such
    as a meeting title or a structured plan. Option IDs map back to typed values.
    """
    argument = next(
        (
            item
            for item in tool_option.argument_definitions
            if item.name == argument_name
        ),
        None,
    )
    if argument is None:
        raise KeyError(f"{tool_option.tool_name} has no argument {argument_name}")

    schema = argument.json_schema or {}
    selected_arguments = selected_arguments or {}
    candidate_values = [*explicit_candidates, *schema.get("enum", ())]
    if schema.get("type") == "boolean":
        candidate_values.extend((True, False))
    if schema.get("type") == "integer" and "minimum" in schema and "maximum" in schema:
        lower, upper = math.ceil(schema["minimum"]), math.floor(schema["maximum"])
        if 0 <= upper - lower <= 10:
            candidate_values.extend(range(lower, upper + 1))
    if argument.has_default:
        candidate_values.append(argument.default)

    candidate_values.extend(
        _snapshot_args_candidates(
            tool_option, argument_name, snapshot, selected_arguments
        )
    )
    if argument_name in _UNIT_PATTERNS_BY_ARGUMENT and schema.get("type") in {
        "integer",
        "number",
    }:
        candidate_values.extend(
            _task_args_candidates(
                snapshot.get("task_text", ""), argument_name, schema["type"]
            )
        )
    if tool_option.required_device_type == "hvac" and "power_on" in selected_arguments:
        power_on = selected_arguments["power_on"]
        if argument_name == "mode":
            candidate_values = [
                value for value in candidate_values if (value != "off") == power_on
            ]
        elif argument_name == "fan_level":
            candidate_values = [
                value for value in candidate_values if (value != 0) == power_on
            ]

    unique_values_by_text: dict[str, Any] = {}

    def add_values(values: Iterable[Any]) -> None:
        for value in values:
            if _is_valid(value, schema) or (
                value is None and argument.has_default and argument.default is None
            ):
                unique_values_by_text.setdefault(_format_option_value(value), value)

    closeout_ids = snapshot.get("closeout_device_ids_by_tool", {}).get(
        tool_option.tool_name
    )
    closeout_values: dict[str, Iterable[Any]] = {}
    if closeout_ids is not None:
        closeout_values = {"device_id": closeout_ids, "power_on": (False,)}
    add_values(closeout_values.get(argument_name, candidate_values))
    if not unique_values_by_text and argument_name not in closeout_values:
        # 只有完全无候选时才补兜底默认值，避免污染已有的合法选项。
        add_values(
            _default_arg_candidates(
                tool_option, argument, snapshot, selected_arguments
            )
        )
    if not unique_values_by_text:
        raise EmptyMenuError(
            f"No available value for {tool_option.tool_name}.{argument_name}"
        )
    if len(unique_values_by_text) > MAX_CHOICE_OPTIONS:
        raise ValueError(
            f"{tool_option.tool_name}.{argument_name} exceeds {MAX_CHOICE_OPTIONS} options"
        )
    values_by_option_id = {
        f"option_{index}": value
        for index, value in enumerate(unique_values_by_text.values(), 1)
    }
    return ArgMenu(argument_name=argument_name, values_by_option_id=values_by_option_id)


# 在状态中找参数候选项
def _snapshot_args_candidates(
    tool_option: ToolOption,
    argument_name: str,
    snapshot: Mapping[str, Any],
    selected_arguments: Mapping[str, Any],
) -> list[Any]:
    building_overview = snapshot.get("building_overview", {})
    selected_room_id = selected_arguments.get("room_id")
    if argument_name in _ENTITY_SOURCE_BY_ARGUMENT:
        collection_name, id_field = _ENTITY_SOURCE_BY_ARGUMENT[argument_name]
        entities = building_overview.get(collection_name, ())
        if argument_name == "zone_id" and selected_room_id is not None:
            entities = [
                entity
                for entity in entities
                if entity.get("room_id") == selected_room_id
            ]
        return [entity[id_field] for entity in entities]

    devices = building_overview.get("devices", ())
    if argument_name in {"device_id", "printer_id", "device_type"}:
        device_field = "device_type" if argument_name == "device_type" else "device_id"
        required_device_type = (
            tool_option.required_device_type if argument_name != "device_type" else None
        )
        selected_zone_id = selected_arguments.get("zone_id")
        return [
            device[device_field]
            for device in devices
            if (
                required_device_type is None
                or (
                    device["device_type"] == required_device_type
                    and device["health"] == "online"
                )
            )
            and (selected_room_id is None or device["room_id"] == selected_room_id)
            and (selected_zone_id is None or device["zone_id"] == selected_zone_id)
        ]
    if argument_name == "job_id":
        job_ids = []
        for call in snapshot.get("recent_tool_calls", ()):
            result = call.get("result")
            if not isinstance(result, Mapping):
                continue
            outcome = call.get("outcome", result.get("status"))
            if outcome in ("exception", "error", "rejected", "blocked", "not_found"):
                continue
            if isinstance(job_id := result.get("job_id"), str) and job_id:
                job_ids.append(job_id)
        return job_ids
    device_id = selected_arguments.get("device_id")
    if device_id is None:
        return []
    device = next((row for row in devices if row["device_id"] == device_id), {})
    state_key = "level" if argument_name == "fan_level" else argument_name
    return [
        source[state_key]
        for source in (device, device.get("settings", {}), device.get("parameters", {}))
        if state_key in source and source[state_key] is not None
    ]


# 在任务中找参数候选项
def _task_args_candidates(
    task_text: str, argument_name: str, json_type: str
) -> list[int | float]:
    # Bind numbers with the expected unit. Room IDs and clock times are not values.
    pattern = (
        r"(?<![A-Za-z0-9_.:+\-])([+\-]?\d+(?:\.\d+)?)\s*(?:"
        + _UNIT_PATTERNS_BY_ARGUMENT[argument_name]
        + ")"
    )
    numbers = [
        float(match) for match in re.findall(pattern, task_text, flags=re.IGNORECASE)
    ]
    if json_type == "integer":
        return [int(number) for number in numbers if number.is_integer()]
    return numbers


def _is_valid(value: Any, schema: Mapping[str, Any]) -> bool:
    """Check a candidate against the tool argument's schema."""
    if "anyOf" in schema and not any(
        _is_valid(value, rule) for rule in schema["anyOf"]
    ):
        return False
    python_types = _PYTHON_TYPES_BY_JSON_TYPE.get(schema.get("type"))
    if python_types is not None and type(value) not in python_types:
        return False
    if "enum" in schema and not any(
        type(value) is type(item) and value == item for item in schema["enum"]
    ):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if type(value) in (int, float):
        return (
            schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf)
        )
    if isinstance(value, list):
        return all(_is_valid(item, schema.get("items", {})) for item in value)
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", {})
        return all(name in value for name in schema.get("required", ())) and all(
            isinstance(name, str)
            and (
                _is_valid(item, properties[name])
                if name in properties
                else additional is not False
                and _is_valid(
                    item, additional if isinstance(additional, Mapping) else {}
                )
            )
            for name, item in value.items()
        )
    return value is None or isinstance(value, (str, bool))


def _format_option_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _choice_question(
    instructions: str, criteria: dict[str, str | None]
) -> ChoiceQuestion:
    if not criteria:
        raise EmptyMenuError("A Choice question needs at least one option")
    if len(criteria) > MAX_CHOICE_OPTIONS:
        raise ValueError(
            f"A Choice question accepts at most {MAX_CHOICE_OPTIONS} options"
        )
    return {"type": "choice", "instructions": instructions, "criteria": criteria}
