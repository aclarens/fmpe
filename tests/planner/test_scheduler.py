"""Tests unitarios simples y directos para la configuración, matemática orbital y scheduler."""

import pytest

from services.planner.config import (
    ConstellationConfig,
    SatelliteConfig,
    load_constellation_config,
)
from services.planner.models import CaptureRequestCreate
from services.planner.scheduler import (
    build_schedule,
    circular_distance,
    orbit_tick_count,
    satellite_position,
)


def _req(req_id: str, theta: float, priority: int = 1) -> CaptureRequestCreate:
    """Helper corto para crear una solicitud de prueba sin repetir campos."""
    return CaptureRequestCreate(
        request_id=req_id,
        target_name=f"target_{req_id}",
        target_theta=theta,
        priority=priority,
    )


def _cfg(
    satellites: list[tuple[str, float]],
    tolerance: float = 0.0,
    slew: float = 15.0,
) -> ConstellationConfig:
    """Helper corto para crear una constelación de prueba."""
    return ConstellationConfig(
        omega=1.0,
        capture_tolerance=tolerance,
        slew_distance=slew,
        satellites=[
            SatelliteConfig(satellite_id=sat_id, start_theta=theta)
            for sat_id, theta in satellites
        ],
    )


# --- 1. Configuración externa y matemática circular ---


def test_load_yaml_config_and_reject_duplicates():
    config = load_constellation_config()
    assert config.omega == 1.0
    assert len(config.satellites) == 2
    assert len(config.demo_requests) == 4

    with pytest.raises(ValueError, match="unique"):
        _cfg([("sat_alpha", 0.0), ("sat_alpha", 180.0)])


def test_circular_math_and_wrap_around():
    assert circular_distance(10.0, 12.0) == pytest.approx(2.0)
    assert circular_distance(359.0, 1.0) == pytest.approx(2.0)
    assert circular_distance(0.0, 180.0) == pytest.approx(180.0)
    assert orbit_tick_count(1.0) == 360
    assert orbit_tick_count(2.0) == 180
    assert satellite_position(180.0, 200, 1.0) == pytest.approx(20.0)


# --- 2. Reglas del scheduler (ejemplo del PDF, slew y desempates) ---


def test_pdf_demo_requests_all_scheduled():
    config = load_constellation_config()
    requests = [CaptureRequestCreate(**r.model_dump()) for r in config.demo_requests]

    result = build_schedule(requests, config)
    by_req = {item.request_id: item for item in result.scheduled}

    assert len(result.scheduled) == 4
    assert result.rejected_request_ids == []
    # req_1 (10°) y req_2 (20°) están a menos de 15°: van a satélites distintos.
    assert by_req["req_1"].satellite_id == "sat_alpha"
    assert by_req["req_2"].satellite_id == "sat_bravo"
    assert by_req["req_3"].satellite_id == "sat_bravo"
    # sat_bravo llega a req_4 (355°) en tick 173 (antes que sat_alpha en 353).
    assert by_req["req_4"].satellite_id == "sat_bravo"
    assert by_req["req_4"].tick == 173


def test_maximizes_count_before_priority():
    # req_mid (15°, prio 1) bloquea a req_a (10°) y req_c (26°).
    # Debe ganar 2 capturas (req_a + req_c) sobre 1 sola de mayor prioridad.
    config = _cfg([("sat_alpha", 0.0)], tolerance=0.0, slew=15.0)
    result = build_schedule(
        [_req("req_a", 10.0, 2), _req("req_mid", 15.0, 1), _req("req_c", 26.0, 2)],
        config,
    )

    assert {item.request_id for item in result.scheduled} == {"req_a", "req_c"}
    assert result.rejected_request_ids == ["req_mid"]


def test_tie_breakers_priority_tick_request_and_satellite():
    single = _cfg([("sat_alpha", 0.0)], tolerance=0.0, slew=15.0)

    # 1) Empate en cantidad -> gana menor número de prioridad.
    res_prio = build_schedule([_req("low", 10.0, 3), _req("high", 12.0, 1)], single)
    assert [i.request_id for i in res_prio.scheduled] == ["high"]

    # 2) Empate en prioridad -> gana captura más temprana (menor tick).
    res_tick = build_schedule([_req("late", 15.0, 1), _req("early", 10.0, 1)], single)
    assert [i.request_id for i in res_tick.scheduled] == ["early"]

    # 3) Empate en todo -> gana request_id alfabético.
    res_req = build_schedule([_req("req_b", 10.0, 1), _req("req_a", 10.0, 1)], single)
    assert [i.request_id for i in res_req.scheduled] == ["req_a"]

    # 4) Empate entre satélites idénticos -> gana satellite_id alfabético.
    double = _cfg([("sat_bravo", 0.0), ("sat_alpha", 0.0)], tolerance=0.0, slew=15.0)
    res_sat = build_schedule([_req("req_a", 10.0, 1)], double)
    assert res_sat.scheduled[0].satellite_id == "sat_alpha"


def test_slew_across_360_wrap_around():
    # sat_bravo (180°): 355° en tick 175 -> 5° (tick 185, 10° < 15°) bloqueado,
    # 10° (tick 190, 15° >= 15°) permitido.
    config = _cfg([("sat_bravo", 180.0)], tolerance=0.0, slew=15.0)
    result = build_schedule(
        [_req("before", 355.0, 1), _req("too_close", 5.0, 2), _req("valid", 10.0, 2)],
        config,
    )

    assert {item.request_id for item in result.scheduled} == {"before", "valid"}
    assert result.rejected_request_ids == ["too_close"]


def test_decimal_target_within_tolerance_and_unreachable_rejected():
    # Target decimal del PDF (142.5°) entra con tolerancia ±2° en tick 141.
    config = _cfg([("sat_alpha", 0.0)], tolerance=2.0, slew=15.0)
    res_ok = build_schedule([_req("ba_port", 142.5, 1)], config)
    assert res_ok.scheduled[0].tick == 141

    # Con tolerancia 0°, un target decimal 10.5° no es alcanzable -> REJECTED.
    strict = _cfg([("sat_alpha", 0.0)], tolerance=0.0, slew=15.0)
    res_miss = build_schedule([_req("miss", 10.5, 1)], strict)
    assert res_miss.scheduled == []
    assert res_miss.rejected_request_ids == ["miss"]
