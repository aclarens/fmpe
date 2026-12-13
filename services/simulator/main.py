import logging
import os
import signal
import threading
from typing import Any

from redis.exceptions import RedisError

from services.planner.broker import get_redis_url
from services.simulator.broker import SimulatorStreamBroker
from services.simulator.engine import OrbitExecutionEngine

DEFAULT_TICK_DELAY_SECONDS = 0.005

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
            engine.execute_plan(
                plan=plan,
                on_event=broker.publish_event,
                stop_event=stop_event,
            )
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
