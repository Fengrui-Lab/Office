"""Building agent that selects tools and arguments through typed questions."""

# cspell:words typesafe

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

from smartoffice.agents.common.agent import Agent
from smartoffice.agents.llm.base_llm import BaseLLM, InvalidDecisionResponse
from smartoffice.cps.apps.app import App
from smartoffice.shared.workflow import Workflow

from .menu import (
    DONE_OPTION,
    ArgMenu,
    ChoiceQuestion,
    EmptyMenuError,
    ToolOption,
    _is_valid,
    build_arg_menu,
    build_tool_options,
    build_tool_question,
    closeout_device_ids_by_tool,
)
from .snapshot import build_snapshot

if TYPE_CHECKING:
    from smartoffice.agents.llm.json_decision_client import JsonDecisionClient
    from smartoffice.agents.llm.typesafe_client import TypeSafeJevClient

_FAILED_OUTCOMES = {"exception", "error", "failed", "rejected", "blocked", "not_found"}
_HIDDEN_TOOLS = frozenset({"AgentUserInterface__send_message_to_agent"})
_DONE_REFUSALS_BEFORE_FALLBACK = 2
_TIME_UNIT_SECONDS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
_DEFAULT_ADVANCE_MINUTES = 30
_ARG_GROUPS = {
    "HvacApp__set_hvac": (
        ("device_id", "power_on"),
        ("mode", "target_temperature_c", "fan_level"),
    ),
    "SystemApp__advance_time": ((*_TIME_UNIT_SECONDS, "stop_on_event"),),
}


def _normalize_time_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Keep a zero-duration time advance from becoming an invalid tool call."""
    if tool_name != "SystemApp__advance_time":
        return arguments
    total = sum(
        int(arguments.get(unit) or 0) * multiplier
        for unit, multiplier in _TIME_UNIT_SECONDS.items()
    )
    if total <= 0:
        arguments["minutes"] = _DEFAULT_ADVANCE_MINUTES
    return arguments


@dataclass(frozen=True)
class _Decision:
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    source: str = "jev"
    confidence: float | None = None
    content: str | None = None


class JevAgent(Agent):
    """Use a decision model in the existing SmartOffice tool execution loop.

    With no fallback client the agent runs Pure Jev. Hybrid Full can replace
    a low-confidence action. Hybrid Reflex uses tool confidence to decide
    whether the fallback LLM should fill arguments for Jev's selected tool.
    """

    def __init__(
        self,
        name: str,
        llm: TypeSafeJevClient | JsonDecisionClient,
        *,
        toolsets: list[App],
        system_message: str = "",
        fallback_llm: BaseLLM | None = None,
        hybrid_mode: Literal["full", "reflex"] = "full",
        fallback_confidence: float = 0.6,
        hidden_tool_names: Iterable[str] = (),
        conditional_power_check_task: str | None = None,
    ) -> None:
        if hybrid_mode not in {"full", "reflex"}:
            raise ValueError("hybrid_mode must be 'full' or 'reflex'")
        if not 0.0 <= fallback_confidence <= 1.0:
            raise ValueError("fallback_confidence must be between 0 and 1")
        super().__init__(
            name=name,
            llm=llm,
            system_message=system_message,
            toolsets=toolsets,
            hidden_tool_names=_HIDDEN_TOOLS,
        )
        self._toolsets = tuple(toolsets)
        hidden_tool_names = frozenset(hidden_tool_names)
        self._tool_options = {
            name: option
            for name, option in build_tool_options(self.tools_map or {}).items()
            if name not in hidden_tool_names
        }
        self.fallback_llm = fallback_llm
        self.hybrid_mode = hybrid_mode
        self.fallback_confidence = fallback_confidence
        self._conditional_power_check_task = conditional_power_check_task
        self.max_completion_guard_rejections = _DONE_REFUSALS_BEFORE_FALLBACK + 1
        self._task_text: str | None = None
        self._first_run_step = 0
        self.telemetry: dict[str, Any] = {}
        self._reset_telemetry()

    def _reset_telemetry(self) -> None:
        self.telemetry = {
            "jev_mode": "pure" if self.fallback_llm is None else "hybrid",
            "hybrid_mode": self.hybrid_mode if self.fallback_llm is not None else None,
            "fallback_confidence": self.fallback_confidence,
            "jev_requests": 0,
            "llm_fallback_calls": 0,
            "reflex_fallback_calls": 0,
            "full_fallback_calls": 0,
        }

    def run(self, input, **kwargs):
        self._task_text = str(input)
        self._first_run_step = len(self.workflow)
        self._reset_telemetry()
        return super().run(self._task_text, **kwargs)

    def after_agent_run(self) -> None:
        self.record_event(
            "controller_telemetry", status="ok", telemetry=dict(self.telemetry)
        )

    def chat_completion(self, messages, tools=None):
        current_workflow = Workflow()
        current_workflow.dag.update(
            list(self.workflow.dag.items())[self._first_run_step :]
        )
        snapshot = build_snapshot(
            self._toolsets, current_workflow, task_text=self._task_text
        )
        system_messages = [
            msg
            for msg in self._llm_compatible_messages(messages)
            if msg.get("role") == "system" and msg.get("content")
        ]
        if system_messages:
            snapshot["system_instructions"] = [
                msg["content"] for msg in system_messages
            ]
        operational_status = snapshot.get("operational_status") or {}
        allow_done = operational_status.get("can_finish", True) and any(
            call["outcome"] not in _FAILED_OUTCOMES
            for call in snapshot["recent_tool_calls"]
        )
        candidate_tools = {
            name: option
            for name, option in self._tool_options.items()
            if name in (self.tools_map or {})
            and (allow_done or name not in self.terminal_tool_names)
        }
        if (
            self._conditional_power_check_task is not None
            and self._task_text == self._conditional_power_check_task
            and "power_limit_w" in snapshot
            and snapshot["power_limit_w"] is None
        ):
            candidate_tools.pop("BuildingOperationsApp__get_power_budget_status", None)
        closeout_devices = closeout_device_ids_by_tool(candidate_tools, snapshot)
        if closeout_devices is not None:
            if not closeout_devices:
                raise EmptyMenuError(
                    "No available power control for devices still on at closeout"
                )
            snapshot["closeout_device_ids_by_tool"] = closeout_devices
            candidate_tools = {name: candidate_tools[name] for name in closeout_devices}
        menu_note = ""
        while candidate_tools or allow_done:
            question = build_tool_question(candidate_tools, allow_done=allow_done)
            question["instructions"] += (
                " Follow the task's requested checks and record them with actual tools."
                " Consider failed calls and verify the outcome before choosing done."
            )
            if closeout_devices is not None:
                question["instructions"] += (
                    " Closeout requires powering off the remaining listed devices."
                    " Choose a power control for one of those devices."
                )
            elif operational_status.get("can_finish") is True:
                question["instructions"] += (
                    " Operational blockers are clear. Verify the result and finish the task."
                )
            if menu_note:
                question["instructions"] += menu_note
            tool_name, tool_confidence = self._ask(
                snapshot, {"next_tool": question}
            )["next_tool"]
            if tool_name == DONE_OPTION:
                fallback = None
                if self.completion_guard_rejections >= _DONE_REFUSALS_BEFORE_FALLBACK:
                    fallback = self._fallback(
                        snapshot,
                        candidate_tools,
                        "done_refused_twice",
                        allow_done=allow_done,
                    )
                return self._as_message(
                    fallback or _Decision(DONE_OPTION, confidence=tool_confidence),
                    snapshot,
                )
            try:
                tool_args = self._decide_args(
                    snapshot, candidate_tools, tool_name, tool_confidence, allow_done
                )
            except EmptyMenuError as exc:
                self.record_event(
                    "jev_tool_unavailable", tool_name=tool_name, reason=str(exc)
                )
                snapshot.setdefault("unavailable_tools", {})[tool_name] = str(exc)
                del candidate_tools[tool_name]
                menu_note = (
                    f" {tool_name} is unavailable: {exc}. The option list changed;"
                    " select only from the current criteria and re-check the numbering."
                )
                continue
            return self._as_message(tool_args, snapshot)
        raise EmptyMenuError("No available Jev action has a usable argument menu")

    def _decide_args(
        self,
        snapshot: dict[str, Any],
        candidate_tools: Mapping[str, ToolOption],
        tool_name: str,
        tool_confidence: float,
        allow_done: bool,
    ) -> _Decision:
        tool_option = candidate_tools[tool_name]
        can_fallback = self.fallback_llm is not None
        reflex = can_fallback and self.hybrid_mode == "reflex"
        fill_tool_args = reflex and tool_confidence < self.fallback_confidence
        if fill_tool_args and tool_option.argument_definitions:
            fallback = self._fallback(
                {
                    **snapshot,
                    "selected_tool": tool_name,
                    "tool_confidence": tool_confidence,
                },
                candidate_tools,
                "low_tool_confidence",
                fixed_tool=tool_name,
            )
            if fallback is not None:
                return fallback

        arguments, arg_confidences = self._jev_args(snapshot, tool_option)
        action_confidence = min((tool_confidence, *arg_confidences))
        action = _Decision(tool_name, arguments, confidence=action_confidence)
        if not can_fallback or fill_tool_args:
            return action

        if not reflex and action_confidence < self.fallback_confidence:
            reason = "low_confidence"
        elif self._is_repeated(snapshot, tool_name, arguments):
            reason = "repeat_without_change"
        else:
            return action

        decision_state = {**snapshot, "jev_action": asdict(action)}
        fallback = self._fallback(
            decision_state, candidate_tools, reason, allow_done=allow_done
        )
        return fallback or action

    def _jev_args(
        self, snapshot: dict[str, Any], tool_option: ToolOption
    ) -> tuple[dict[str, Any], list[float]]:
        arguments: dict[str, Any] = {}
        confidences = []
        arg_names = tuple(arg.name for arg in tool_option.argument_definitions)
        groups = _ARG_GROUPS.get(tool_option.tool_name, ())
        if {name for group in groups for name in group} != set(arg_names):
            groups = tuple((name,) for name in arg_names)

        for group in groups:
            selected_arguments = dict(arguments)
            menus: dict[str, ArgMenu] = {}
            for name in group:
                candidates = ()
                if tool_option.tool_name in self.terminal_tool_names and name == "content":
                    candidates = (self._report(snapshot),)
                menu = build_arg_menu(
                    tool_option,
                    name,
                    snapshot,
                    selected_arguments=selected_arguments,
                    explicit_candidates=candidates,
                )
                if len(menu.values_by_option_id) == 1:
                    arguments[name] = next(iter(menu.values_by_option_id.values()))
                else:
                    menus[name] = menu
            if not menus:
                continue
            arg_state = {
                **snapshot,
                "selected_tool": tool_option.tool_name,
                "selected_arguments": dict(arguments),
            }
            questions = {name: menu.to_question() for name, menu in menus.items()}
            if tool_option.tool_name == "SystemApp__advance_time":
                duration_questions = [name for name in questions if name in _TIME_UNIT_SECONDS]
                if len(duration_questions) > 1:
                    for name in duration_questions:
                        questions[name]["instructions"] += (
                            " All duration fields are added together. Assign each part of "
                            "the intended duration to only one unit."
                        )
            answers = self._ask(arg_state, questions)
            for name, (choice, confidence) in answers.items():
                arguments[name] = menus[name].values_by_option_id[choice]
                confidences.append(confidence)
        return _normalize_time_arguments(tool_option.tool_name, arguments), confidences

    def _ask(
        self, state: dict[str, Any], questions: Mapping[str, ChoiceQuestion]
    ) -> dict[str, tuple[str, float]]:
        retrying = False
        while True:
            self._check_limits(timeout_seconds=self.run_wall_timeout_seconds)
            self.telemetry["jev_requests"] += 1
            question_id = next(iter(questions)) if len(questions) == 1 else None
            try:
                response = self.llm.system_one(state, questions)
                for question_id, question in questions.items():
                    answer = response.choices.get(question_id)
                    if answer is None or answer.choice not in question["criteria"]:
                        raise InvalidDecisionResponse(f"Invalid Jev choice for {question_id}")
                    confidence = answer.confidence
                    if type(confidence) not in (int, float) or not 0.0 <= confidence <= 1.0:
                        raise InvalidDecisionResponse(f"Invalid Jev confidence for {question_id}")
            except InvalidDecisionResponse as exc:
                if retrying:
                    raise
                self.record_event(
                    "jev_choice_retry",
                    question_id=question_id,
                    question_ids=list(questions),
                    reason=str(exc),
                )
                questions = {
                    name: {
                        **question,
                        "instructions": question["instructions"] + (
                            " The previous reply was invalid. Select exactly one option from "
                            "the current criteria and give a confidence between 0 and 1."
                        ),
                    }
                    for name, question in questions.items()
                }
                retrying = True
            else:
                break
        answers = {}
        for name in questions:
            answer = response.choices[name]
            self.record_event(
                "jev_choice",
                question_id=name,
                choice=answer.choice,
                confidence=answer.confidence,
                probabilities=getattr(answer, "probabilities", {}),
            )
            answers[name] = (answer.choice, float(answer.confidence))
        return answers

    def _fallback(
        self,
        snapshot: dict[str, Any],
        candidate_tools: Mapping[str, ToolOption],
        reason: str,
        *,
        fixed_tool: str | None = None,
        allow_done: bool = False,
    ) -> _Decision | None:
        if self.fallback_llm is None:
            return None
        self._check_limits(timeout_seconds=self.run_wall_timeout_seconds)
        strategy = "reflex" if fixed_tool is not None else "full"
        tool_names = {fixed_tool} if fixed_tool else candidate_tools.keys()
        schemas = [
            schema
            for schema in self.tool_schemas or []
            if schema["function"]["name"] in tool_names
        ]
        instruction = (
            f"Fill arguments for {fixed_tool} using its schema. Return one call to that tool."
            if fixed_tool
            else "Choose and return exactly one applicable tool call. "
            "Return a final report only when completion is allowed and supported by tool results."
        )
        closeout_devices = snapshot.get("closeout_device_ids_by_tool", {})
        if closeout_devices:
            instruction += (
                " Set power_on to false and choose a device_id listed for that tool "
                "in closeout_device_ids_by_tool."
            )
        messages = [
            {"role": "system", "content": instruction},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "state": snapshot,
                        "fallback_reason": reason,
                        "allow_done": allow_done,
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        self.telemetry["llm_fallback_calls"] += 1
        self.telemetry[f"{strategy}_fallback_calls"] += 1
        started_at = time.perf_counter()
        try:
            response = self.fallback_llm.chat_completion(
                messages, tools=schemas or None
            )
        except Exception as exc:  # noqa: BLE001 - keep the Jev path if the optional client fails.
            self.record_event(
                "jev_fallback",
                status="error",
                reason=reason,
                strategy=strategy,
                fixed_tool=fixed_tool,
                error_type=type(exc).__name__,
                http_status_code=getattr(exc, "status_code", None),
                wall_time_seconds=round(time.perf_counter() - started_at, 6),
            )
            return None

        wall_time_seconds = round(time.perf_counter() - started_at, 6)
        choices = getattr(response, "choices", None)
        choice = choices[0] if choices else None
        message = getattr(choice, "message", None)
        calls = getattr(message, "tool_calls", None) or []
        content = getattr(message, "content", None)
        decision = None
        rejection = {"rejection_reason": "no_tool_call"}
        if len(calls) == 1:
            function = getattr(calls[0], "function", None)
            tool_name = getattr(function, "name", None)
            if not isinstance(tool_name, str) or tool_name not in tool_names:
                rejection = {"rejection_reason": "tool_not_offered"}
            else:
                decision, rejection = self._parse_fallback(
                    candidate_tools[tool_name],
                    getattr(function, "arguments", None),
                    fixed_tool is not None,
                )
                allowed_ids = closeout_devices.get(tool_name)
                if decision is not None and allowed_ids is not None:
                    if decision.arguments.get("power_on") is not False:
                        rejection = {"rejection_reason": "closeout_requires_power_off"}
                    elif decision.arguments.get("device_id") not in allowed_ids:
                        rejection = {"rejection_reason": "closeout_device_not_allowed"}
                    if rejection:
                        decision = None
        elif len(calls) > 1:
            rejection = {"rejection_reason": "multiple_tool_calls"}
        elif (
            fixed_tool is None
            and allow_done
            and isinstance(content, str)
            and content.strip()
        ):
            decision = _Decision(DONE_OPTION, source="llm", content=content)
            rejection = {}
        self.record_event(
            "jev_fallback",
            status="ok" if decision else "rejected",
            reason=reason,
            strategy=strategy,
            fixed_tool=fixed_tool,
            tool_call_count=len(calls),
            finish_reason=getattr(choice, "finish_reason", None),
            wall_time_seconds=wall_time_seconds,
            **rejection,
        )
        return decision

    @staticmethod
    def _parse_fallback(
        tool: ToolOption, raw_arguments: str | None, fill_only: bool
    ) -> tuple[_Decision | None, dict[str, str]]:
        try:
            arguments = json.loads(raw_arguments)
        except (TypeError, ValueError):
            return None, {"rejection_reason": "invalid_arguments_json"}
        definitions = {arg.name: arg for arg in tool.argument_definitions}
        if not isinstance(arguments, dict):
            return None, {"rejection_reason": "arguments_not_object"}
        if arguments.keys() - definitions.keys():
            return None, {"rejection_reason": "unexpected_argument"}
        for name, arg in definitions.items():
            if name not in arguments:
                if not arg.has_default:
                    return None, {
                        "rejection_reason": "missing_required_argument",
                        "argument_name": name,
                    }
                continue
            value = arguments[name]
            if not (
                _is_valid(value, arg.json_schema or {})
                or (value is None and arg.has_default and arg.default is None)
            ):
                return None, {
                    "rejection_reason": "invalid_argument_value",
                    "argument_name": name,
                }
        return (
            _Decision(
                tool.tool_name, arguments, source="llm_arguments" if fill_only else "llm"
            ),
            {},
        )

    @staticmethod
    def _is_repeated(
        snapshot: dict[str, Any], tool_name: str, arguments: dict[str, Any]
    ) -> bool:
        last_calls = snapshot["recent_tool_calls"][-2:]
        if len(last_calls) != 2 or any(
            call["tool_name"] != tool_name or call["arguments"] != arguments
            for call in last_calls
        ):
            return False
        first, second = last_calls
        if all(call["outcome"] in _FAILED_OUTCOMES for call in last_calls):
            return True
        results = [
            {key: value for key, value in result.items() if key != "event_id"}
            if isinstance(result, dict)
            else result
            for result in (first["result"], second["result"])
        ]
        return results[0] == results[1]

    @staticmethod
    def _report(snapshot: dict[str, Any]) -> str:
        lines = [
            f"{call['tool_name']} ({call['outcome']}): "
            + json.dumps(call["result"], ensure_ascii=False)[:350]
            for call in snapshot["recent_tool_calls"]
        ]
        return (
            "近期工具结果：\n" + "\n".join(lines) if lines else "当前没有工具执行记录。"
        )

    def _as_message(
        self, decision: _Decision, snapshot: dict[str, Any]
    ) -> SimpleNamespace:
        self.record_event(
            "jev_action",
            tool_name=decision.tool_name,
            source=decision.source,
            arguments=decision.arguments,
            confidence=decision.confidence,
        )
        if decision.tool_name == DONE_OPTION:
            content = decision.content or self._report(snapshot)
            self.messages.messages.append({"role": "assistant", "content": content})
            return SimpleNamespace(role="assistant", content=content, tool_calls=[])
        call_id = f"jev_call_{self.llm_turn_count + 1}"
        arguments = json.dumps(decision.arguments, ensure_ascii=False, allow_nan=False)
        function = {"name": decision.tool_name, "arguments": arguments}
        self.messages.messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": call_id, "type": "function", "function": function}
                ],
            }
        )
        call = SimpleNamespace(
            id=call_id, type="function", function=SimpleNamespace(**function)
        )
        return SimpleNamespace(role="assistant", content=None, tool_calls=[call])
