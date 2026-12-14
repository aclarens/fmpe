import logging
import os
import signal
import threading
import time
from typing import Any

from prometheus_client import start_http_server
from redis.exceptions import RedisError

from services.planner.broker import get_redis_url
from services.planner.models import ExecutionEvent
from services.simulator.broker import SimulatorStreamBroker
from services.simulator.engine import OrbitExecutionEngine
from services.simulator.metrics import (
    SIMULATOR_ACTIVE_RUN,
    SIMULATOR_CAPTURES_TOTAL,
    SIMULATOR_PLAN_DURATION,
)

DEFAULT_TICK_DELAY_SECONDS = 0.005
DEFAULT_METRICS_PORT = 8001

logger = logging.getLogger(__name__)


def get_tick_delay_seconds() -> float:
    raw = os.getenv("SIMULATION_TICK_DELAY_SECONDS", str(DEFAULT_TICK_DELAY_SECONDS))
    return max(0.0, float(raw))


def run_worker(
    broker: Any,
    engine: OrbitExecutionEngine,
    stop_event: threading.Event,
) -> None:
    while not stop_event.is_set():
        try:
            plans = broker.read_plans(block_ms=500, count=1)
        except RedisError:
            logger.exception("Error reading mission plans from Redis Streams.")
            stop_event.wait(1.0)
            continue

        for message_id, plan in plans:
            logger.info(
                "Starting simulation %s (%d captures, omega=%.2f).",
                plan.simulation_id,
                len(plan.captures),
                plan.omega,
            )

            def _publish_and_record(event: ExecutionEvent) -> None:
                if event.event_type == "CAPTURE_COMPLETED":
                    SIMULATOR_CAPTURES_TOTAL.labels(
                        satellite_id=event.satellite_id,
                        result=event.result or "UNKNOWN",
                    ).inc()
                broker.publish_event(event)

            SIMULATOR_ACTIVE_RUN.set(1)
            start = time.perf_counter()
            try:
                engine.execute_plan(
                    plan=plan,
                    on_event=_publish_and_record,
                    stop_event=stop_event,
                )
            finally:
                SIMULATOR_PLAN_DURATION.observe(time.perf_counter() - start)
                SIMULATOR_ACTIVE_RUN.set(0)

            # solo hacemos ACK si la corrida terminó entera (sin SIGTERM en el medio)
            if not stop_event.is_set():
                broker.ack_plan(message_id)
                logger.info("Completed simulation %s.", plan.simulation_id)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    stop_event = threading.Event()

    def _handle_shutdown(signum: int, _frame: Any) -> None:
        logger.info("Received signal %d; shutting down gracefully...", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    metrics_port = int(os.getenv("METRICS_PORT", str(DEFAULT_METRICS_PORT)))
    start_http_server(metrics_port)
    logger.info("Metrics endpoint listening on :%d/metrics.", metrics_port)

    broker = SimulatorStreamBroker(get_redis_url())
    broker.ensure_consumer_group()
    engine = OrbitExecutionEngine(tick_delay_seconds=get_tick_delay_seconds())

    logger.info("orbit-execution-service ready and listening for mission plans.")
    try:
        run_worker(broker=broker, engine=engine, stop_event=stop_event)
    finally:
        broker.close()
        logger.info("orbit-execution-service stopped cleanly.")


if __name__ == "__main__":
    main()
