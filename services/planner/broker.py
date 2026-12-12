"""Cliente simple de Redis Streams para desacoplar planner y simulador.

Usa dos streams:
- `fmpe:mission_plans`: el planner publica el plan completo una sola vez (XADD).
- `fmpe:execution_events`: el simulador reporta inicio y resultado de cada captura,
  y el planner los lee con consumer group (XREADGROUP) y los confirma con XACK.
"""

import os

import redis
from redis.exceptions import RedisError, ResponseError

from services.planner.models import ExecutionEvent, MissionPlanMessage

DEFAULT_REDIS_URL = "redis://localhost:6379/0"

PLANS_STREAM = "fmpe:mission_plans"
EVENTS_STREAM = "fmpe:execution_events"
PLANNER_GROUP = "planner-group"
PLANNER_CONSUMER = "planner-1"


def get_redis_url() -> str:
    """Obtiene la URL de conexión a Redis desde variable de entorno."""
    return os.getenv("REDIS_URL", DEFAULT_REDIS_URL)


class RedisStreamBroker:
    """Publica planes de misión y consume eventos de ejecución vía Redis Streams."""

    def __init__(self, redis_url: str) -> None:
        self.client = redis.Redis.from_url(redis_url, decode_responses=True)

    def ensure_consumer_group(self) -> None:
        """Crea el consumer group para leer eventos si todavía no existe."""
        try:
            self.client.xgroup_create(
                name=EVENTS_STREAM,
                groupname=PLANNER_GROUP,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            # BUSYGROUP significa que el grupo ya fue creado anteriormente.
            if "BUSYGROUP" not in str(exc):
                raise

    def publish_plan(self, plan: MissionPlanMessage) -> str:
        """Publica el plan completo en el stream de misiones (una sola vez)."""
        message_id = self.client.xadd(
            PLANS_STREAM,
            {"payload": plan.model_dump_json()},
        )
        return str(message_id)

    def read_events(
        self, block_ms: int = 500, count: int = 10
    ) -> list[tuple[str, ExecutionEvent]]:
        """Lee eventos nuevos del simulador bloqueando como máximo `block_ms` ms."""
        response = self.client.xreadgroup(
            groupname=PLANNER_GROUP,
            consumername=PLANNER_CONSUMER,
            streams={EVENTS_STREAM: ">"},
            count=count,
            block=block_ms,
        )
        if not response:
            return []

        parsed: list[tuple[str, ExecutionEvent]] = []
        for _stream_name, entries in response:
            for message_id, fields in entries:
                event = ExecutionEvent.model_validate_json(fields["payload"])
                parsed.append((str(message_id), event))
        return parsed

    def ack_event(self, message_id: str) -> None:
        """Confirma a Redis que el evento fue guardado en PostgreSQL (ACK manual)."""
        self.client.xack(EVENTS_STREAM, PLANNER_GROUP, message_id)

    def is_healthy(self) -> bool:
        """Verifica conectividad básica con Redis para el endpoint /health."""
        try:
            return bool(self.client.ping())
        except RedisError:
            return False

    def close(self) -> None:
        """Cierra las conexiones del cliente de Redis al apagar el servicio."""
        self.client.close()
