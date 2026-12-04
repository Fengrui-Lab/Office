from smartoffice.agents.common.toolset_builder import build_toolset
from smartoffice.agents.execution_modes.jev.menu import (
    ToolOption,
    build_arg_menu,
    build_tool_options,
)
from smartoffice.agents.execution_modes.jev.snapshot import build_snapshot
from smartoffice.cps.apps.building_world.building_world_app import BuildingWorldApp
from smartoffice.cps.apps.building_world.printing_app import PrintingApp
from smartoffice.scenarios import get_scenario_class
from smartoffice.shared.tool_utils import AppToolArg
from smartoffice.shared.workflow import Workflow, WorkflowStep


def test_snapshot_keeps_tool_exceptions_in_order_with_native_results() -> None:
    workflow = Workflow()
    workflow.add_node(WorkflowStep(op_type="USER", content="Adjust the room HVAC"))
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL",
            tool_name="HvacApp__set_hvac",
            content={"status": "accepted"},
        )
    )
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL",
            tool_name="HvacApp__set_hvac",
            content={"status": "rejected", "reason": "device_unavailable"},
        )
    )
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL_ERROR",
            tool_name="DeviceRegistryApp__get_device_state",
            tool_args={"device_id": "k1324_hvac_01"},
            content="TimeoutError: device query timed out",
        )
    )
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL",
            tool_name="BuildingSensorApp__read_zone_sensors",
            content={"error": "unknown zone_id"},
        )
    )
    original_workflow = workflow.to_dict()

    snapshot = build_snapshot([], workflow)
    calls = snapshot["recent_tool_calls"]

    assert [call["outcome"] for call in calls] == [
        "accepted",
        "rejected",
        "exception",
        "error",
    ]
    assert calls[1]["result"]["reason"] == "device_unavailable"
    assert calls[2]["workflow_step_id"] == "step3"
    assert calls[2]["arguments"] == {"device_id": "k1324_hvac_01"}
    assert calls[2]["result"] == "TimeoutError: device query timed out"
    assert (
        build_snapshot([], workflow, recent_limit=2)["recent_tool_calls"] == calls[-2:]
    )
    assert build_snapshot([], workflow, recent_limit=0)["recent_tool_calls"] == []
    assert workflow.to_dict() == original_workflow


def test_print_job_candidates_ignore_failed_lookups() -> None:
    workflow = Workflow()
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL",
            tool_name="PrintingApp__submit_print_job",
            content={"status": "accepted", "job_id": "print-job-1"},
        )
    )
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL",
            tool_name="PrintingApp__get_print_job",
            content={"status": "rejected", "job_id": "unknown-job"},
        )
    )
    _, _, tools_map = build_toolset([PrintingApp(BuildingWorldApp())])
    tool = build_tool_options(tools_map)["PrintingApp__get_print_job"]
    snapshot = build_snapshot([], workflow)

    assert build_arg_menu(tool, "job_id", snapshot).values_by_option_id == {
        "option_1": "print-job-1"
    }


def test_arg_menu_adds_a_default_when_no_candidate_exists() -> None:
    tool = ToolOption(
        tool_name="HvacApp__set_hvac",
        description="",
        argument_definitions=(
            AppToolArg(
                name="target_temperature_c",
                arg_type="float",
                json_schema={"type": "number", "minimum": 16.0, "maximum": 30.0},
            ),
        ),
        required_device_type="hvac",
    )

    assert build_arg_menu(tool, "target_temperature_c", {}).values_by_option_id == {
        "option_1": 24.0
    }


def test_arg_menu_builds_device_goal_defaults_from_readiness() -> None:
    scenario = get_scenario_class(
        "scenario_building_kechuang_l3_01_summer_hot_humid_day"
    )()
    scenario.setup()
    _, _, tools_map = build_toolset(scenario.apps)
    tool = build_tool_options(tools_map)[
        "BuildingOperationsApp__apply_device_plan"
    ]
    workflow = Workflow()
    workflow.add_node(
        WorkflowStep(
            op_type="TOOL",
            tool_name="BuildingOperationsApp__get_meeting_readiness",
            content={
                "room_id": "k1316",
                "ready": False,
                "checklist": [
                    {
                        "device_id": "k1316_hvac_01",
                        "exists": True,
                        "ready": False,
                    }
                ],
                "missing_device_ids": ["k1316_hvac_01"],
            },
        )
    )
    snapshot = build_snapshot(scenario.apps, workflow)

    menu = build_arg_menu(
        tool, "expected_devices", snapshot, selected_arguments={"room_id": "k1316"}
    )

    assert list(menu.values_by_option_id.values()) == [
        [
            {
                "device_id": "k1316_hvac_01",
                "power_on": True,
                "mode": "cooling",
                "target_temperature_c": 24.0,
                "level": 2,
            }
        ]
    ]

    rooms_menu = build_arg_menu(
        build_tool_options(tools_map)["BuildingOperationsApp__apply_room_plans"],
        "room_tasks",
        snapshot,
    )
    assert list(rooms_menu.values_by_option_id.values()) == [
        [
            {
                "room_id": "k1316",
                "task": "prepare meeting devices",
                "expected_devices": [
                    {
                        "device_id": "k1316_hvac_01",
                        "power_on": True,
                        "mode": "cooling",
                        "target_temperature_c": 24.0,
                        "level": 2,
                    }
                ],
            }
        ]
    ]

    projector = build_tool_options(tools_map)["MeetingEquipmentApp__set_projector"]
    assert build_arg_menu(projector, "input_source", {}).values_by_option_id == {
        "option_1": "hdmi"
    }
