import os
from typing import Any

import redis
from redis.exceptions import RedisError, ResponseError

from services.planner.models import ExecutionEvent, MissionPlanMessage

DEFAULT_REDIS_URL = "redis://localhost:6379/0"

PLANS_STREAM = "fmpe:mission_plans"
EVENTS_STREAM = "fmpe:execution_events"
PLANNER_GROUP = "planner-group"
PLANNER_CONSUMER = "planner-1"


def get_redis_url() -> str:
    return os.getenv("REDIS_URL", DEFAULT_REDIS_URL)


class RedisStreamBroker:
    def __init__(self, redis_url: str) -> None:
        self.client = redis.Redis.from_url(redis_url, decode_responses=True)

    def ensure_consumer_group(self) -> None:
        try:
            self.client.xgroup_create(
                name=EVENTS_STREAM,
                groupname=PLANNER_GROUP,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):  # el consumer group ya existe
                raise

    def publish_plan(self, plan: MissionPlanMessage) -> str:
        message_id: Any = self.client.xadd(
            PLANS_STREAM,
            {"payload": plan.model_dump_json()},
        )
        return str(message_id)

    def read_events(
        self, block_ms: int = 500, count: int = 10
    ) -> list[tuple[str, ExecutionEvent]]:
        response: Any = self.client.xreadgroup(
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
        self.client.xack(EVENTS_STREAM, PLANNER_GROUP, message_id)

    def is_healthy(self) -> bool:
        try:
            return bool(self.client.ping())
        except RedisError:
            return False

    def close(self) -> None:
        self.client.close()
