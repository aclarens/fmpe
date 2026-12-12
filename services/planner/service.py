import logging
from typing import Any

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
    pass


class PlannerService:
    def __init__(
        self, repository: Any, broker: Any, config: ConstellationConfig
    ) -> None:
        self.repository = repository
        self.broker = broker
        self.config = config

    def submit_capture(self, request: CaptureRequestCreate) -> CaptureResponse:
        return self.repository.create_or_get_capture(request)

    def get_capture(self, request_id: str) -> CaptureResponse:
        capture = self.repository.get_capture(request_id)
        if capture is None:
            raise NotFoundError(f"Capture request '{request_id}' not found.")
        return capture

    def start_simulation(self) -> SimulationResponse:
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
                logger.exception(
                    "Failed to dispatch mission plan %s to Redis.", simulation_id
                )
                self.repository.revert_simulation(simulation_id)
                raise BrokerUnavailableError(
                    "Could not dispatch mission plan to execution broker."
                ) from exc

        return SimulationResponse(
            simulation_id=simulation_id,
            status="ACTIVE" if schedule.scheduled else "COMPLETED",
            scheduled_count=len(schedule.scheduled),
            rejected_count=len(schedule.rejected_request_ids),
        )

    def handle_execution_event(self, event: ExecutionEvent) -> None:
        self.repository.apply_execution_event(event)

    def check_health(self) -> dict[str, bool]:
        return {
            "postgres": self.repository.is_healthy(),
            "redis": self.broker.is_healthy(),
        }
