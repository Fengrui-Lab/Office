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
    for value in candidate_values:
        if _is_valid(value, schema) or (
            value is None and argument.has_default and argument.default is None
        ):
            unique_values_by_text.setdefault(_format_option_value(value), value)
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
        return [
            call["result"]["job_id"]
            for call in snapshot.get("recent_tool_calls", ())
            if isinstance(call.get("result"), Mapping) and "job_id" in call["result"]
        ]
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
