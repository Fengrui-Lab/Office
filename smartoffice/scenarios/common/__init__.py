"""Reusable scenario lifecycle, registration, and dynamic-event primitives."""

from smartoffice.scenarios.common.registry import (
    get_scenario_class,
    list_scenarios,
    register_scenario,
)
from smartoffice.scenarios.common.scenario import Scenario

__all__ = ["Scenario", "get_scenario_class", "list_scenarios", "register_scenario"]
