"""Modelos Pydantic de dominio y API para planner-service."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from services.planner.config import SatelliteConfig


class CaptureStatus(StrEnum):
    """Estados del ciclo de vida de una solicitud de captura."""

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
    """Payload de entrada para POST /api/v1/captures."""

    request_id: str = Field(min_length=1)
    target_name: str = Field(min_length=1)
    target_theta: float = Field(ge=0.0, lt=360.0)
    priority: int = Field(ge=1)


class ExecutionDetails(BaseModel):
    """Detalles de ejecución completados cuando se intenta la captura."""

    attempted_at_theta: float | None = None
    completed_at_timestamp: datetime | None = None
    error_reason: str | None = None


class CaptureResponse(BaseModel):
    """Modelo público devuelto por los endpoints POST y GET de capturas."""

    model_config = ConfigDict(from_attributes=True)

    request_id: str
    status: CaptureStatus
    assigned_satellite: str | None = None
    execution_details: ExecutionDetails | None = None


class ScheduledCapture(BaseModel):
    """Asignación individual dentro de un plan de misión."""

    request_id: str
    target_name: str
    target_theta: float
    priority: int
    satellite_id: str
    tick: int = Field(ge=0)
    capture_theta: float = Field(ge=0.0, lt=360.0)


class ScheduleResult(BaseModel):
    """Resultado completo del planificador orbital para una órbita."""

    scheduled: list[ScheduledCapture]
    rejected_request_ids: list[str]


class SimulationResponse(BaseModel):
    """Respuesta de POST /api/v1/simulations al iniciar una corrida."""

    simulation_id: str
    status: Literal["ACTIVE", "COMPLETED"]
    scheduled_count: int = Field(ge=0)
    rejected_count: int = Field(ge=0)


class MissionPlanMessage(BaseModel):
    """Plan completo que planner-service despacha una sola vez al simulador."""

    simulation_id: str
    omega: float = Field(gt=0.0)
    failure_probability: float = Field(ge=0.0, le=1.0)
    random_seed: int
    satellites: list[SatelliteConfig]
    captures: list[ScheduledCapture]


class ExecutionEvent(BaseModel):
    """Evento enviado por orbit-execution-service al iniciar o completar una captura."""

    event_type: Literal["CAPTURE_STARTED", "CAPTURE_COMPLETED"]
    simulation_id: str
    request_id: str
    satellite_id: str
    attempted_at_theta: float = Field(ge=0.0, lt=360.0)
    result: Literal["SUCCESS", "FAILURE"] | None = None
    completed_at_timestamp: datetime | None = None
    error_reason: str | None = None
