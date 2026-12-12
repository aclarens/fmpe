"""Aplicación FastAPI para planner-service.

Expone el contrato HTTP del enunciado, maneja errores de negocio con códigos
semánticos y ejecuta un consumidor en segundo plano para los eventos que envía
orbit-execution-service por Redis Streams (con graceful shutdown ante SIGTERM).
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse

from services.planner.broker import RedisStreamBroker, get_redis_url
from services.planner.config import DEFAULT_CONFIG_PATH, load_constellation_config
from services.planner.database import get_database_url, init_db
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
    """Lee eventos del simulador en un hilo aparte para no bloquear el event loop."""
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
    """Dependencia de FastAPI para inyectar PlannerService (fácil de reemplazar en tests)."""
    return request.app.state.planner_service


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Inicializa DB, Redis y consumidor al arrancar; cierra todo limpio al apagar."""
    # Si un test reemplazó la dependencia, no conectamos a PostgreSQL ni Redis reales.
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
        # Graceful shutdown: frenamos el bucle, esperamos a que termine y cerramos Redis.
        stop_event.set()
        await consumer_task
        broker.close()


def create_app() -> FastAPI:
    """Construye la instancia de FastAPI con sus rutas y manejadores de errores."""
    app = FastAPI(
        title="FMPE Planner Service",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.exception_handler(ConflictError)
    async def handle_conflict(_request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(BrokerUnavailableError)
    async def handle_broker_unavailable(
        _request: Request, exc: BrokerUnavailableError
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
        """Recibe una solicitud de captura y la encola (o aplica idempotencia estricta)."""
        return service.submit_capture(payload)

    @app.post(
        "/api/v1/simulations",
        response_model=SimulationResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def start_simulation(service: ServiceDep) -> SimulationResponse:
        """Cierra la cola atómicamente, arma el plan y lo despacha al simulador."""
        return service.start_simulation()

    @app.get(
        "/api/v1/captures/{request_id}",
        response_model=CaptureResponse,
        status_code=status.HTTP_200_OK,
    )
    def get_capture(request_id: str, service: ServiceDep) -> CaptureResponse:
        """Devuelve el estado actual y detalles de ejecución de una solicitud."""
        return service.get_capture(request_id)

    @app.get("/health")
    def health(service: ServiceDep) -> JSONResponse:
        """Endpoint de salud para Docker Compose / probes."""
        checks = service.check_health()
        all_ok = all(checks.values())
        return JSONResponse(
            status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "ok" if all_ok else "degraded", "checks": checks},
        )

    return app


app = create_app()
