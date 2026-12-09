"""Tests unitarios para configuración externa, matemática orbital y scheduler."""

import itertools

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
    min_slew_ticks,
    orbit_tick_count,
    satellite_position,
)


def _make_config(
    *,
    satellites: list[tuple[str, float]] | None = None,
    omega: float = 1.0,
    capture_tolerance: float = 2.0,
    slew_distance: float = 15.0,
) -> ConstellationConfig:
    sat_list = satellites or [("sat_alpha", 0.0), ("sat_bravo", 180.0)]
    return ConstellationConfig(
        omega=omega,
        capture_tolerance=capture_tolerance,
        slew_distance=slew_distance,
        satellites=[
            SatelliteConfig(satellite_id=sat_id, start_theta=theta)
            for sat_id, theta in sat_list
        ],
    )


def _assert_valid_schedule(
    result_scheduled,
    config: ConstellationConfig,
) -> None:
    """Verifica que todas las capturas cumplan la tolerancia angular y el slew."""
    sat_map = {s.satellite_id: s for s in config.satellites}
    by_sat: dict[str, list[int]] = {}
    slew_gap = min_slew_ticks(config.slew_distance, config.omega)

    for item in result_scheduled:
        sat = sat_map[item.satellite_id]
        pos = satellite_position(sat.start_theta, item.tick, config.omega)
        assert pos == pytest.approx(item.capture_theta)
        assert circular_distance(pos, item.target_theta) <= config.capture_tolerance + 1e-9
        by_sat.setdefault(item.satellite_id, []).append(item.tick)

    for ticks in by_sat.values():
        ticks.sort()
        for prev_tick, next_tick in itertools.pairwise(ticks):
            assert next_tick - prev_tick >= slew_gap


# ---------------------------------------------------------------------------
# Configuración y Matemática Orbital
# ---------------------------------------------------------------------------


def test_load_default_yaml_config():
    config = load_constellation_config()
    assert config.omega == 1.0
    assert config.capture_tolerance == 2.0
    assert config.slew_distance == 15.0
    assert len(config.satellites) == 2
    assert len(config.demo_requests) == 4


def test_duplicate_satellite_ids_rejected():
    with pytest.raises(ValueError, match="unique"):
        ConstellationConfig(
            satellites=[
                SatelliteConfig(satellite_id="sat_alpha", start_theta=0.0),
                SatelliteConfig(satellite_id="sat_alpha", start_theta=180.0),
            ]
        )


@pytest.mark.parametrize(
    ("angle_a", "angle_b", "expected"),
    [
        (10.0, 12.0, 2.0),
        (359.0, 1.0, 2.0),
        (355.0, 5.0, 10.0),
        (0.0, 180.0, 180.0),
        (142.5, 141.0, 1.5),
    ],
)
def test_circular_distance_with_wrap_around(angle_a, angle_b, expected):
    assert circular_distance(angle_a, angle_b) == pytest.approx(expected)


def test_orbit_tick_count_and_satellite_position():
    assert orbit_tick_count(1.0) == 360
    assert orbit_tick_count(2.0) == 180
    assert orbit_tick_count(0.5) == 720
    assert orbit_tick_count(7.0) == 52  # 0..51 cumple t < 360/7 = 51.428

    assert satellite_position(180.0, 200, 1.0) == pytest.approx(20.0)
    assert satellite_position(355.0, 10, 1.0) == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# Corrección del Scheduler y Desempates
# ---------------------------------------------------------------------------


def test_pdf_illustrative_example_schedules_all_four():
    config = load_constellation_config()
    requests = [
        CaptureRequestCreate(**req.model_dump()) for req in config.demo_requests
    ]

    result = build_schedule(requests, config)

    assert len(result.scheduled) == 4
    assert result.rejected_request_ids == []
    _assert_valid_schedule(result.scheduled, config)

    by_req = {item.request_id: item for item in result.scheduled}
    # req_1 y req_2 están a 10° (< 15° de slew), por eso las toman satélites distintos.
    assert by_req["req_1"].satellite_id == "sat_alpha"
    assert by_req["req_2"].satellite_id == "sat_bravo"
    assert by_req["req_3"].satellite_id == "sat_bravo"
    # sat_bravo llega a req_4 (355°) en el tick 173 (mucho antes que sat_alpha en 353),
    # manteniendo 25° >= 15° de slew antes de req_2 en el tick 198.
    assert by_req["req_4"].satellite_id == "sat_bravo"
    assert by_req["req_4"].tick == 173


def test_maximizes_count_over_naive_priority_greedy():
    # Un solo satélite, slew=15, tolerancia=0:
    # req_mid (15°, prioridad 1) bloquea a req_a (10°) y a req_c (26°).
    # El plan óptimo debe elegir 2 capturas (req_a + req_c) en vez de 1 sola.
    config = _make_config(
        satellites=[("sat_alpha", 0.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    requests = [
        CaptureRequestCreate(
            request_id="req_a", target_name="a", target_theta=10.0, priority=2
        ),
        CaptureRequestCreate(
            request_id="req_mid", target_name="mid", target_theta=15.0, priority=1
        ),
        CaptureRequestCreate(
            request_id="req_c", target_name="c", target_theta=26.0, priority=2
        ),
    ]

    result = build_schedule(requests, config)

    assert {item.request_id for item in result.scheduled} == {"req_a", "req_c"}
    assert result.rejected_request_ids == ["req_mid"]
    _assert_valid_schedule(result.scheduled, config)


def test_tie_break_prefers_higher_priority():
    config = _make_config(
        satellites=[("sat_alpha", 0.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    requests = [
        CaptureRequestCreate(
            request_id="req_low", target_name="low", target_theta=10.0, priority=3
        ),
        CaptureRequestCreate(
            request_id="req_high", target_name="high", target_theta=12.0, priority=1
        ),
    ]

    result = build_schedule(requests, config)

    assert [item.request_id for item in result.scheduled] == ["req_high"]
    assert result.rejected_request_ids == ["req_low"]


def test_tie_break_prefers_earlier_capture():
    config = _make_config(
        satellites=[("sat_alpha", 0.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    requests = [
        CaptureRequestCreate(
            request_id="req_late", target_name="late", target_theta=15.0, priority=1
        ),
        CaptureRequestCreate(
            request_id="req_early", target_name="early", target_theta=10.0, priority=1
        ),
    ]

    result = build_schedule(requests, config)

    assert [item.request_id for item in result.scheduled] == ["req_early"]
    assert result.rejected_request_ids == ["req_late"]


def test_tie_break_by_request_id_then_satellite_id():
    # Dos satélites con el mismo ángulo inicial -> sat_alpha gana sobre sat_bravo.
    # Dos requests iguales en ángulo y prioridad -> req_a gana sobre req_b.
    config = _make_config(
        satellites=[("sat_bravo", 0.0), ("sat_alpha", 0.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    requests = [
        CaptureRequestCreate(
            request_id="req_b", target_name="b", target_theta=10.0, priority=1
        ),
        CaptureRequestCreate(
            request_id="req_a", target_name="a", target_theta=10.0, priority=1
        ),
    ]

    result = build_schedule(requests, config)

    # Entran ambas porque hay 2 satélites: req_a toma sat_alpha y req_b toma sat_bravo.
    by_req = {item.request_id: item for item in result.scheduled}
    assert by_req["req_a"].satellite_id == "sat_alpha"
    assert by_req["req_b"].satellite_id == "sat_bravo"

    # Con un solo satélite entra solo una: req_a debe ganar sobre req_b.
    single_sat_config = _make_config(
        satellites=[("sat_alpha", 0.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    single_result = build_schedule(requests, single_sat_config)
    assert [item.request_id for item in single_result.scheduled] == ["req_a"]
    assert single_result.rejected_request_ids == ["req_b"]


def test_slew_constraint_across_orbit_wrap_around():
    # sat_bravo arranca en 180°:
    # llega a 355° en tick 175, a 5° en tick 185 (10° de viaje -> bloqueado),
    # y a 10° en tick 190 (15° de viaje -> válido).
    config = _make_config(
        satellites=[("sat_bravo", 180.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    requests = [
        CaptureRequestCreate(
            request_id="req_before_wrap", target_name="w1", target_theta=355.0, priority=1
        ),
        CaptureRequestCreate(
            request_id="req_too_close", target_name="w2", target_theta=5.0, priority=2
        ),
        CaptureRequestCreate(
            request_id="req_exact_slew", target_name="w3", target_theta=10.0, priority=2
        ),
    ]

    result = build_schedule(requests, config)

    assert {item.request_id for item in result.scheduled} == {
        "req_before_wrap",
        "req_exact_slew",
    }
    assert result.rejected_request_ids == ["req_too_close"]
    _assert_valid_schedule(result.scheduled, config)


def test_non_integer_target_captured_within_tolerance():
    # Ejemplo de la sección API del PDF: Buenos_Aires_Port en 142.5°.
    config = _make_config(
        satellites=[("sat_alpha", 0.0)],
        capture_tolerance=2.0,
        slew_distance=15.0,
    )
    requests = [
        CaptureRequestCreate(
            request_id="req-9842-alpha",
            target_name="Buenos_Aires_Port",
            target_theta=142.5,
            priority=1,
        )
    ]

    result = build_schedule(requests, config)

    assert len(result.scheduled) == 1
    capture = result.scheduled[0]
    assert capture.tick == 141  # Primer tick válido: |141 - 142.5| = 1.5 <= 2.0
    assert capture.capture_theta == pytest.approx(141.0)
    _assert_valid_schedule(result.scheduled, config)


def test_unreachable_target_and_empty_requests():
    config = _make_config(
        satellites=[("sat_alpha", 0.0)],
        capture_tolerance=0.0,
        slew_distance=15.0,
    )
    assert build_schedule([], config).scheduled == []

    unreachable = [
        CaptureRequestCreate(
            request_id="req_miss",
            target_name="off_grid",
            target_theta=10.5,
            priority=1,
        )
    ]
    result = build_schedule(unreachable, config)
    assert result.scheduled == []
    assert result.rejected_request_ids == ["req_miss"]
