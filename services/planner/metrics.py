from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS_TOTAL = Counter(
    "fmpe_http_requests_total",
    "Total de requests HTTP en planner-service",
    ["method", "path", "status_code"],
)

HTTP_REQUEST_DURATION = Histogram(
    "fmpe_http_request_duration_seconds",
    "Duración de requests HTTP en planner-service",
    ["method", "path"],
)

SCHEDULE_DURATION = Histogram(
    "fmpe_schedule_duration_seconds",
    "Tiempo de cálculo y persistencia del plan",
)

SIMULATION_RUNS_TOTAL = Counter(
    "fmpe_simulation_runs_total",
    "Cantidad de simulaciones iniciadas",
)

ACTIVE_SIMULATION = Gauge(
    "fmpe_active_simulation",
    "1 si hay una simulación activa, 0 si está libre",
)

CAPTURES_SCHEDULED_TOTAL = Counter(
    "fmpe_captures_scheduled_total",
    "Capturas planificadas",
)

CAPTURES_REJECTED_TOTAL = Counter(
    "fmpe_captures_rejected_total",
    "Capturas rechazadas por el planificador",
)

CAPTURE_OUTCOMES_TOTAL = Counter(
    "fmpe_capture_outcomes_total",
    "Resultados finales de captura",
    ["result", "error_reason"],
)
