import threading
from uuid import uuid4

from services.planner.config import ConstellationConfig
from services.planner.models import (
    TERMINAL_STATUSES,
    CaptureRequestCreate,
    CaptureResponse,
    CaptureStatus,
    ExecutionEvent,
    MissionPlanMessage,
    ScheduleResult,
)
from services.planner.repository import (
    ConflictError,
    _row_to_capture_response,
    _same_payload,
)
from services.planner.scheduler import build_schedule


class InMemoryPlannerRepository:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active_sim: str | None = None
        self.rows: dict[str, dict] = {}
        self.healthy = True

    def create_or_get_capture(self, request: CaptureRequestCreate) -> CaptureResponse:
        with self._lock:
            existing = self.rows.get(request.request_id)
            if existing is not None:
                if not _same_payload(existing, request):
                    raise ConflictError("Duplicate request_id with different payload.")
                return _row_to_capture_response(existing)
            if self.active_sim is not None:
                raise ConflictError("Simulation run is active.")

            row = {
                **request.model_dump(),
                "status": CaptureStatus.QUEUED,
                "simulation_id": None,
                "assigned_satellite": None,
                "attempted_at_theta": None,
                "completed_at_timestamp": None,
                "error_reason": None,
            }
            self.rows[request.request_id] = row
            return _row_to_capture_response(row)

    def get_capture(self, request_id: str) -> CaptureResponse | None:
        with self._lock:
            row = self.rows.get(request_id)
            return _row_to_capture_response(row) if row is not None else None

    def start_simulation(
        self, config: ConstellationConfig
    ) -> tuple[str, ScheduleResult]:
        with self._lock:
            if self.active_sim is not None:
                raise ConflictError("A simulation run is already active.")

            queued = [
                CaptureRequestCreate.model_validate(row)
                for row in sorted(self.rows.values(), key=lambda r: r["request_id"])
                if row["status"] == CaptureStatus.QUEUED
            ]
            sim_id = f"sim-{uuid4().hex[:8]}"
            result = build_schedule(queued, config)

            for item in result.scheduled:
                self.rows[item.request_id].update(
                    status=CaptureStatus.SCHEDULED,
                    simulation_id=sim_id,
                    assigned_satellite=item.satellite_id,
                )
            for req_id in result.rejected_request_ids:
                self.rows[req_id].update(status=CaptureStatus.REJECTED, simulation_id=sim_id)

            if result.scheduled:
                self.active_sim = sim_id
            return sim_id, result

    def revert_simulation(self, simulation_id: str) -> None:
        with self._lock:
            for row in self.rows.values():
                if row["simulation_id"] == simulation_id:
                    row.update(
                        status=CaptureStatus.QUEUED,
                        simulation_id=None,
                        assigned_satellite=None,
                    )
            if self.active_sim == simulation_id:
                self.active_sim = None

    def apply_execution_event(self, event: ExecutionEvent) -> tuple[bool, bool]:
        with self._lock:
            row = self.rows.get(event.request_id)
            if (
                row is None
                or row["simulation_id"] != event.simulation_id
                or row["status"] in TERMINAL_STATUSES
            ):
                return False, False

            applied = False
            simulation_completed = False

            if event.event_type == "CAPTURE_STARTED" and row["status"] == CaptureStatus.SCHEDULED:
                row.update(
                    status=CaptureStatus.IN_PROGRESS,
                    attempted_at_theta=event.attempted_at_theta,
                )
                applied = True
            elif event.event_type == "CAPTURE_COMPLETED":
                final = (
                    CaptureStatus.SUCCEEDED
                    if event.result == "SUCCESS"
                    else CaptureStatus.FAILED
                )
                row.update(
                    status=final,
                    attempted_at_theta=event.attempted_at_theta,
                    completed_at_timestamp=event.completed_at_timestamp,
                    error_reason=event.error_reason,
                )
                applied = True
                sim_id = row["simulation_id"]
                remaining = sum(
                    1
                    for r in self.rows.values()
                    if r["simulation_id"] == sim_id
                    and r["status"] in (CaptureStatus.SCHEDULED, CaptureStatus.IN_PROGRESS)
                )
                if remaining == 0 and self.active_sim == sim_id:
                    self.active_sim = None
                    simulation_completed = True

            return applied, simulation_completed

    def is_healthy(self) -> bool:
        return self.healthy


class FakeMissionBroker:
    def __init__(self) -> None:
        self.published_plans: list[MissionPlanMessage] = []
        self.fail_publish = False
        self.healthy = True

    def publish_plan(self, plan: MissionPlanMessage) -> str:
        if self.fail_publish:
            raise RuntimeError("Redis unavailable")
        self.published_plans.append(plan)
        return f"msg-{len(self.published_plans)}"

    def is_healthy(self) -> bool:
        return self.healthy
