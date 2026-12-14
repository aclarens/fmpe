import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.planner.broker import RedisStreamBroker, get_redis_url
from services.planner.config import DEFAULT_CONFIG_PATH, load_constellation_config
from services.planner.database import get_database_url, init_db
from services.planner.metrics import HTTP_REQUEST_DURATION, HTTP_REQUESTS_TOTAL
from services.planner.models import (
    CaptureRequestCreate,
    CaptureResponse,
    SimulationResponse,
)
from services.planner.repository import (
    ConflictError,
    NotFoundError,
    PostgresPlannerRepository,
)
from services.planner.service import BrokerUnavailableError, PlannerService

logger = logging.getLogger(__name__)


async def _consume_execution_events(
    service: PlannerService,
    broker: RedisStreamBroker,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            events = await asyncio.to_thread(broker.read_events, 500, 10)
            for message_id, event in events:
                await asyncio.to_thread(service.handle_execution_event, event)
                await asyncio.to_thread(broker.ack_event, message_id)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Error consuming execution events from Redis Streams.")
            await asyncio.sleep(1.0)


def get_planner_service(request: Request) -> PlannerService:
    return request.app.state.planner_service


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # en tests se inyecta un fake, no levantamos conexiones reales
    if get_planner_service in app.dependency_overrides:
        yield
        return

    config_path = os.getenv("CONSTELLATION_CONFIG", str(DEFAULT_CONFIG_PATH))
    config = load_constellation_config(config_path)

    database_url = get_database_url()
    init_db(database_url)
    repository = PostgresPlannerRepository(database_url)

    broker = RedisStreamBroker(get_redis_url())
    broker.ensure_consumer_group()

    service = PlannerService(repository=repository, broker=broker, config=config)
    app.state.planner_service = service

    stop_event = asyncio.Event()
    consumer_task = asyncio.create_task(
        _consume_execution_events(service, broker, stop_event)
    )
    try:
        yield
    finally:
        stop_event.set()
        await consumer_task
        broker.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="FMPE Planner Service",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def record_http_metrics(request: Request, call_next):
        if request.url.path == "/metrics":
            return await call_next(request)
        start = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if route is not None else request.url.path
        HTTP_REQUESTS_TOTAL.labels(
            method=request.method,
            path=path,
            status_code=str(response.status_code),
        ).inc()
        HTTP_REQUEST_DURATION.labels(method=request.method, path=path).observe(
            time.perf_counter() - start
        )
        return response

    @app.exception_handler(ConflictError)
    async def handle_conflict(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(BrokerUnavailableError)
    async def handle_broker_unavailable(
        _request: Request, exc: Exception
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": str(exc)},
        )

    ServiceDep = Annotated[PlannerService, Depends(get_planner_service)]

    @app.post(
        "/api/v1/captures",
        response_model=CaptureResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def submit_capture(
        payload: CaptureRequestCreate,
        service: ServiceDep,
    ) -> CaptureResponse:
        return service.submit_capture(payload)

    @app.post(
        "/api/v1/simulations",
        response_model=SimulationResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def start_simulation(service: ServiceDep) -> SimulationResponse:
        return service.start_simulation()

    @app.get(
        "/api/v1/captures/{request_id}",
        response_model=CaptureResponse,
        status_code=status.HTTP_200_OK,
    )
    def get_capture(request_id: str, service: ServiceDep) -> CaptureResponse:
        return service.get_capture(request_id)

    @app.get("/health")
    def health(service: ServiceDep) -> JSONResponse:
        checks = service.check_health()
        all_ok = all(checks.values())
        return JSONResponse(
            status_code=status.HTTP_200_OK
            if all_ok
            else status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "ok" if all_ok else "degraded", "checks": checks},
        )

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
