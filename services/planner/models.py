from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from services.planner.config import SatelliteConfig


class CaptureStatus(StrEnum):
    QUEUED = "QUEUED"
    SCHEDULED = "SCHEDULED"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"


TERMINAL_STATUSES: frozenset[CaptureStatus] = frozenset(
    {
        CaptureStatus.SUCCEEDED,
        CaptureStatus.FAILED,
        CaptureStatus.REJECTED,
    }
)


class CaptureRequestCreate(BaseModel):
    request_id: str = Field(min_length=1)
    target_name: str = Field(min_length=1)
    target_theta: float = Field(ge=0.0, lt=360.0)
    priority: int = Field(ge=1)


class ExecutionDetails(BaseModel):
    attempted_at_theta: float | None = None
    completed_at_timestamp: datetime | None = None
    error_reason: str | None = None


class CaptureResponse(BaseModel):
    request_id: str
    status: CaptureStatus
    assigned_satellite: str | None = None
    execution_details: ExecutionDetails | None = None


class ScheduledCapture(BaseModel):
    request_id: str
    target_name: str
    target_theta: float
    priority: int
    satellite_id: str
    tick: int = Field(ge=0)
    capture_theta: float = Field(ge=0.0, lt=360.0)


class ScheduleResult(BaseModel):
    scheduled: list[ScheduledCapture]
    rejected_request_ids: list[str]


class SimulationResponse(BaseModel):
    simulation_id: str
    status: Literal["ACTIVE", "COMPLETED"]
    scheduled_count: int = Field(ge=0)
    rejected_count: int = Field(ge=0)


class MissionPlanMessage(BaseModel):
    simulation_id: str
    omega: float = Field(gt=0.0)
    failure_probability: float = Field(ge=0.0, le=1.0)
    random_seed: int
    satellites: list[SatelliteConfig]
    captures: list[ScheduledCapture]


class ExecutionEvent(BaseModel):
    event_type: Literal["CAPTURE_STARTED", "CAPTURE_COMPLETED"]
    simulation_id: str
    request_id: str
    satellite_id: str
    attempted_at_theta: float = Field(ge=0.0, lt=360.0)
    result: Literal["SUCCESS", "FAILURE"] | None = None
    completed_at_timestamp: datetime | None = None
    error_reason: str | None = None
