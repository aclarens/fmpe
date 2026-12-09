"""Matemática orbital pura y algoritmo de planificación (scheduler) para FMPE.

Este módulo no depende de FastAPI, PostgreSQL ni Redis a propósito:
así puede testearse aislado y extraerse a un worker dedicado si la
constelación escala a más de 100 satélites.
"""

import math
from dataclasses import dataclass

from services.planner.config import ConstellationConfig, SatelliteConfig
from services.planner.models import (
    CaptureRequestCreate,
    ScheduledCapture,
    ScheduleResult,
)

ORBIT_DEGREES = 360.0
EPSILON = 1e-9


def circular_distance(angle_a: float, angle_b: float) -> float:
    """Devuelve la distancia angular más corta en grados sobre un anillo de 360°."""
    diff = abs((angle_a % ORBIT_DEGREES) - (angle_b % ORBIT_DEGREES))
    return min(diff, ORBIT_DEGREES - diff)


def satellite_position(start_theta: float, tick: int, omega: float) -> float:
    """Devuelve el ángulo del satélite en [0, 360) en el tick entero t."""
    return (start_theta + tick * omega) % ORBIT_DEGREES


def orbit_tick_count(omega: float) -> int:
    """Devuelve la cantidad de ticks enteros t que cumplen 0 <= t < 360 / omega."""
    return math.ceil((ORBIT_DEGREES / omega) - EPSILON)


def min_slew_ticks(slew_distance: float, omega: float) -> int:
    """Separación mínima en ticks enteros entre dos capturas del mismo satélite."""
    if slew_distance <= 0:
        return 1
    return max(1, math.ceil((slew_distance / omega) - EPSILON))


def find_capture_windows(
    satellite: SatelliteConfig,
    target_theta: float,
    omega: float,
    capture_tolerance: float,
) -> list[tuple[int, ...]]:
    """Devuelve las ventanas contiguas de ticks donde un satélite puede capturar un target."""
    total_ticks = orbit_tick_count(omega)
    valid_ticks = [
        tick
        for tick in range(total_ticks)
        if circular_distance(
            satellite_position(satellite.start_theta, tick, omega),
            target_theta,
        )
        <= capture_tolerance + EPSILON
    ]
    if not valid_ticks:
        return []

    windows: list[list[int]] = [[valid_ticks[0]]]
    for tick in valid_ticks[1:]:
        if tick == windows[-1][-1] + 1:
            windows[-1].append(tick)
        else:
            windows.append([tick])
    return [tuple(window) for window in windows]


@dataclass(frozen=True)
class _CandidateWindow:
    """Una oportunidad contigua para que un satélite capture una solicitud."""

    request: CaptureRequestCreate
    satellite: SatelliteConfig
    ticks: tuple[int, ...]

    @property
    def start_tick(self) -> int:
        return self.ticks[0]

    @property
    def end_tick(self) -> int:
        return self.ticks[-1]


def _earliest_tick_at_or_after(ticks: tuple[int, ...], min_tick: int) -> int | None:
    """Devuelve el primer tick de una ventana ordenada >= min_tick, o None."""
    for tick in ticks:
        if tick >= min_tick:
            return tick
    return None


def _schedule_rank(assignments: list[ScheduledCapture]) -> tuple:
    """Puntúa un cronograma (tupla menor es mejor) según los desempates de la consigna:
    1. Maximizar cantidad de solicitudes planificadas
    2. Preferir mayor prioridad (menor número de prioridad)
    3. Preferir capturas más tempranas (menor tick)
    4. Desempatar por request_id
    5. Desempatar finalmente por satellite_id
    """
    priorities = sorted(item.priority for item in assignments)
    ticks = sorted(item.tick for item in assignments)
    request_ids = tuple(sorted(item.request_id for item in assignments))
    sat_pairs = tuple(
        (item.request_id, item.satellite_id)
        for item in sorted(assignments, key=lambda x: x.request_id)
    )
    return (
        -len(assignments),
        sum(priorities),
        tuple(priorities),
        sum(ticks),
        tuple(ticks),
        request_ids,
        sat_pairs,
    )


def build_schedule(
    requests: list[CaptureRequestCreate],
    config: ConstellationConfig,
) -> ScheduleResult:
    """Calcula un cronograma óptimo y sin conflictos para una corrida de una órbita."""
    if not requests:
        return ScheduleResult(scheduled=[], rejected_request_ids=[])

    slew_gap = min_slew_ticks(config.slew_distance, config.omega)

    # 1. Generamos todas las combinaciones válidas (solicitud, satélite, ventana contigua).
    candidates: list[_CandidateWindow] = []
    for req in requests:
        for sat in config.satellites:
            for window in find_capture_windows(
                satellite=sat,
                target_theta=req.target_theta,
                omega=config.omega,
                capture_tolerance=config.capture_tolerance,
            ):
                candidates.append(
                    _CandidateWindow(request=req, satellite=sat, ticks=window)
                )

    # Ordenamos cronológicamente por fin de ventana para tomar siempre el primer tick
    # libre dentro de cada ventana y encontrar buenas soluciones rápido.
    candidates.sort(
        key=lambda c: (
            c.end_tick,
            c.start_tick,
            c.request.priority,
            c.request.request_id,
            c.satellite.satellite_id,
        )
    )

    # Precalculamos qué request_ids siguen disponibles desde cada índice (para podar ramas).
    suffix_request_ids: list[frozenset[str]] = [frozenset()] * (len(candidates) + 1)
    for idx in range(len(candidates) - 1, -1, -1):
        suffix_request_ids[idx] = suffix_request_ids[idx + 1] | {
            candidates[idx].request.request_id
        }

    best_plan: list[ScheduledCapture] = []
    best_rank = _schedule_rank(best_plan)

    used_requests: set[str] = set()
    sat_next_free: dict[str, int] = {sat.satellite_id: 0 for sat in config.satellites}
    current_plan: list[ScheduledCapture] = []

    def search(idx: int) -> None:
        nonlocal best_plan, best_rank

        # Poda exacta: si ni sumando todas las requests restantes empatamos el mejor total, cortamos.
        remaining_possible = len(suffix_request_ids[idx] - used_requests)
        if len(current_plan) + remaining_possible < len(best_plan):
            return

        if idx == len(candidates):
            rank = _schedule_rank(current_plan)
            if rank < best_rank:
                best_rank = rank
                best_plan = list(current_plan)
            return

        candidate = candidates[idx]
        req_id = candidate.request.request_id
        sat_id = candidate.satellite.satellite_id

        # Rama 1: asignar este candidato si la solicitud está libre y el slew lo permite.
        if req_id not in used_requests:
            tick = _earliest_tick_at_or_after(candidate.ticks, sat_next_free[sat_id])
            if tick is not None:
                prev_next_free = sat_next_free[sat_id]
                used_requests.add(req_id)
                sat_next_free[sat_id] = tick + slew_gap
                current_plan.append(
                    ScheduledCapture(
                        request_id=req_id,
                        target_name=candidate.request.target_name,
                        target_theta=candidate.request.target_theta,
                        priority=candidate.request.priority,
                        satellite_id=sat_id,
                        tick=tick,
                        capture_theta=satellite_position(
                            candidate.satellite.start_theta,
                            tick,
                            config.omega,
                        ),
                    )
                )
                search(idx + 1)
                current_plan.pop()
                sat_next_free[sat_id] = prev_next_free
                used_requests.remove(req_id)

        # Rama 2: saltear este candidato (puede planificarse más adelante o quedar REJECTED).
        search(idx + 1)

    search(0)

    scheduled_ids = {item.request_id for item in best_plan}
    best_plan.sort(key=lambda item: (item.tick, item.satellite_id, item.request_id))
    rejected = sorted(
        req.request_id for req in requests if req.request_id not in scheduled_ids
    )
    return ScheduleResult(scheduled=best_plan, rejected_request_ids=rejected)
