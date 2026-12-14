from prometheus_client import Counter, Gauge, Histogram

SIMULATOR_CAPTURES_TOTAL = Counter(
    "fmpe_simulator_captures_total",
    "Capturas ejecutadas por satélite y resultado",
    ["satellite_id", "result"],
)

SIMULATOR_PLAN_DURATION = Histogram(
    "fmpe_simulator_plan_duration_seconds",
    "Duración total de cada simulación ejecutada",
)

SIMULATOR_ACTIVE_RUN = Gauge(
    "fmpe_simulator_active_run",
    "1 mientras el simulador ejecuta una órbita, 0 si está libre",
)
