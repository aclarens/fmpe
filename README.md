# FMPE — Fleet Mission Planner & Orbit Execution Engine

Prototipo para planificar capturas de una constelación de satélites en órbita circular y simular su ejecución.

## Arquitectura

El sistema tiene dos servicios en Python más PostgreSQL y Redis:

```text
Cliente -> planner-service -> Redis Streams -> orbit-execution-service
                 |                                        |
            PostgreSQL      <------ resultados -----------+
```

- **planner-service**: recibe los pedidos de captura, arma el plan cuando arranca una corrida, guarda el estado y expone los endpoints de consulta.
- **orbit-execution-service**: recibe el plan una vez, simula el movimiento de los satélites con probabilidad de falla configurable y va reportando los resultados.
- **PostgreSQL**: persistencia del estado de pedidos y corridas, para manejar idempotencia y concurrencia con transacciones.
- **Redis Streams**: comunicación asíncrona entre ambos servicios para desacoplarlos (si el planner se reinicia en medio de una corrida, los eventos del simulador no se pierden).

## Estructura del proyecto

```text
fmpe/
├── config/                  # Configuración externa (satélites, parámetros orbitales y demo)
├── services/
│   ├── planner/             # API, persistencia, cliente de Redis y planificador
│   └── simulator/           # Simulador orbital y ejecución de capturas
├── tests/                   # Tests unitarios y de integración
├── docker-compose.yml       # Servicios + PostgreSQL + Redis
└── Makefile                 # Comandos de deploy y demo
```

## Quickstart

Entorno local (Python 3.12+):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

Con Docker Compose:

```bash
make infra-up
make demo
make infra-down
```

## Flujo de Git (Gitflow)

- `master`: versión estable con tags (`v1.0.0`).
- `develop`: integración (Test / QA), acá entran los PRs de las features.
- `feature/*`: una rama por servicio o bloque (`feature/planner-service`, `feature/orbit-execution-service`, `feature/docker-and-demo`). Antes de abrir el PR se mergea `develop` en local para resolver conflictos.
- `release/*`: sale de `develop` para validar en Stage; al cerrar se mergea a `master` (con tag) y de vuelta a `develop`.
