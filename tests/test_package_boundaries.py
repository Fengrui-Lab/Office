"""Architectural boundaries and cold imports after package reorganization."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "smartoffice"

# The shared Engine entry point coordinates these runtime interfaces.
ENGINE_RUNTIME_IMPORTS = frozenset(
    {
        "smartoffice.agents.common.toolset_builder",
        "smartoffice.acps.apps.system",
        "smartoffice.scenarios.evaluation.validation_result",
        "smartoffice.acps.apps.building_world.metrics",
    }
)


@pytest.mark.parametrize(
    ("layer", "forbidden"),
    [
        ("shared", ("smartoffice.agents", "smartoffice.scenarios", "smartoffice.acps", "smartoffice.environment", "smartoffice.visualization")),
        ("agents", ("smartoffice.scenarios", "smartoffice.visualization")),
        ("acps", ("smartoffice.agents", "smartoffice.scenarios", "smartoffice.visualization")),
        ("environment", ("smartoffice.agents", "smartoffice.scenarios", "smartoffice.visualization")),
    ],
)
def test_lower_layers_do_not_import_scenario_or_ui_implementations(layer, forbidden):
    violations = []
    for path in (PACKAGE_ROOT / layer).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules = []
            if isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            elif isinstance(node, ast.Import):
                modules = [item.name for item in node.names]
            for module in modules:
                if path == PACKAGE_ROOT / "shared" / "engine.py" and module in ENGINE_RUNTIME_IMPORTS:
                    continue
                if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden):
                    violations.append(f"{path.relative_to(PACKAGE_ROOT)}:{node.lineno}: {module}")
    assert violations == []


def test_environment_events_import_without_app_or_agent_initialization():
    code = """
import sys
from smartoffice.environment.events import (
    BuildingEvent, BuildingEventQueue, BuildingEventType, BuildingTriggerPolicy,
)
assert not any(name.startswith((
    'smartoffice.agents', 'smartoffice.scenarios', 'smartoffice.acps.apps',
)) for name in sys.modules)
from smartoffice.acps.apps.building_world.types import (
    BuildingEvent as AppEvent, BuildingEventType as AppEventType,
)
assert AppEvent is BuildingEvent
assert AppEventType is BuildingEventType
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PACKAGE_ROOT.parent,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_shared_modules_import_without_loading_application_layers():
    code = """
import importlib
import sys
for module in ('workflow', 'time_manager', 'tool_utils', 'types', 'type_utils', 'utils'):
    importlib.import_module('smartoffice.shared.' + module)
assert not any(name.startswith((
    'smartoffice.agents', 'smartoffice.scenarios',
    'smartoffice.acps', 'smartoffice.environment', 'smartoffice.visualization',
)) for name in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PACKAGE_ROOT.parent,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
