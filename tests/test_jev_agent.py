import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import pytest

from smartoffice.agents.common.agent import AgentRunLimitExceeded
from smartoffice.agents.execution_modes.jev.jev_agent import (
    JevAgent,
    _normalize_time_arguments,
)
from smartoffice.agents.llm import deepseek_client, qwen_client, typesafe_client
from smartoffice.agents.llm.base_llm import BaseLLM
from smartoffice.cps.apps.app import App
from smartoffice.cps.apps.building_world.operations_app import BuildingOperationsApp
from smartoffice.events.engine import Engine
from smartoffice.scenarios import get_scenario_class
from smartoffice.shared.time_manager import TimeManager
from smartoffice.shared.tool_utils import app_tool


class _Decisions:
    provider = "typesafe"

    def __init__(self, tools, arguments=None):
        self.tools = iter(tools)
        self.arguments = arguments or {}
        self.question_ids = []
        self.question_groups = []
        self.states = []

    def system_one(self, state, questions):
        self.question_ids.extend(questions)
        self.question_groups.append(tuple(questions))
        self.states.append(state)
        answers = {}
        for question_id, question in questions.items():
            if question_id == "next_tool":
                choice, confidence = next(self.tools)
            else:
                value, confidence = self.arguments[question_id]
                choice = next(
                    option_id
                    for option_id, text in question["criteria"].items()
                    if json.loads(text) == value
                )
            assert choice in question["criteria"]
            answers[question_id] = SimpleNamespace(choice=choice, confidence=confidence)
        return SimpleNamespace(choices=answers)


class _Fallback:
    def __init__(self, tool_name, arguments=None):
        self.tool_name = tool_name
        self.arguments = arguments or {}
        self.offered_tools = []

    def chat_completion(self, messages, tools=None):
        self.offered_tools.append([tool["function"]["name"] for tool in tools or []])
        function = SimpleNamespace(
            name=self.tool_name, arguments=json.dumps(self.arguments)
        )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        tool_calls=[SimpleNamespace(function=function)]
                    )
                )
            ]
        )


class _TestApp(App):
    @app_tool()
    def inspect_state(self):
        return {"status": "ok"}

    @app_tool()
    def inspect_unavailable(self):
        raise TimeoutError("The device query timed out")

    @app_tool()
    def set_mode(self, mode: Literal["off", "on"]):
        return {"status": "accepted", "mode": mode}

    @app_tool()
    def create_label(self, label: str):
        return {"status": "accepted", "label": label}


def _agent(
    decisions, fallback=None, hybrid_mode="full", hidden_tool_names=(), *,
    fallback_confidence=0.6,
):
    agent = JevAgent(
        "test",
        decisions,
        toolsets=[_TestApp()],
        fallback_llm=fallback,
        hybrid_mode=hybrid_mode,
        fallback_confidence=fallback_confidence,
        hidden_tool_names=hidden_tool_names,
    )
    agent.max_llm_call_retries = 0
    agent.set_time_manager(TimeManager(include_wall_time=False))
    return agent


def test_jev_hides_tools_from_the_choice_menu() -> None:
    hidden = "_TestApp__create_label"
    agent = _agent(_Decisions([("done", 0.9)]), hidden_tool_names=(hidden,))

    assert hidden not in agent._tool_options
    assert hidden in agent.tools_map


def test_zero_time_advance_gets_a_nonzero_default() -> None:
    assert _normalize_time_arguments(
        "SystemApp__advance_time",
        {"seconds": 0, "minutes": 0, "hours": 0, "days": 0},
    ) == {"seconds": 0, "minutes": 30, "hours": 0, "days": 0}
    assert _normalize_time_arguments(
        "SystemApp__advance_time",
        {"seconds": 0, "minutes": 15, "hours": 0, "days": 0},
    ) == {"seconds": 0, "minutes": 15, "hours": 0, "days": 0}


def test_jev_runs_l1_hvac_with_explicit_query_confirmation() -> None:
    scenario = get_scenario_class("scenario_building_kechuang_l1_hvac_control")()
    scenario.setup()
    read = "BuildingWorldApp__get_building_overview"
    write = "HvacApp__set_hvac"
    decisions = _Decisions(
        [(read, 0.9), (write, 0.9), (read, 0.9), ("done", 0.9)],
        {
            "device_id": ("k1324_hvac_01", 0.9),
            "power_on": (True, 0.9),
            "mode": ("cooling", 0.9),
            "target_temperature_c": (24, 0.9),
            "fan_level": (2, 0.9),
        },
    )
    agent = JevAgent("test", decisions, toolsets=scenario.apps)
    agent.max_llm_call_retries = 0
    engine = Engine(agent=agent, scenario=scenario, virtual_time=True)
    workflow = engine.run_scenario_agent(
        setup_scenario=False, max_tool_calls=6, timeout_seconds=10
    )

    assert engine.evaluate(workflow).success
    assert [
        step.tool_name for step in workflow.dag.values() if step.op_type == "TOOL"
    ] == [read, write, read]
    assert agent.telemetry["llm_fallback_calls"] == 0
    assert agent.telemetry["jev_requests"] == len(decisions.question_groups)
    assert decisions.question_groups[2:4] == [
        ("device_id", "power_on"), ("mode", "fan_level"),
    ]


@pytest.mark.parametrize("missing_answer", [False, True])
def test_jev_asks_time_advance_arguments_in_one_request(missing_answer) -> None:
    scenario = get_scenario_class("scenario_building_kechuang_l3_01_summer_hot_humid_day")()
    scenario.setup()
    tool_name = "SystemApp__advance_time"
    decisions = _Decisions([], {"minutes": (15, 0.9), "stop_on_event": (True, 0.8)})

    def decide(state, questions):
        response = decisions.system_one(state, questions)
        if missing_answer and len(decisions.question_groups) == 1:
            del response.choices["stop_on_event"]
        return response

    agent = JevAgent(
        "test", SimpleNamespace(provider="typesafe", system_one=decide),
        toolsets=scenario.apps,
    )
    Engine(agent=agent, scenario=scenario, virtual_time=True)
    agent.run_wall_timeout_seconds = None

    arguments, confidences = agent._jev_args(
        {"task_text": "Advance 15 minutes"}, agent._tool_options[tool_name]
    )

    assert decisions.question_groups == [("minutes", "stop_on_event")] * (1 + missing_answer)
    assert agent.telemetry["jev_requests"] == 1 + missing_answer
    assert arguments == {
        "seconds": 0, "minutes": 15, "hours": 0, "days": 0, "stop_on_event": True,
    }
    assert confidences == [0.9, 0.8]
    assert [event["question_id"] for event in agent.runtime_events if event["event_type"] == "jev_choice"] == [
        "minutes", "stop_on_event",
    ]


@pytest.mark.parametrize(
    ("power_limit_w", "custom_task", "offered"),
    [(None, False, False), (4200.0, False, True), (None, True, True)],
)
def test_jev_filters_power_check_only_for_the_unconstrained_standard_task(
    power_limit_w, custom_task, offered
) -> None:
    scenario = get_scenario_class("scenario_building_kechuang_l3_01_summer_hot_humid_day")()
    scenario.setup()
    scenario.get_typed_app(BuildingOperationsApp).power_limit_w = power_limit_w
    status = "BuildingOperationsApp__get_operational_status"
    budget = "BuildingOperationsApp__get_power_budget_status"

    def decide(state, questions):
        assert state["power_limit_w"] == power_limit_w
        assert (budget in questions["next_tool"]["criteria"]) is offered
        return SimpleNamespace(choices={
            "next_tool": SimpleNamespace(choice=budget if offered else status, confidence=0.9)
        })

    agent = JevAgent(
        "test", SimpleNamespace(provider="typesafe", system_one=decide),
        toolsets=scenario.apps, conditional_power_check_task=scenario.scenario_input,
    )
    engine = Engine(agent=agent, scenario=scenario, virtual_time=True)
    with pytest.raises(AgentRunLimitExceeded, match="max_tool_calls"):
        if custom_task:
            agent.run("Check the building's power budget.", max_tool_calls=1)
        else:
            engine.run_scenario_agent(setup_scenario=False, max_tool_calls=1)

    calls = [step.tool_name for step in agent.workflow.dag.values() if step.op_type == "TOOL"]
    assert calls == [budget if offered else status]


@pytest.mark.parametrize("hybrid_mode", [None, "full", "reflex"])
def test_jev_closes_l3_devices_before_finishing(hybrid_mode) -> None:
    scenario = get_scenario_class("scenario_building_kechuang_l3_01_summer_hot_humid_day")()
    scenario.setup()
    operations = scenario.get_typed_app(BuildingOperationsApp)
    scenario.building_runtime.advance_to(operations.operational_end_at)
    devices_by_tool = {
        "HvacApp__set_hvac": {"k1324_hvac_01", "k1316_hvac_01", "k1315_hvac_01"},
        "VentilationApp__set_ventilation": {
            "k1324_ventilation_01", "k1316_ventilation_01", "k1315_ventilation_01",
        },
        "MeetingEquipmentApp__set_projector": {"k1316_projector_01", "k1315_projector_01"},
        "MeetingEquipmentApp__set_audio_system": {"k1315_audio_01"},
    }
    devices = set().union(*devices_by_tool.values())
    for device_id in devices:
        operations.world.device_states[device_id].power_on = True
    (blocker,) = operations.get_operational_status()["blockers"]
    assert blocker["code"] == "devices_still_on"
    assert set(blocker["device_ids"]) == devices
    pending_counts = []

    def decide(state, questions):
        question_id, question = next(iter(questions.items()))
        criteria = question["criteria"]
        blockers = state["operational_status"]["blockers"]
        if question_id == "next_tool":
            pending = set(blockers[0]["device_ids"]) if blockers else set()
            pending_counts.append(len(pending))
            if pending:
                assert set(criteria) == {
                    name for name, ids in devices_by_tool.items() if ids & pending
                }
                choice = next(name for name in devices_by_tool if name in criteria)
            else:
                assert state["operational_status"]["can_finish"]
                choice = "done"
        else:
            if question_id == "device_id":
                assert {json.loads(value) for value in criteria.values()} == (
                    devices_by_tool[state["selected_tool"]] & set(blockers[0]["device_ids"])
                )
            assert question_id != "power_on"
            choice = next(iter(criteria))
        return SimpleNamespace(
            choices={question_id: SimpleNamespace(choice=choice, confidence=0.4)}
        )

    fallback = None
    if hybrid_mode:
        fallback = _Fallback("HvacApp__set_hvac", {
            "device_id": "k1324_hvac_01", "power_on": True,
            "mode": "cooling", "target_temperature_c": 24.0, "fan_level": 1,
        })
    agent = JevAgent(
        "test",
        SimpleNamespace(provider="typesafe", system_one=decide),
        toolsets=scenario.apps,
        fallback_llm=fallback,
        hybrid_mode=hybrid_mode or "full",
    )
    agent.max_llm_call_retries = 0
    engine = Engine(agent=agent, scenario=scenario, virtual_time=True)
    engine.time_manager.set_offset(
        operations.operational_end_at.timestamp() - engine.time_manager.start_time
    )
    workflow = engine.run_scenario_agent(setup_scenario=False, max_tool_calls=12)

    assert pending_counts == list(range(len(devices), -1, -1))
    calls = [step for step in workflow.dag.values() if step.op_type == "TOOL"]
    assert len(calls) == len(devices)
    assert {step.tool_args["device_id"] for step in calls} == devices
    assert all(step.tool_args["power_on"] is False for step in calls)
    assert operations.get_operational_status()["can_finish"]
    assert {e["status"] for e in agent.runtime_events if e["event_type"] == "jev_fallback"} == (
        {"rejected"} if hybrid_mode else set()
    )


@pytest.mark.parametrize(
    ("expected_strategy", "decision_provider"),
    [
        (None, "typesafe"),
        ("full", "typesafe"),
        ("reflex", "typesafe"),
        (None, "deepseek"),
        ("full", "qwen"),
    ],
)
def test_cli_runs_jev_hvac(
    monkeypatch, tmp_path, expected_strategy, decision_provider
) -> None:
    from smartoffice import cli

    scenario_id = "scenario_building_kechuang_l1_hvac_control"
    read = "BuildingWorldApp__get_building_overview"
    write = "HvacApp__set_hvac"
    arguments = {
        "device_id": "k1324_hvac_01",
        "power_on": True,
        "mode": "cooling",
        "target_temperature_c": 24,
        "fan_level": 2,
    }
    tool_confidence = 0.3 if expected_strategy == "reflex" else 0.9
    arg_choices = {name: (value, 0.9) for name, value in arguments.items()}
    if expected_strategy == "full":
        arg_choices["mode"] = ("cooling", 0.3)
    decisions = _Decisions(
        [(read, 0.9), (write, tool_confidence), (read, 0.9), ("done", 0.9)],
        arg_choices,
    )
    fallback = _Fallback(write, arguments)
    expected_model = {
        "typesafe": "test-jev", "deepseek": "deepseek-flash", "qwen": "qwen4-max",
    }[decision_provider]
    client_options = []
    closed = []
    llm_configs = []

    def build_jev(model, base_url):
        client_options.append((model, base_url))
        return SimpleNamespace(
            provider="typesafe",
            model=model,
            temperature=0.0,
            system_one=decisions.system_one,
            close=lambda: closed.append(True),
        )

    def chat_completion(**request):
        assert request["model"] == expected_model
        if decision_provider == "qwen":
            assert request["extra_body"] == {"enable_thinking": False}
            if "response_format" not in request:
                assert request["parallel_tool_calls"] is False
                return fallback.chat_completion(request["messages"], request["tools"])
        assert request["response_format"] == {"type": "json_object"}
        payload = json.loads(request["messages"][-1]["content"])
        questions = payload["questions"]
        tool_ids = {}
        if "next_tool" in questions:
            criteria = questions["next_tool"]["criteria"]
            tool_ids = {
                description.partition(": ")[0]: number
                for number, description in criteria.items()
            }
            questions["next_tool"]["criteria"] = dict.fromkeys(tool_ids)
        response = decisions.system_one(payload["state"], questions)
        content = json.dumps(
            {
                "answers": {
                    name: {
                        "choice": tool_ids.get(answer.choice, answer.choice),
                        "confidence": answer.confidence,
                    }
                    for name, answer in response.choices.items()
                }
            }
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    def build_openai(**options):
        assert options["api_key"] == "test-key"
        client_options.append((expected_model, options["base_url"]))
        return SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=chat_completion)),
            close=lambda: closed.append(True),
        )

    build_llm_from_config = BaseLLM.llm_builder

    def build_llm(config):
        llm_configs.append(config)
        if decision_provider == "qwen":
            return build_llm_from_config(config)
        return fallback

    monkeypatch.setattr(typesafe_client, "TypeSafeJevClient", build_jev)
    monkeypatch.setattr(deepseek_client, "OpenAI", build_openai)
    monkeypatch.setattr(qwen_client, "OpenAI", build_openai)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("QWEN_API_KEY", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    monkeypatch.setattr(BaseLLM, "llm_builder", build_llm)
    monkeypatch.chdir(tmp_path)
    argv = [
        "smartoffice.cli",
        "--agent",
        "--building-agent-mode",
        "jev",
        "--scenario",
        scenario_id,
        "--jev-endpoint",
        "http://localhost:9000",
        "--max-tool-calls",
        "6",
        "--timeout-seconds",
        "10",
    ]
    if decision_provider == "deepseek":
        argv += ["--jev-provider", "deepseek"]
    elif decision_provider == "qwen":
        argv += ["--jev-provider", "qwen", "--provider", "qwen", "--model", "qwen4-max"]
        argv += ["--endpoint", "http://localhost:9001"]
    else:
        argv += ["--jev-model", "test-jev"]
    if expected_strategy:
        argv += ["--jev-mode", "hybrid", "--jev-fallback-confidence", "0.4"]
    if expected_strategy == "reflex":
        argv += ["--jev-hybrid-mode", "reflex"]
    monkeypatch.setattr(sys, "argv", argv)

    cli.main()

    report = json.loads(
        (Path("runs") / f"{scenario_id}.run_report.json").read_text(encoding="utf-8")
    )
    assert report["evaluation"]["validation"]["success"] is True
    assert (report["controller_id"], report["provider"], report["model"]) == (
        "jev",
        decision_provider,
        expected_model,
    )
    decision_endpoint = (expected_model, "http://localhost:9000")
    if decision_provider == "qwen":
        assert client_options == [(expected_model, "http://localhost:9001"), decision_endpoint]
    else:
        assert client_options == [decision_endpoint]
    assert closed == [True]
    assert (
        len(llm_configs)
        == len(fallback.offered_tools)
        == int(expected_strategy is not None)
    )
    telemetry = report["controller_telemetry"]
    assert telemetry["jev_mode"] == ("hybrid" if expected_strategy else "pure")
    assert telemetry["hybrid_mode"] == expected_strategy
    assert telemetry["fallback_confidence"] == (0.4 if expected_strategy else 0.6)
    assert telemetry["full_fallback_calls"] == int(expected_strategy == "full")
    assert telemetry["reflex_fallback_calls"] == int(expected_strategy == "reflex")
    assert ("mode" in decisions.question_ids) is (expected_strategy != "reflex")
    if expected_strategy != "reflex":
        assert ("device_id", "power_on") in decisions.question_groups


@pytest.mark.parametrize(
    (
        "hybrid_mode",
        "tool_confidence",
        "arg_confidence",
        "fallback_action",
        "expected_action",
        "source",
        "asks_for_arg",
        "strategies",
    ),
    [
        ("full", 0.3, 0.9, "inspect_state", "inspect_state", "llm", True, ["full"]),
        ("full", 0.9, 0.3, "inspect_state", "inspect_state", "llm", True, ["full"]),
        ("full", 0.3, 0.3, "unknown", "set_mode", "jev", True, ["full"]),
        ("full", 0.6, 0.6, "inspect_state", "set_mode", "jev", True, []),
        (
            "reflex",
            0.3,
            0.9,
            "set_mode",
            "set_mode",
            "llm_arguments",
            False,
            ["reflex"],
        ),
        ("reflex", 0.3, 0.9, "inspect_state", "set_mode", "jev", True, ["reflex"]),
        ("reflex", 0.6, 0.3, "inspect_state", "set_mode", "jev", True, []),
    ],
)
def test_hybrid_respects_fallback_scope_and_threshold(
    hybrid_mode,
    tool_confidence,
    arg_confidence,
    fallback_action,
    expected_action,
    source,
    asks_for_arg,
    strategies,
) -> None:
    tool = "_TestApp__set_mode"
    decisions = _Decisions(
        [(tool, tool_confidence), ("done", 0.9)], {"mode": ("off", arg_confidence)}
    )
    fallback = _Fallback(
        f"_TestApp__{fallback_action}",
        {"mode": "on"} if fallback_action == "set_mode" else {},
    )
    agent = _agent(decisions, fallback, hybrid_mode=hybrid_mode)

    agent.run("Inspect or change mode", max_tool_calls=4)

    action = next(
        event for event in agent.runtime_events if event["event_type"] == "jev_action"
    )
    assert action["source"] == source
    assert action["tool_name"] == f"_TestApp__{expected_action}"
    assert ("mode" in decisions.question_ids) is asks_for_arg
    fallbacks = [
        event for event in agent.runtime_events if event["event_type"] == "jev_fallback"
    ]
    assert [event["strategy"] for event in fallbacks] == strategies
    for strategy, offered in zip(strategies, fallback.offered_tools, strict=True):
        if strategy == "reflex":
            assert offered == [tool]
        else:
            assert set(offered) >= {tool, "_TestApp__inspect_state"}


@pytest.mark.parametrize(
    ("returned_calls", "rejection_reason", "argument_name"),
    [
        ([], "no_tool_call", None),
        ([("_TestApp__inspect_state", "{}")] * 2, "multiple_tool_calls", None),
        ([("_TestApp__unknown", "{}")], "tool_not_offered", None),
        ([("_TestApp__set_mode", "{")], "invalid_arguments_json", None),
        ([("_TestApp__set_mode", "[]")], "arguments_not_object", None),
        ([("_TestApp__set_mode", '{"extra":true}')], "unexpected_argument", None),
        ([("_TestApp__set_mode", "{}")], "missing_required_argument", "mode"),
        ([("_TestApp__set_mode", '{"mode":false}')], "invalid_argument_value", "mode"),
    ],
)
def test_hybrid_logs_why_it_rejects_the_fallback(
    returned_calls, rejection_reason, argument_name
) -> None:
    inspect = "_TestApp__inspect_state"
    calls = [
        SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))
        for name, arguments in returned_calls
    ]
    response = SimpleNamespace(choices=[SimpleNamespace(
        finish_reason="tool_calls" if calls else "stop",
        message=SimpleNamespace(tool_calls=calls),
    )])
    agent = _agent(
        _Decisions([(inspect, 0.3), (inspect, 0.4), ("done", 0.9)]),
        SimpleNamespace(chat_completion=lambda messages, tools: response),
        fallback_confidence=0.4,
    )

    agent.run("Inspect current state", max_tool_calls=4)

    (event,) = [e for e in agent.runtime_events if e["event_type"] == "jev_fallback"]
    assert event["status"] == "rejected"
    assert event["reason"] == "low_confidence"
    assert event["rejection_reason"] == rejection_reason
    assert event.get("argument_name") == argument_name
    assert event["tool_call_count"] == len(calls)
    assert event["finish_reason"] == response.choices[0].finish_reason
    assert event["wall_time_seconds"] >= 0
    assert [
        step.tool_name for step in agent.workflow.dag.values() if step.op_type == "TOOL"
    ] == [inspect, inspect]


@pytest.mark.parametrize("hybrid_mode", [None, "full", "reflex"])
def test_jev_reselects_after_an_unavailable_arg_menu(hybrid_mode) -> None:
    unavailable = "_TestApp__create_label"
    inspect = "_TestApp__inspect_state"
    decisions = _Decisions([(unavailable, 0.9), (inspect, 0.9), ("done", 0.9)])
    fallback = _Fallback(inspect) if hybrid_mode is not None else None
    agent = _agent(decisions, fallback, hybrid_mode=hybrid_mode or "full")

    agent.run("Inspect current state", max_tool_calls=4)

    assert unavailable in decisions.states[1]["unavailable_tools"]
    assert agent.telemetry["llm_fallback_calls"] == 0
    assert [
        step.tool_name for step in agent.workflow.dag.values() if step.op_type == "TOOL"
    ] == [inspect]


@pytest.mark.parametrize("provider", ["deepseek", "typesafe"])
def test_jev_corrects_an_invalid_choice_in_the_current_menu(monkeypatch, provider) -> None:
    unavailable = "_TestApp__create_label"
    inspect = "_TestApp__inspect_state"
    selections = iter([unavailable, unavailable, inspect, "done"])
    requests = []

    def answer(payload):
        criteria = payload["questions"]["next_tool"]["criteria"]
        if provider == "deepseek":
            choices = {
                description.partition(": ")[0]: number
                for number, description in criteria.items()
            }
        else:
            choices = {name: name for name in criteria}
        requests.append((payload, choices))
        tool_name = next(selections)
        return {"choice": choices.get(tool_name, tool_name), "confidence": 0.9}

    def complete(**request):
        payload = json.loads(request["messages"][-1]["content"])
        content = json.dumps({"answers": {"next_tool": answer(payload)}})
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    if provider == "deepseek":
        chat = SimpleNamespace(completions=SimpleNamespace(create=complete))
        monkeypatch.setattr(
            deepseek_client,
            "OpenAI",
            lambda **_: SimpleNamespace(chat=chat, close=lambda: None),
        )
        client = deepseek_client.DeepSeekClient("deepseek-flash", api_key="test-key")
    else:
        sdk = pytest.importorskip("typesafe_sdk")
        http = pytest.importorskip("httpx2")

        def handle(request):
            assert request.url.path == "/v1/systemone"
            payload = json.loads(request.content)
            result = answer(payload)
            criteria = payload["questions"]["next_tool"]["criteria"]
            probabilities = {name: float(name == result["choice"]) for name in criteria}
            return http.Response(
                200,
                json={
                    "model": payload["model"],
                    "answers": {"next_tool": {
                        **result, "type": "choice", "probabilities": probabilities,
                    }},
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                },
            )

        sdk_client = sdk.TypeSafeClient

        def build_sdk_client(**options):
            return sdk_client(**options, transport=http.MockTransport(handle))

        monkeypatch.setattr(sdk, "TypeSafeClient", build_sdk_client)
        client = typesafe_client.TypeSafeJevClient(base_url="http://local.test", max_retries=0)

    try:
        agent = _agent(client)
        agent.run("Inspect current state", max_tool_calls=4)
    finally:
        client.close()

    assert unavailable in requests[0][1]
    assert unavailable in requests[1][0]["state"]["unavailable_tools"]
    assert unavailable not in requests[1][1]
    assert requests[1][1] == requests[2][1]
    assert requests[1][0]["state"] == requests[2][0]["state"]
    assert "previous reply was invalid" in requests[2][0]["questions"]["next_tool"]["instructions"]
    assert agent.telemetry["jev_requests"] == len(requests)
    assert agent.telemetry["llm_fallback_calls"] == 0
    assert [
        step.tool_name for step in agent.workflow.dag.values() if step.op_type == "TOOL"
    ] == [inspect]


def test_jev_sees_tool_exceptions_on_the_next_turn() -> None:
    failed = "_TestApp__inspect_unavailable"
    inspect = "_TestApp__inspect_state"
    decisions = _Decisions([(failed, 0.9), (inspect, 0.9), ("done", 0.9)])
    agent = _agent(decisions)

    agent.run("Inspect current state", max_tool_calls=4)

    exception = decisions.states[1]["recent_tool_calls"][0]
    assert exception["tool_name"] == failed
    assert exception["outcome"] == "exception"
    assert "The device query timed out" in exception["result"]


def test_reflex_uses_jev_for_a_low_confidence_tool_without_arguments() -> None:
    inspect = "_TestApp__inspect_state"
    decisions = _Decisions([(inspect, 0.3), ("done", 0.9)])
    fallback = _Fallback("_TestApp__set_mode", {"mode": "on"})
    agent = _agent(decisions, fallback, hybrid_mode="reflex")

    agent.run("Inspect state", max_tool_calls=3)

    assert fallback.offered_tools == []
    assert [
        step.tool_name for step in agent.workflow.dag.values() if step.op_type == "TOOL"
    ] == [inspect]


def test_reflex_can_use_whole_action_fallback_for_repeated_actions() -> None:
    inspect = "_TestApp__inspect_state"
    write = "_TestApp__set_mode"
    decisions = _Decisions([(write, 0.3)] + [(inspect, 0.9)] * 3 + [("done", 0.9)])
    fallback = _Fallback(write, {"mode": "on"})
    agent = _agent(decisions, fallback, hybrid_mode="reflex")

    agent.run("Inspect and set mode", max_tool_calls=5)

    assert fallback.offered_tools[0] == [write]
    assert set(fallback.offered_tools[1]) >= {inspect, write}
    assert agent.telemetry["reflex_fallback_calls"] == 1
    assert agent.telemetry["full_fallback_calls"] == 1
    assert [
        step.tool_name for step in agent.workflow.dag.values() if step.op_type == "TOOL"
    ] == [write, inspect, inspect, write]
