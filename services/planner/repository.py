"""Repositorio PostgreSQL con transacciones atómicas para planner-service.

La tabla `planner_state` tiene una única fila (id = 1). Al bloquear esa fila
con `SELECT ... FOR UPDATE` en cada operación de escritura, garantizamos que
un POST /api/v1/captures y un POST /api/v1/simulations concurrentes nunca
se pisen entre sí (cero race conditions).
"""

import math
from typing import Any
from uuid import uuid4

import psycopg

from services.planner.config import ConstellationConfig
from services.planner.database import open_connection
from services.planner.models import (
    TERMINAL_STATUSES,
    CaptureRequestCreate,
    CaptureResponse,
    CaptureStatus,
    ExecutionDetails,
    ExecutionEvent,
    ScheduleResult,
)
from services.planner.scheduler import build_schedule


class ConflictError(Exception):
    """Se lanza ante conflictos de negocio (409 Conflict)."""


class NotFoundError(Exception):
    """Se lanza cuando una solicitud no existe (404 Not Found)."""


def _same_payload(row: dict[str, Any], request: CaptureRequestCreate) -> bool:
    """Compara si el payload recibido coincide exactamente con el guardado."""
    return (
        row["target_name"] == request.target_name
        and row["priority"] == request.priority
        and math.isclose(row["target_theta"], request.target_theta, abs_tol=1e-9)
    )


def _row_to_capture_response(row: dict[str, Any]) -> CaptureResponse:
    """Convierte una fila de la tabla `captures` al modelo público de la API."""
    details = None
    if (
        row["attempted_at_theta"] is not None
        or row["completed_at_timestamp"] is not None
        or row["error_reason"] is not None
    ):
        details = ExecutionDetails(
            attempted_at_theta=row["attempted_at_theta"],
            completed_at_timestamp=row["completed_at_timestamp"],
            error_reason=row["error_reason"],
        )

    return CaptureResponse(
        request_id=row["request_id"],
        status=CaptureStatus(row["status"]),
        assigned_satellite=row["assigned_satellite"],
        execution_details=details,
    )


class PostgresPlannerRepository:
    """Acceso a datos en PostgreSQL para solicitudes y estado de simulación."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def create_or_get_capture(self, request: CaptureRequestCreate) -> CaptureResponse:
        """Encola una captura nueva o aplica idempotencia estricta si ya existe."""
        with open_connection(self.database_url) as conn:
            with conn.cursor() as cur:
                # Bloqueamos la fila de estado para evitar carreras con POST /simulations.
                cur.execute(
                    "SELECT active_simulation_id FROM planner_state WHERE id = 1 FOR UPDATE"
                )
                state = cur.fetchone()
                active_simulation_id = state["active_simulation_id"]

                cur.execute(
                    "SELECT * FROM captures WHERE request_id = %s",
                    (request.request_id,),
                )
                existing = cur.fetchone()
                if existing is not None:
                    if not _same_payload(existing, request):
                        raise ConflictError(
                            f"request_id '{request.request_id}' already exists with a different payload."
                        )
                    return _row_to_capture_response(existing)

                if active_simulation_id is not None:
                    raise ConflictError(
                        "Cannot accept new capture requests while a simulation run is active."
                    )

                cur.execute(
                    """
                    INSERT INTO captures (
                        request_id, target_name, target_theta, priority, status
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        request.request_id,
                        request.target_name,
                        request.target_theta,
                        request.priority,
                        CaptureStatus.QUEUED.value,
                    ),
                )
                created = cur.fetchone()
            conn.commit()
            return _row_to_capture_response(created)

    def get_capture(self, request_id: str) -> CaptureResponse | None:
        """Busca una solicitud por ID o devuelve None si no existe."""
        with open_connection(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM captures WHERE request_id = %s",
                (request_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return _row_to_capture_response(row)

    def start_simulation(
        self, config: ConstellationConfig
    ) -> tuple[str, ScheduleResult]:
        """Cierra el ingreso de capturas, planifica las encoladas y marca la corrida activa."""
        with open_connection(self.database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT active_simulation_id FROM planner_state WHERE id = 1 FOR UPDATE"
                )
                state = cur.fetchone()
                if state["active_simulation_id"] is not None:
                    raise ConflictError("A simulation run is already active.")

                cur.execute(
                    """
                    SELECT request_id, target_name, target_theta, priority
                    FROM captures
                    WHERE status = %s
                    ORDER BY request_id
                    """,
                    (CaptureStatus.QUEUED.value,),
                )
                queued_rows = cur.fetchall()
                queued_requests = [
                    CaptureRequestCreate(
                        request_id=row["request_id"],
                        target_name=row["target_name"],
                        target_theta=row["target_theta"],
                        priority=row["priority"],
                    )
                    for row in queued_rows
                ]

                simulation_id = f"sim-{uuid4().hex[:8]}"
                result = build_schedule(queued_requests, config)

                for item in result.scheduled:
                    cur.execute(
                        """
                        UPDATE captures
                        SET status = %s,
                            simulation_id = %s,
                            assigned_satellite = %s,
                            scheduled_tick = %s
                        WHERE request_id = %s
                        """,
                        (
                            CaptureStatus.SCHEDULED.value,
                            simulation_id,
                            item.satellite_id,
                            item.tick,
                            item.request_id,
                        ),
                    )

                for req_id in result.rejected_request_ids:
                    cur.execute(
                        """
                        UPDATE captures
                        SET status = %s,
                            simulation_id = %s
                        WHERE request_id = %s
                        """,
                        (
                            CaptureStatus.REJECTED.value,
                            simulation_id,
                            req_id,
                        ),
                    )

                # Solo dejamos la corrida activa si hay capturas que el simulador deba ejecutar.
                if result.scheduled:
                    cur.execute(
                        "UPDATE planner_state SET active_simulation_id = %s WHERE id = 1",
                        (simulation_id,),
                    )

            conn.commit()
            return simulation_id, result

    def revert_simulation(self, simulation_id: str) -> None:
        """Revierte una corrida si falló el envío del plan al broker para no bloquear el planner."""
        with open_connection(self.database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT active_simulation_id FROM planner_state WHERE id = 1 FOR UPDATE"
                )
                cur.execute(
                    """
                    UPDATE captures
                    SET status = %s,
                        simulation_id = NULL,
                        assigned_satellite = NULL,
                        scheduled_tick = NULL
                    WHERE simulation_id = %s
                    """,
                    (CaptureStatus.QUEUED.value, simulation_id),
                )
                cur.execute(
                    """
                    UPDATE planner_state
                    SET active_simulation_id = NULL
                    WHERE id = 1 AND active_simulation_id = %s
                    """,
                    (simulation_id,),
                )
            conn.commit()

    def apply_execution_event(self, event: ExecutionEvent) -> None:
        """Actualiza el estado de una captura al recibir un evento del simulador (idempotente)."""
        with open_connection(self.database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT active_simulation_id FROM planner_state WHERE id = 1 FOR UPDATE"
                )
                state = cur.fetchone()

                cur.execute(
                    "SELECT status, simulation_id FROM captures WHERE request_id = %s",
                    (event.request_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return

                current_status = CaptureStatus(row["status"])
                # Nunca modificamos una captura que ya llegó a un estado terminal.
                if current_status in TERMINAL_STATUSES:
                    return

                if event.event_type == "CAPTURE_STARTED":
                    if current_status == CaptureStatus.SCHEDULED:
                        cur.execute(
                            """
                            UPDATE captures
                            SET status = %s,
                                attempted_at_theta = %s
                            WHERE request_id = %s
                            """,
                            (
                                CaptureStatus.IN_PROGRESS.value,
                                event.attempted_at_theta,
                                event.request_id,
                            ),
                        )
                elif event.event_type == "CAPTURE_COMPLETED":
                    final_status = (
                        CaptureStatus.SUCCEEDED
                        if event.result == "SUCCESS"
                        else CaptureStatus.FAILED
                    )
                    cur.execute(
                        """
                        UPDATE captures
                        SET status = %s,
                            attempted_at_theta = %s,
                            completed_at_timestamp = %s,
                            error_reason = %s
                        WHERE request_id = %s
                        """,
                        (
                            final_status.value,
                            event.attempted_at_theta,
                            event.completed_at_timestamp,
                            event.error_reason,
                            event.request_id,
                        ),
                    )

                    # Si no quedan capturas pendientes en esta corrida, la marcamos finalizada.
                    cur.execute(
                        """
                        SELECT COUNT(*) AS remaining
                        FROM captures
                        WHERE simulation_id = %s AND status IN (%s, %s)
                        """,
                        (
                            row["simulation_id"],
                            CaptureStatus.SCHEDULED.value,
                            CaptureStatus.IN_PROGRESS.value,
                        ),
                    )
                    remaining = cur.fetchone()["remaining"]
                    if remaining == 0 and state["active_simulation_id"] == row["simulation_id"]:
                        cur.execute(
                            "UPDATE planner_state SET active_simulation_id = NULL WHERE id = 1"
                        )

            conn.commit()

    def is_healthy(self) -> bool:
        """Verifica conectividad básica con PostgreSQL para el endpoint /health."""
        try:
            with open_connection(self.database_url) as conn, conn.cursor() as cur:
                cur.execute("SELECT 1")
            return True
        except psycopg.Error:
            return False
