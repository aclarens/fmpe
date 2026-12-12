"""Capa de servicio (casos de uso) para planner-service.

Orquesta repositorio (PostgreSQL), broker (Redis Streams) y configuración,
manteniendo los endpoints de FastAPI chicos y fáciles de leer.
"""

import logging

from services.planner.config import ConstellationConfig
from services.planner.models import (
    CaptureRequestCreate,
    CaptureResponse,
    ExecutionEvent,
    MissionPlanMessage,
    SimulationResponse,
)
from services.planner.repository import NotFoundError

logger = logging.getLogger(__name__)


class BrokerUnavailableError(Exception):
    """Se lanza si falla el despacho del plan hacia Redis Streams (503)."""


class PlannerService:
    """Coordina la recepción de capturas, el disparo de corridas y los eventos."""

    def __init__(self, repository, broker, config: ConstellationConfig) -> None:
        self.repository = repository
        self.broker = broker
        self.config = config

    def submit_capture(self, request: CaptureRequestCreate) -> CaptureResponse:
        """Registra una captura nueva o devuelve la existente si es un reintento idempotente."""
        return self.repository.create_or_get_capture(request)

    def get_capture(self, request_id: str) -> CaptureResponse:
        """Consulta el estado actual de una captura o lanza 404 si no existe."""
        capture = self.repository.get_capture(request_id)
        if capture is None:
            raise NotFoundError(f"Capture request '{request_id}' not found.")
        return capture

    def start_simulation(self) -> SimulationResponse:
        """Planifica las capturas encoladas y despacha el plan completo una sola vez."""
        simulation_id, schedule = self.repository.start_simulation(self.config)

        if schedule.scheduled:
            plan = MissionPlanMessage(
                simulation_id=simulation_id,
                omega=self.config.omega,
                failure_probability=self.config.failure_probability,
                random_seed=self.config.random_seed,
                satellites=self.config.satellites,
                captures=schedule.scheduled,
            )
            try:
                self.broker.publish_plan(plan)
            except Exception as exc:
                logger.exception("Failed to dispatch mission plan %s to Redis.", simulation_id)
                self.repository.revert_simulation(simulation_id)
                raise BrokerUnavailableError(
                    "Could not dispatch mission plan to execution broker."
                ) from exc

        status = "ACTIVE" if schedule.scheduled else "COMPLETED"
        return SimulationResponse(
            simulation_id=simulation_id,
            status=status,
            scheduled_count=len(schedule.scheduled),
            rejected_count=len(schedule.rejected_request_ids),
        )

    def handle_execution_event(self, event: ExecutionEvent) -> None:
        """Procesa un evento de inicio o finalización enviado por el simulador."""
        self.repository.apply_execution_event(event)

    def check_health(self) -> dict[str, bool]:
        """Devuelve el estado de conectividad de PostgreSQL y Redis."""
        return {
            "postgres": self.repository.is_healthy(),
            "redis": self.broker.is_healthy(),
        }
