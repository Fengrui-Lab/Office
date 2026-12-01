"""Domain events, deterministic scheduling, and event classification.

The execution engine is available from smartoffice.events.engine. Keep it out of
these eager exports so event types remain independent of application startup.
"""

from smartoffice.events.event_queue import (
    BuildingEventQueue,
    ScheduledBuildingEvent,
)
from smartoffice.events.trigger_policy import (
    BuildingTriggerPolicy,
    TriggerDecision,
)
from smartoffice.events.types import BuildingEvent, BuildingEventType

__all__ = [
    "BuildingEvent",
    "BuildingEventQueue",
    "BuildingEventType",
    "BuildingTriggerPolicy",
    "ScheduledBuildingEvent",
    "TriggerDecision",
]
