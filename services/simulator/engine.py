import random
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from services.planner.models import (
    ExecutionEvent,
    MissionPlanMessage,
    ScheduledCapture,
)
from services.planner.scheduler import satellite_position, simulation_tick_count

DEFAULT_ERROR_REASON = "OPTICAL_PAYLOAD_LOCK_TIMEOUT"


def _pause(seconds: float, stop_event: threading.Event | None) -> None:
    if seconds <= 0:
        return
    if stop_event is not None:
        stop_event.wait(seconds)
    else:
        time.sleep(seconds)


class OrbitExecutionEngine:
    def __init__(self, tick_delay_seconds: float = 0.0) -> None:
        self.tick_delay_seconds = tick_delay_seconds

    def execute_plan(
        self,
        plan: MissionPlanMessage,
        on_event: Callable[[ExecutionEvent], Any],
        stop_event: threading.Event | None = None,
    ) -> None:
        # generador propio por corrida para repetir los mismos fallos con el mismo seed
        rng = random.Random(plan.random_seed)
        sat_start_theta = {
            sat.satellite_id: sat.start_theta for sat in plan.satellites
        }
        sat_omega = {
            sat.satellite_id: (sat.omega if sat.omega is not None else plan.omega)
            for sat in plan.satellites
        }

        captures_by_tick: dict[int, list[ScheduledCapture]] = defaultdict(list)
        ordered_captures = sorted(
            plan.captures,
            key=lambda c: (c.tick, c.satellite_id, c.request_id),
        )
        for capture in ordered_captures:
            captures_by_tick[capture.tick].append(capture)

        total_ticks = simulation_tick_count(plan.satellites, plan.omega)

        for tick in range(total_ticks):
            if stop_event is not None and stop_event.is_set():
                break

            tick_captures = captures_by_tick.get(tick, [])
            for capture in tick_captures:
                if stop_event is not None and stop_event.is_set():
                    break

                position = satellite_position(
                    sat_start_theta[capture.satellite_id],
                    tick,
                    sat_omega[capture.satellite_id],
                )

                started = ExecutionEvent(
                    event_type="CAPTURE_STARTED",
                    simulation_id=plan.simulation_id,
                    request_id=capture.request_id,
                    satellite_id=capture.satellite_id,
                    attempted_at_theta=position,
                )
                on_event(started)

                _pause(self.tick_delay_seconds, stop_event)

                failed = rng.random() < plan.failure_probability
                completed = ExecutionEvent(
                    event_type="CAPTURE_COMPLETED",
                    simulation_id=plan.simulation_id,
                    request_id=capture.request_id,
                    satellite_id=capture.satellite_id,
                    attempted_at_theta=position,
                    result="FAILURE" if failed else "SUCCESS",
                    completed_at_timestamp=datetime.now(UTC),
                    error_reason=DEFAULT_ERROR_REASON if failed else None,
                )
                on_event(completed)

            if not tick_captures:
                _pause(self.tick_delay_seconds, stop_event)
