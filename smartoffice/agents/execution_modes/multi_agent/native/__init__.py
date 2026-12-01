"""Building supervisor, room workers, routing, and bounded delegation."""

_ROOM_AGENT_EXPORTS = {
    "DEFAULT_ROOM_TOOL_NAMES",
    "ROOM_AGENT_SYSTEM_PROMPT",
    "RoomAgentDefinition",
    "RoomAgentRegistry",
    "RoomAgentSession",
    "RoomContextApp",
    "RoomScopedToolset",
    "RoomScopeViolation",
    "resolve_event_room_ids",
}

_SUPERVISOR_AGENT_EXPORTS = {
    "DEFAULT_SUPERVISOR_APP_NAMES",
    "SUPERVISOR_COORDINATION_PROMPT",
    "SUPERVISOR_SYSTEM_PROMPT",
    "BuildingMultiAgentSystem",
    "BuildingSupervisorAgent",
    "RoomAgentManagerApp",
    "RoomEventRoute",
    "RoomEventRouter",
    "build_building_multi_agent_system",
    "select_supervisor_toolsets",
}


def __getattr__(name: str):
    """Load Agent implementations only when their public names are requested."""
    if name in _ROOM_AGENT_EXPORTS:
        from smartoffice.agents.execution_modes.multi_agent.native import room_agents

        return getattr(room_agents, name)
    if name in _SUPERVISOR_AGENT_EXPORTS:
        from smartoffice.agents.execution_modes.multi_agent.native import supervisor_agent

        return getattr(supervisor_agent, name)
    raise AttributeError(name)

__all__ = [
    "DEFAULT_ROOM_TOOL_NAMES",
    "DEFAULT_SUPERVISOR_APP_NAMES",
    "ROOM_AGENT_SYSTEM_PROMPT",
    "SUPERVISOR_COORDINATION_PROMPT",
    "SUPERVISOR_SYSTEM_PROMPT",
    "BuildingMultiAgentSystem",
    "BuildingSupervisorAgent",
    "RoomAgentDefinition",
    "RoomAgentManagerApp",
    "RoomAgentRegistry",
    "RoomAgentSession",
    "RoomContextApp",
    "RoomEventRoute",
    "RoomEventRouter",
    "RoomScopeViolation",
    "RoomScopedToolset",
    "build_building_multi_agent_system",
    "resolve_event_room_ids",
    "select_supervisor_toolsets",
]
