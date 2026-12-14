from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from services.planner.config import (
    ConstellationConfig,
    SatelliteConfig,
    load_constellation_config,
)
from services.planner.main import create_app, get_planner_service
from services.planner.models import ExecutionEvent
from services.planner.service import PlannerService
from tests.planner.fakes import FakeMissionBroker, InMemoryPlannerRepository


def _make_app(config: ConstellationConfig | None = None):
    repo, broker = InMemoryPlannerRepository(), FakeMissionBroker()
    service = PlannerService(repo, broker, config or load_constellation_config())
    app = create_app()
    app.dependency_overrides[get_planner_service] = lambda: service
    return app, repo, broker, service


def _payload(req_id: str, theta: float, priority: int = 1) -> dict:
    return {
        "request_id": req_id,
        "target_name": f"target_{req_id}",
        "target_theta": theta,
        "priority": priority,
    }


def test_submit_get_and_404():
    app, _, _, _ = _make_app()
    with TestClient(app) as client:
        res = client.post("/api/v1/captures", json=_payload("req_1", 10.0))
        assert res.status_code == 202
        assert res.json()["status"] == "QUEUED"

        assert client.get("/api/v1/captures/req_1").status_code == 200
        assert client.get("/api/v1/captures/missing").status_code == 404


def test_strict_idempotency_and_conflicts():
    app, _, _, _ = _make_app()
    body = _payload("req_1", 10.0, priority=1)
    with TestClient(app) as client:
        assert client.post("/api/v1/captures", json=body).status_code == 202
        assert client.post("/api/v1/captures", json=body).json()["status"] == "QUEUED"
        assert client.post("/api/v1/captures", json={**body, "priority": 2}).status_code == 409

        assert client.post("/api/v1/simulations").status_code == 202
        replay = client.post("/api/v1/captures", json=body)
        assert replay.status_code == 202
        assert replay.json()["status"] == "SCHEDULED"

        assert client.post("/api/v1/captures", json=_payload("req_new", 50.0)).status_code == 409
        assert client.post("/api/v1/simulations").status_code == 409


def test_start_simulation_schedules_rejects_and_dispatches_once():
    cfg = ConstellationConfig(
        omega=1.0,
        capture_tolerance=0.0,
        slew_distance=15.0,
        satellites=[SatelliteConfig(satellite_id="sat_alpha", start_theta=0.0)],
    )
    app, _repo, broker, _service = _make_app(cfg)
    with TestClient(app) as client:
        client.post("/api/v1/captures", json=_payload("req_a", 10.0, priority=1))
        client.post("/api/v1/captures", json=_payload("req_b", 15.0, priority=2))

        sim = client.post("/api/v1/simulations")
        assert sim.status_code == 202
        assert sim.json()["scheduled_count"] == 1
        assert sim.json()["rejected_count"] == 1
        assert len(broker.published_plans) == 1
        assert client.get("/api/v1/captures/req_a").json()["status"] == "SCHEDULED"
        assert client.get("/api/v1/captures/req_b").json()["status"] == "REJECTED"


def test_execution_events_lifecycle_idempotency_and_run_completion():
    app, _repo, _broker, service = _make_app()
    with TestClient(app) as client:
        client.post("/api/v1/captures", json=_payload("req_ok", 10.0))
        client.post("/api/v1/captures", json=_payload("req_fail", 190.0))
        sim_id = client.post("/api/v1/simulations").json()["simulation_id"]

        # evento de otra simulación no debe tocar la corrida actual
        service.handle_execution_event(
            ExecutionEvent(
                event_type="CAPTURE_STARTED",
                simulation_id="sim-otra",
                request_id="req_ok",
                satellite_id="sat_alpha",
                attempted_at_theta=10.0,
            )
        )
        assert client.get("/api/v1/captures/req_ok").json()["status"] == "SCHEDULED"

        started = ExecutionEvent(
            event_type="CAPTURE_STARTED",
            simulation_id=sim_id,
            request_id="req_ok",
            satellite_id="sat_alpha",
            attempted_at_theta=10.0,
        )
        service.handle_execution_event(started)
        assert client.get("/api/v1/captures/req_ok").json()["status"] == "IN_PROGRESS"

        now = datetime.now(UTC)
        service.handle_execution_event(
            ExecutionEvent(
                event_type="CAPTURE_COMPLETED",
                simulation_id=sim_id,
                request_id="req_ok",
                satellite_id="sat_alpha",
                attempted_at_theta=10.0,
                result="SUCCESS",
                completed_at_timestamp=now,
            )
        )
        # re-entrega tardía no debe pisar SUCCEEDED
        service.handle_execution_event(started)
        assert client.get("/api/v1/captures/req_ok").json()["status"] == "SUCCEEDED"

        service.handle_execution_event(
            ExecutionEvent(
                event_type="CAPTURE_COMPLETED",
                simulation_id=sim_id,
                request_id="req_fail",
                satellite_id="sat_bravo",
                attempted_at_theta=190.0,
                result="FAILURE",
                completed_at_timestamp=now,
                error_reason="OPTICAL_PAYLOAD_LOCK_TIMEOUT",
            )
        )
        fail = client.get("/api/v1/captures/req_fail").json()
        assert fail["status"] == "FAILED"
        assert fail["execution_details"]["error_reason"] == "OPTICAL_PAYLOAD_LOCK_TIMEOUT"

        assert client.post("/api/v1/captures", json=_payload("req_next", 45.0)).status_code == 202


def test_concurrent_captures_and_simulation_no_race_condition():
    app, _, _, _ = _make_app()
    with TestClient(app) as client:
        client.post("/api/v1/captures", json=_payload("req_seed", 10.0))

        def send_capture(i: int) -> tuple[str, int]:
            req_id = f"req_c_{i}"
            res = client.post("/api/v1/captures", json=_payload(req_id, float((i * 25) % 360), 2))
            return req_id, res.status_code

        with ThreadPoolExecutor(max_workers=12) as pool:
            cap_futs = [pool.submit(send_capture, i) for i in range(10)]
            sim_futs = [
                pool.submit(lambda: client.post("/api/v1/simulations").status_code)
                for _ in range(3)
            ]
            cap_results = [f.result() for f in cap_futs]
            sim_codes = [f.result() for f in sim_futs]

        assert sim_codes.count(202) == 1
        assert sim_codes.count(409) == 2
        for req_id, code in cap_results:
            assert code in (202, 409)
            if code == 202:
                assert client.get(f"/api/v1/captures/{req_id}").json()["status"] in (
                    "SCHEDULED",
                    "REJECTED",
                )


def test_broker_failure_reverts_and_health_checks():
    app, repo, broker, _service = _make_app()
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

        client.post("/api/v1/captures", json=_payload("req_1", 10.0))
        broker.fail_publish = True
        assert client.post("/api/v1/simulations").status_code == 503
        assert client.get("/api/v1/captures/req_1").json()["status"] == "QUEUED"

        broker.healthy = False
        assert client.get("/health").status_code == 503
        broker.healthy = True
        repo.healthy = False
        assert client.get("/health").status_code == 503


def test_metrics_endpoint_exposes_http_and_capture_metrics():
    app, _, broker, service = _make_app()
    with TestClient(app) as client:
        client.post("/api/v1/captures", json=_payload("req_m1", 10.0))
        client.post("/api/v1/simulations")
        plan = broker.published_plans[0]

        service.handle_execution_event(
            ExecutionEvent(
                event_type="CAPTURE_COMPLETED",
                simulation_id=plan.simulation_id,
                request_id="req_m1",
                satellite_id="sat_alpha",
                attempted_at_theta=10.0,
                result="SUCCESS",
                completed_at_timestamp=datetime.now(UTC),
            )
        )
        client.get("/api/v1/captures/req_m1")

        res = client.get("/metrics")
        assert res.status_code == 200
        body = res.text
        assert "fmpe_http_requests_total" in body
        assert 'path="/api/v1/captures/{request_id}"' in body
        assert "fmpe_captures_scheduled_total" in body
        assert 'fmpe_capture_outcomes_total{error_reason="none",result="SUCCESS"}' in body
