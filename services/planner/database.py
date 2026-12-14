import os
from typing import Any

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
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def open_connection(database_url: str) -> psycopg.Connection[Any]:
    return psycopg.connect(database_url, row_factory=dict_row)


def init_db(database_url: str) -> None:
    with open_connection(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
        conn.commit()
