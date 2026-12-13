from typing import Any

import redis
from redis.exceptions import ResponseError

from services.planner.broker import EVENTS_STREAM, PLANS_STREAM
from services.planner.models import ExecutionEvent, MissionPlanMessage

SIMULATOR_GROUP = "simulator-group"
SIMULATOR_CONSUMER = "simulator-1"


class SimulatorStreamBroker:
    def __init__(self, redis_url: str) -> None:
        self.client = redis.Redis.from_url(redis_url, decode_responses=True)

    def ensure_consumer_group(self) -> None:
        try:
            self.client.xgroup_create(
                name=PLANS_STREAM,
                groupname=SIMULATOR_GROUP,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):  # el consumer group ya existe
                raise

    def read_plans(
        self, block_ms: int = 500, count: int = 1
    ) -> list[tuple[str, MissionPlanMessage]]:
        response: Any = self.client.xreadgroup(
            groupname=SIMULATOR_GROUP,
            consumername=SIMULATOR_CONSUMER,
            streams={PLANS_STREAM: ">"},
            count=count,
            block=block_ms,
        )
        if not response:
            return []

        parsed: list[tuple[str, MissionPlanMessage]] = []
        for _stream_name, entries in response:
            for message_id, fields in entries:
                plan = MissionPlanMessage.model_validate_json(fields["payload"])
                parsed.append((str(message_id), plan))
        return parsed

    def publish_event(self, event: ExecutionEvent) -> str:
        message_id: Any = self.client.xadd(
            EVENTS_STREAM,
            {"payload": event.model_dump_json()},
        )
        return str(message_id)

    def ack_plan(self, message_id: str) -> None:
        self.client.xack(PLANS_STREAM, SIMULATOR_GROUP, message_id)

    def close(self) -> None:
        self.client.close()
