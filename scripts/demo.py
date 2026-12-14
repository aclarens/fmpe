import os
import sys
import time

import httpx

from services.planner.config import DEFAULT_CONFIG_PATH, load_constellation_config
from services.planner.models import TERMINAL_STATUSES

DEFAULT_PLANNER_URL = "http://localhost:8000"
POLL_INTERVAL_SECONDS = 0.2
POLL_TIMEOUT_SECONDS = 30.0


def run_demo() -> None:
    planner_url = os.getenv("PLANNER_URL", DEFAULT_PLANNER_URL).rstrip("/")
    config_path = os.getenv("CONSTELLATION_CONFIG", str(DEFAULT_CONFIG_PATH))
    config = load_constellation_config(config_path)

    print(f"=== FMPE Demo ({planner_url}) ===")
    print(
        f"Constelación: {len(config.satellites)} satélites | "
        f"omega={config.omega}°/tick | tolerancia=±{config.capture_tolerance}° | "
        f"slew={config.slew_distance}° | seed={config.random_seed}\n"
    )

    with httpx.Client(base_url=planner_url, timeout=10.0) as client:
        health = client.get("/health")
        health.raise_for_status()
        print(f"[1/4] Salud del sistema: {health.json()}")

        print("\n[2/4] Enviando solicitudes de captura (POST /api/v1/captures):")
        request_ids: list[str] = []
        for req in config.demo_requests:
            res = client.post("/api/v1/captures", json=req.model_dump())
            res.raise_for_status()
            body = res.json()
            request_ids.append(req.request_id)
            print(
                f"  - {req.request_id} ({req.target_name}, theta={req.target_theta}°, "
                f"prio={req.priority}) -> HTTP {res.status_code} | status={body['status']}"
            )

        if config.demo_requests:
            first = config.demo_requests[0]
            replay = client.post("/api/v1/captures", json=first.model_dump())
            replay.raise_for_status()
            print(
                f"  - Reintento idempotente de {first.request_id} -> "
                f"HTTP {replay.status_code} | status={replay.json()['status']}"
            )

        print("\n[3/4] Iniciando simulación (POST /api/v1/simulations):")
        sim_res = client.post("/api/v1/simulations")
        sim_res.raise_for_status()
        sim = sim_res.json()
        print(
            f"  - simulation_id={sim['simulation_id']} | status={sim['status']} | "
            f"scheduled={sim['scheduled_count']} | rejected={sim['rejected_count']}"
        )

        print("\n[4/4] Esperando resultados por polling (GET /api/v1/captures/{id}):")
        last_seen: dict[str, str] = {}
        final_rows: dict[str, dict] = {}
        deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
        completed = False

        while time.monotonic() < deadline:
            all_terminal = True
            for req_id in request_ids:
                res = client.get(f"/api/v1/captures/{req_id}")
                res.raise_for_status()
                body = res.json()
                final_rows[req_id] = body
                current = body["status"]

                if last_seen.get(req_id) != current:
                    sat = body.get("assigned_satellite") or "-"
                    print(f"  - {req_id}: {last_seen.get(req_id, 'INIT')} -> {current} (sat={sat})")
                    last_seen[req_id] = current

                if current not in TERMINAL_STATUSES:
                    all_terminal = False

            if all_terminal:
                completed = True
                break
            time.sleep(POLL_INTERVAL_SECONDS)

        if not completed:
            print("ERROR: tiempo de espera agotado antes de finalizar la simulación.")
            sys.exit(1)

    print("\n=== Resumen Final de la Órbita ===")
    header = f"{'REQUEST':<10} {'STATUS':<12} {'SATELLITE':<12} {'THETA':<10} {'ERROR_REASON'}"
    print(header)
    print("-" * len(header))
    for req_id in request_ids:
        row = final_rows[req_id]
        details = row.get("execution_details") or {}
        theta = details.get("attempted_at_theta")
        theta_str = f"{theta:.1f}°" if theta is not None else "-"
        sat = row.get("assigned_satellite") or "-"
        err = details.get("error_reason") or "-"
        print(f"{req_id:<10} {row['status']:<12} {sat:<12} {theta_str:<10} {err}")


if __name__ == "__main__":
    run_demo()
