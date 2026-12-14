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
    diff = abs((angle_a % ORBIT_DEGREES) - (angle_b % ORBIT_DEGREES))
    return min(diff, ORBIT_DEGREES - diff)


def satellite_position(start_theta: float, tick: int, omega: float) -> float:
    return (start_theta + tick * omega) % ORBIT_DEGREES


def orbit_tick_count(omega: float) -> int:
    return math.ceil((ORBIT_DEGREES / omega) - EPSILON)


def simulation_tick_count(
    satellites: list[SatelliteConfig], default_omega: float
) -> int:
    if not satellites:
        return orbit_tick_count(default_omega)
    min_omega = min(
        sat.omega if sat.omega is not None else default_omega for sat in satellites
    )
    return orbit_tick_count(min_omega)


def min_slew_ticks(slew_distance: float, omega: float) -> int:
    if slew_distance <= 0:
        return 1
    return max(1, math.ceil((slew_distance / omega) - EPSILON))


def find_capture_windows(
    satellite: SatelliteConfig,
    target_theta: float,
    omega: float,
    capture_tolerance: float,
    total_ticks: int | None = None,
) -> list[tuple[int, ...]]:
    ticks_limit = total_ticks if total_ticks is not None else orbit_tick_count(omega)
    valid_ticks = [
        tick
        for tick in range(ticks_limit)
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
    request: CaptureRequestCreate
    satellite: SatelliteConfig
    ticks: tuple[int, ...]


def _earliest_tick_at_or_after(ticks: tuple[int, ...], min_tick: int) -> int | None:
    for tick in ticks:
        if tick >= min_tick:
            return tick
    return None


def _schedule_rank(assignments: list[ScheduledCapture]) -> tuple:
    # criterio de desempate: más capturas, mejor prioridad, tick más temprano, request_id y satellite_id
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
    if not requests:
        return ScheduleResult(scheduled=[], rejected_request_ids=[])

    sat_omega = {
        sat.satellite_id: config.satellite_omega(sat) for sat in config.satellites
    }
    slew_gap_by_sat = {
        sat_id: min_slew_ticks(config.slew_distance, omega)
        for sat_id, omega in sat_omega.items()
    }
    total_ticks = simulation_tick_count(config.satellites, config.omega)

    candidates: list[_CandidateWindow] = []
    for req in requests:
        for sat in config.satellites:
            for window in find_capture_windows(
                satellite=sat,
                target_theta=req.target_theta,
                omega=sat_omega[sat.satellite_id],
                capture_tolerance=config.capture_tolerance,
                total_ticks=total_ticks,
            ):
                candidates.append(
                    _CandidateWindow(request=req, satellite=sat, ticks=window)
                )

    candidates.sort(
        key=lambda c: (
            c.ticks[-1],
            c.ticks[0],
            c.request.priority,
            c.request.request_id,
            c.satellite.satellite_id,
        )
    )

    # pedidos distintos que quedan desde cada índice, para cortar combinaciones que ya no empatan el mejor plan
    suffix_requests: list[frozenset[str]] = [frozenset()] * (len(candidates) + 1)
    for i in range(len(candidates) - 1, -1, -1):
        suffix_requests[i] = suffix_requests[i + 1] | {candidates[i].request.request_id}

    best_plan: list[ScheduledCapture] = []
    best_rank = _schedule_rank(best_plan)

    used_requests: set[str] = set()
    sat_next_free: dict[str, int] = {sat.satellite_id: 0 for sat in config.satellites}
    current_plan: list[ScheduledCapture] = []

    def search(idx: int) -> None:
        nonlocal best_plan, best_rank

        remaining_requests = len(suffix_requests[idx] - used_requests)
        if len(current_plan) + remaining_requests < len(best_plan):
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

        if req_id not in used_requests:
            tick = _earliest_tick_at_or_after(candidate.ticks, sat_next_free[sat_id])
            if tick is not None:
                prev_next_free = sat_next_free[sat_id]
                used_requests.add(req_id)
                sat_next_free[sat_id] = tick + slew_gap_by_sat[sat_id]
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
                            sat_omega[sat_id],
                        ),
                    )
                )
                search(idx + 1)
                current_plan.pop()
                sat_next_free[sat_id] = prev_next_free
                used_requests.remove(req_id)

        search(idx + 1)

    search(0)

    scheduled_ids = {item.request_id for item in best_plan}
    best_plan.sort(key=lambda item: (item.tick, item.satellite_id, item.request_id))
    rejected = sorted(
        req.request_id for req in requests if req.request_id not in scheduled_ids
    )
    return ScheduleResult(scheduled=best_plan, rejected_request_ids=rejected)
