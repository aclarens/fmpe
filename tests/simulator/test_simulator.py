import random
import threading

import pytest

from services.planner.config import SatelliteConfig
from services.planner.models import (
    ExecutionEvent,
    MissionPlanMessage,
    ScheduledCapture,
)
from services.simulator.engine import DEFAULT_ERROR_REASON, OrbitExecutionEngine
from services.simulator.main import run_worker


def _plan(
    captures: list[tuple[str, str, int, float]],
    failure_probability: float = 0.0,
    random_seed: int = 42,
) -> MissionPlanMessage:
    return MissionPlanMessage(
        simulation_id="sim-test01",
        omega=1.0,
        failure_probability=failure_probability,
        random_seed=random_seed,
        satellites=[
            SatelliteConfig(satellite_id="sat_alpha", start_theta=0.0),
            SatelliteConfig(satellite_id="sat_bravo", start_theta=180.0),
        ],
        captures=[
            ScheduledCapture(
                request_id=req_id,
                target_name=f"target_{req_id}",
                target_theta=theta,
                priority=1,
                satellite_id=sat_id,
                tick=tick,
                capture_theta=theta,
            )
            for req_id, sat_id, tick, theta in captures
        ],
    )


def test_executes_captures_in_tick_order_and_emits_started_then_completed():
    plan = _plan(
        [
            ("req_late", "sat_bravo", 200, 20.0),
            ("req_early", "sat_alpha", 10, 10.0),
        ],
        failure_probability=0.0,
    )
    events: list[ExecutionEvent] = []
    OrbitExecutionEngine(tick_delay_seconds=0.0).execute_plan(plan, events.append)

    assert [(e.request_id, e.event_type) for e in events] == [
        ("req_early", "CAPTURE_STARTED"),
        ("req_early", "CAPTURE_COMPLETED"),
        ("req_late", "CAPTURE_STARTED"),
        ("req_late", "CAPTURE_COMPLETED"),
    ]
    assert events[1].result == "SUCCESS"
    assert events[1].error_reason is None
    assert events[1].completed_at_timestamp is not None
    assert events[3].attempted_at_theta == pytest.approx(20.0)


def test_failure_probability_one_sets_error_reason():
    plan = _plan([("req_fail", "sat_alpha", 10, 10.0)], failure_probability=1.0)
    events: list[ExecutionEvent] = []
    OrbitExecutionEngine().execute_plan(plan, events.append)

    completed = events[1]
    assert completed.event_type == "CAPTURE_COMPLETED"
    assert completed.result == "FAILURE"
    assert completed.error_reason == DEFAULT_ERROR_REASON


def test_random_seed_makes_failures_reproducible():
    captures = [(f"req_{i}", "sat_alpha", i * 20, float(i * 20)) for i in range(1, 10)]
    plan_a = _plan(captures, failure_probability=0.5, random_seed=42)
    plan_b = _plan(captures, failure_probability=0.5, random_seed=42)

    events_a: list[ExecutionEvent] = []
    events_b: list[ExecutionEvent] = []

    engine = OrbitExecutionEngine()
    engine.execute_plan(plan_a, events_a.append)
    random.seed(999)  # cambiar el random global no debe afectar la corrida
    engine.execute_plan(plan_b, events_b.append)

    results_a = [e.result for e in events_a if e.event_type == "CAPTURE_COMPLETED"]
    results_b = [e.result for e in events_b if e.event_type == "CAPTURE_COMPLETED"]
    assert results_a == results_b
    assert "FAILURE" in results_a and "SUCCESS" in results_a


def test_graceful_shutdown_stops_execution_early():
    plan = _plan(
        [
            ("req_1", "sat_alpha", 10, 10.0),
            ("req_2", "sat_alpha", 50, 50.0),
        ],
        failure_probability=0.0,
    )
    stop_event = threading.Event()
    events: list[ExecutionEvent] = []

    def on_event(event: ExecutionEvent) -> None:
        events.append(event)
        if event.event_type == "CAPTURE_COMPLETED":
            stop_event.set()

    OrbitExecutionEngine().execute_plan(plan, on_event, stop_event=stop_event)

    assert [e.request_id for e in events] == ["req_1", "req_1"]


def test_worker_consumes_plan_publishes_events_and_acks():
    plan = _plan([("req_1", "sat_alpha", 10, 10.0)], failure_probability=0.0)
    stop_event = threading.Event()

    class FakeSimulatorBroker:
        def __init__(self) -> None:
            self.pending = [("msg-1", plan)]
            self.published: list[ExecutionEvent] = []
            self.acked: list[str] = []

        def read_plans(self, block_ms: int = 500, count: int = 1):
            if not self.pending:
                stop_event.set()
                return []
            return [self.pending.pop(0)]

        def publish_event(self, event: ExecutionEvent) -> str:
            self.published.append(event)
            return f"ev-{len(self.published)}"

        def ack_plan(self, message_id: str) -> None:
            self.acked.append(message_id)

    broker = FakeSimulatorBroker()
    run_worker(broker=broker, engine=OrbitExecutionEngine(), stop_event=stop_event)

    assert len(broker.published) == 2
    assert broker.acked == ["msg-1"]


def test_engine_uses_per_satellite_omega_and_slowest_orbit_horizon():
    plan = MissionPlanMessage(
        simulation_id="sim-var01",
        omega=1.0,
        failure_probability=0.0,
        random_seed=42,
        satellites=[
            SatelliteConfig(satellite_id="sat_slow", start_theta=0.0, omega=0.5),
            SatelliteConfig(satellite_id="sat_fast", start_theta=180.0, omega=1.5),
        ],
        captures=[
            ScheduledCapture(
                request_id="req_fast",
                target_name="fast_target",
                target_theta=195.0,
                priority=1,
                satellite_id="sat_fast",
                tick=10,
                capture_theta=195.0,
            ),
            ScheduledCapture(
                request_id="req_slow",
                target_name="slow_target",
                target_theta=200.0,
                priority=1,
                satellite_id="sat_slow",
                tick=400,
                capture_theta=200.0,
            ),
        ],
    )
    events: list[ExecutionEvent] = []
    OrbitExecutionEngine(tick_delay_seconds=0.0).execute_plan(plan, events.append)

    completed = {
        e.request_id: e for e in events if e.event_type == "CAPTURE_COMPLETED"
    }
    assert completed["req_fast"].attempted_at_theta == pytest.approx(195.0)
    assert completed["req_slow"].attempted_at_theta == pytest.approx(200.0)
