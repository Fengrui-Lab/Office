"""Building event contracts independent of application and Agent packages."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class BuildingEventType(str, Enum):
    SCHEDULE_CREATED = "schedule_created"
    SCHEDULE_CHANGED = "schedule_changed"
    SCHEDULE_CANCELLED = "schedule_cancelled"
    MEETING_PREPARATION_DUE = "meeting_preparation_due"
    MEETING_STARTED = "meeting_started"
    MEETING_ENDED = "meeting_ended"
    ENVIRONMENT_CHECK_DUE = "environment_check_due"
    MEETING_DELAYED = "meeting_delayed"
    MEETING_ENDED_EARLY = "meeting_ended_early"
    RESOURCE_RESERVED = "resource_reserved"
    RESOURCE_RELEASED = "resource_released"
    PERSON_ARRIVED = "person_arrived"
    PERSON_LEFT = "person_left"
    OCCUPANCY_CHANGED = "occupancy_changed"
    DEVICE_STATE_CHANGED = "device_state_changed"
    PRINT_REQUEST_ADDED = "print_request_added"
    PRINT_JOB_SUBMITTED = "print_job_submitted"
    PRINT_JOB_COMPLETED = "print_job_completed"
    DEVICE_FAILED = "device_failed"
    SENSOR_UPDATED = "sensor_updated"
    COMFORT_THRESHOLD_VIOLATED = "comfort_threshold_violated"
    AIR_QUALITY_THRESHOLD_VIOLATED = "air_quality_threshold_violated"
    THRESHOLD_RECOVERED = "threshold_recovered"
    MANUAL_OVERRIDE = "manual_override"


@dataclass(frozen=True)
class BuildingEvent:
    event_id: str
    event_type: BuildingEventType
    occurred_at: datetime
    source: str
    subject_id: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    parent_event_id: str | None = None
