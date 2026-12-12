"""Conexión y creación de tablas en PostgreSQL para planner-service."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

DEFAULT_DATABASE_URL = "postgresql://fmpe:fmpe@localhost:5432/fmpe"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS planner_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_simulation_id TEXT NULL
);

INSERT INTO planner_state (id, active_simulation_id)
VALUES (1, NULL)
ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS captures (
    request_id TEXT PRIMARY KEY,
    target_name TEXT NOT NULL,
    target_theta DOUBLE PRECISION NOT NULL,
    priority INTEGER NOT NULL,
    status TEXT NOT NULL,
    simulation_id TEXT NULL,
    assigned_satellite TEXT NULL,
    scheduled_tick INTEGER NULL,
    attempted_at_theta DOUBLE PRECISION NULL,
    completed_at_timestamp TIMESTAMPTZ NULL,
    error_reason TEXT NULL
);
"""


def get_database_url() -> str:
    """Obtiene la URL de conexión a PostgreSQL desde variable de entorno."""
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


@contextmanager
def open_connection(database_url: str) -> Iterator[psycopg.Connection]:
    """Abre una conexión con filas como diccionarios y la cierra automáticamente."""
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        yield conn


def init_db(database_url: str) -> None:
    """Crea las tablas necesarias si todavía no existen (idempotente)."""
    with open_connection(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
        conn.commit()
