import logging
import time
from typing import Any

from services.planner.config import ConstellationConfig
from services.planner.metrics import (
    ACTIVE_SIMULATION,
    CAPTURE_OUTCOMES_TOTAL,
    CAPTURES_REJECTED_TOTAL,
    CAPTURES_SCHEDULED_TOTAL,
    SCHEDULE_DURATION,
    SIMULATION_RUNS_TOTAL,
)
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
        start = time.perf_counter()
        simulation_id, schedule = self.repository.start_simulation(self.config)
        SCHEDULE_DURATION.observe(time.perf_counter() - start)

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

        SIMULATION_RUNS_TOTAL.inc()
        CAPTURES_SCHEDULED_TOTAL.inc(len(schedule.scheduled))
        CAPTURES_REJECTED_TOTAL.inc(len(schedule.rejected_request_ids))
        ACTIVE_SIMULATION.set(1 if schedule.scheduled else 0)

        return SimulationResponse(
            simulation_id=simulation_id,
            status="ACTIVE" if schedule.scheduled else "COMPLETED",
            scheduled_count=len(schedule.scheduled),
            rejected_count=len(schedule.rejected_request_ids),
        )

    def handle_execution_event(self, event: ExecutionEvent) -> None:
        applied, simulation_completed = self.repository.apply_execution_event(event)
        if applied and event.event_type == "CAPTURE_COMPLETED":
            CAPTURE_OUTCOMES_TOTAL.labels(
                result=event.result or "UNKNOWN",
                error_reason=event.error_reason or "none",
            ).inc()
        if simulation_completed:
            ACTIVE_SIMULATION.set(0)

    def check_health(self) -> dict[str, bool]:
        return {
            "postgres": self.repository.is_healthy(),
            "redis": self.broker.is_healthy(),
        }
