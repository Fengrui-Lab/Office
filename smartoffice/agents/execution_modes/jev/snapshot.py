"""Build the observable building state sent with a Jev decision."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, TypeVar

from smartoffice.cps.apps.app import App
from smartoffice.cps.apps.building_world.building_world_app import BuildingWorldApp
from smartoffice.cps.apps.building_world.occupancy_app import OccupancyApp
from smartoffice.cps.apps.building_world.operations_app import BuildingOperationsApp
from smartoffice.cps.apps.building_world.printing_app import PrintingApp
from smartoffice.cps.apps.building_world.sensor_app import BuildingSensorApp
from smartoffice.cps.apps.system import SystemApp
from smartoffice.shared.artifacts import json_default
from smartoffice.shared.workflow import Workflow, WorkflowStep

_App = TypeVar("_App", bound=App)


def _find_app(apps: Iterable[App], app_type: type[_App]) -> _App | None:
    return next((app for app in apps if isinstance(app, app_type)), None)


def _tool_outcome(step: WorkflowStep) -> str:
    """Describe the recorded result without inferring task completion."""
    if step.op_type == "TOOL_ERROR":
        return "exception"
    if isinstance(step.content, Mapping):
        status = step.content.get("status")
        if isinstance(status, str) and status:
            return status
        if step.content.get("error") or step.content.get("ok") is False:
            return "error"
    return "returned"


def build_snapshot(
    toolsets: Iterable[App],
    workflow: Workflow,
    *,
    task_text: str | None = None,
    recent_limit: int = 8,
) -> dict[str, Any]:
    """Read live public observations and the latest tool and notification records.

    The apps use the clock registered by the Engine. Snapshot reads stay out of
    the workflow, so only actual agent tool calls count as completion evidence.
    """
    # 确定任务
    if recent_limit < 0:
        raise ValueError("recent_limit must be nonnegative")

    apps = tuple(toolsets)
    steps = tuple(workflow.dag.values())
    if task_text is None:
        task_text = next(
            (str(step.content) for step in steps if step.op_type == "USER"), ""
        )
    # 读取状态
    world = _find_app(apps, BuildingWorldApp)
    system = _find_app(apps, SystemApp)
    sensors = _find_app(apps, BuildingSensorApp)
    occupancy = _find_app(apps, OccupancyApp)
    operations = _find_app(apps, BuildingOperationsApp)
    printing = _find_app(apps, PrintingApp)

    building_overview = world.get_building_overview() if world else {}
    event_query_result = (
        world.get_recent_building_events(min(recent_limit, 100))
        if world and recent_limit
        else {}
    )
    snapshot = {
        "task_text": task_text,
        "simulation_time": system.get_current_time() if system else None,
        "building_overview": building_overview,
        "sensor_observations": sensors.read_all_sensors() if sensors else None,
        "room_occupancy": [
            occupancy.get_room_occupancy(room["room_id"])
            for room in building_overview.get("rooms", ())
        ]
        if occupancy
        else [],
        "operational_status": operations.get_operational_status()
        if operations
        else None,
        "print_requests": printing.get_print_requests("all")["requests"]
        if printing
        else [],
        "recent_building_events": event_query_result.get("events", []),
        "recent_tool_calls": [],
        "recent_notifications": [],
    }
    if operations is not None:
        snapshot["power_limit_w"] = operations.power_limit_w
    #最近的工具调用和通知
    if recent_limit:
        tool_steps = [
            step
            for step in steps
            if step.op_type in {"TOOL", "TOOL_ERROR"} and step.tool_name
        ]
        notification_steps = [step for step in steps if step.op_type == "CONTROLLER"]
        snapshot["recent_tool_calls"] = [
            {
                "workflow_step_id": step.name,
                "tool_name": step.tool_name,
                "arguments": step.tool_args or {},
                "outcome": _tool_outcome(step),
                "result": step.content,
                "time": step.time,
            }
            for step in tool_steps[-recent_limit:]
        ]
        snapshot["recent_notifications"] = [
            {"message": step.content, "time": step.time}
            for step in notification_steps[-recent_limit:]
        ]

    return json.loads(
        json.dumps(snapshot, default=json_default), parse_constant=lambda _: None
    )
