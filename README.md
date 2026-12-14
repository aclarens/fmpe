# FMPE - Fleet Mission Planner & Orbit Execution Engine

## Arquitectura

El proyecto corre en Docker Compose con dos servicios Python, PostgreSQL y Redis:

```text
Cliente / Demo --HTTP--> planner-service --XADD (plan único)--> Redis Streams --XREADGROUP--> orbit-execution-service
                               |                                      ^                                  |
                          PostgreSQL                                  +------ XADD (eventos) ------------+
```

- `planner-service` (`services/planner/`): recibe los pedidos de captura por HTTP, los guarda en PostgreSQL, arma el plan cuando arranca una simulación y lo manda una sola vez al simulador.
- `orbit-execution-service` (`services/simulator/`): lee el plan desde Redis Streams, avanza los satélites a lo largo de la órbita, simula fallos reproducibles y reporta cada inicio (`IN_PROGRESS`) y resultado (`SUCCESS` o `FAILURE` con `error_reason`).
- `PostgreSQL`: guarda el estado de cada captura y de la simulación activa.
- `Redis Streams`: comunica los dos servicios de forma desacoplada con confirmación manual (`XACK`), para que no se pierdan planes ni eventos si algún contenedor se reinicia.

## Estructura del proyecto

```text
fmpe/
├── config/
│   ├── constellation.yaml                 # Configuración base del enunciado (ω compartida)
│   └── constellation_variable_speeds.yaml # Ejemplo con velocidades angulares distintas por satélite
├── services/
│   ├── planner/                       # API FastAPI, PostgreSQL, Redis Streams y scheduler
│   └── simulator/                     # Simulación orbital y worker de ejecución
├── scripts/
│   └── demo.py                        # Demo end-to-end contra planner-service
├── postman/
│   └── FMPE.postman_collection.json   # Colección de Postman con casos de prueba
├── observability/
│   ├── prometheus/                    # Scrape config y reglas de alerta
│   └── grafana/                       # Datasource y dashboard pre-armado (FMPE Mission Control)
├── tests/
│   ├── planner/                       # Tests de scheduler, API, idempotencia y concurrencia
│   └── simulator/                     # Tests del simulador, reproducibilidad y apagado limpio
├── Dockerfile                         # Build multi-stage
├── docker-compose.yml                 # PostgreSQL, Redis, los dos servicios, Prometheus y Grafana
└── Makefile                           # Comandos para levantar, probar y bajar el entorno
```

## 1. Quickstart (Deploy, Run, Test & Demo)

Requisitos: Docker y Docker Compose v2+.

```bash
# Construye las imágenes, levanta el stack completo y espera a que esté listo
make infra-up

# Corre la demo completa (envía demo_requests, inicia la órbita y consulta los resultados)
make demo

# Detiene los contenedores y limpia volúmenes
make infra-down
```

Para ver los logs en vivo se puede correr `make logs`. Servicios disponibles al levantar el entorno:

- **API Planner:** `http://localhost:8000` (Swagger en `/docs`, salud en `/health` y métricas en `/metrics`)
- **Métricas Simulador:** `http://localhost:8001/metrics`
- **Grafana (Dashboard):** `http://localhost:3000` (abre directo en **FMPE Mission Control**, sin login)
- **Prometheus (Métricas y Alertas):** `http://localhost:9090` y `http://localhost:9090/alerts`

Si ya tenés alguno de esos puertos (`8000`, `8001`, `5432`, `6379`, `9090`, `3000`) ocupado en tu máquina, podés cambiar solo el puerto izquierdo en `docker-compose.yml` (por ejemplo `"5433:5432"` o `"3001:3000"`). Los contenedores siguen hablando entre sí por la red interna sin tocar ninguna configuración más.

Los parámetros de la constelación (`omega`, `capture_tolerance`, `slew_distance`, `failure_probability`, `random_seed`, lista de satélites y `demo_requests`) se configuran desde `config/constellation.yaml`. También hay un ejemplo con velocidades distintas por satélite en `config/constellation_variable_speeds.yaml` (cada satélite puede definir su propio `omega`, y si se omite hereda el valor global). Para correr la demo con ese archivo basta apuntar la variable `CONSTELLATION_CONFIG` a `/app/config/constellation_variable_speeds.yaml`.

### Endpoints principales

- `POST /api/v1/captures` -> `202 Accepted`. Encola la captura. Si llega el mismo `request_id` con el mismo body devuelve su estado actual (incluso con una simulación corriendo); si cambia el body o llega un `request_id` nuevo durante una corrida activa responde `409 Conflict`.
- `POST /api/v1/simulations` -> `202 Accepted`. Cierra la cola de forma atómica, calcula el plan, marca como `REJECTED` los pedidos que no entran y envía el plan al simulador. Si ya hay una corrida activa responde `409 Conflict`.
- `GET /api/v1/captures/{request_id}` -> `200 OK` o `404 Not Found`. Devuelve el estado actual, el satélite asignado y `execution_details`.

### Probar la API a mano (Postman o curl)

Con Postman se puede importar [postman/FMPE.postman_collection.json](postman/FMPE.postman_collection.json) (File -> Import). Tiene 5 carpetas para probar validaciones (`422`), idempotencia (`409`), rechazos por slew (`REJECTED`), una corrida completa y chequeos de salud/métricas.

Sin Postman, con `make infra-up` levantado, se puede correr el flujo básico desde la terminal:

```bash
# 1. Encolar una captura
curl -X POST http://localhost:8000/api/v1/captures \
  -H "Content-Type: application/json" \
  -d '{"request_id":"req_5","target_name":"buenos_aires","target_theta":142.5,"priority":1}'

# 2. Disparar la simulación
curl -X POST http://localhost:8000/api/v1/simulations

# 3. Consultar el resultado (unos segundos después)
curl http://localhost:8000/api/v1/captures/req_5
```

### Tests locales (sin Docker)

Los tests corren en memoria (no hace falta levantar Docker, PostgreSQL ni Redis). Con Python 3.12 instalado:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
make test
```

`make test` corre `pytest -v` sobre el scheduler, la API, la concurrencia y el simulador. Opcionalmente se puede chequear el estilo con `ruff check services tests scripts`.

## 2. Decisiones de Diseño

- **Separación en dos servicios con Redis Streams:** separé la API y la planificación (`planner-service`) de la simulación (`orbit-execution-service`). Se comunican por Redis Streams con confirmación manual (`XACK`), de modo que si alguno se reinicia en medio de una órbita los mensajes no se pierden.
- **Control de concurrencia en PostgreSQL:** para evitar problemas cuando llegan capturas al mismo tiempo que arranca una simulación, hay una tabla de estado (`planner_state`) con una sola fila que guarda qué corrida está activa. Cada escritura y el inicio de simulación bloquean esa fila dentro de una transacción (`SELECT ... FOR UPDATE`), así cada pedido entra en la corrida o recibe `409`.
- **Idempotencia y tolerancia a fallos:** reenviar el mismo `request_id` con los mismos datos siempre devuelve su estado actual (y `409` si cambian los datos). Del lado de los eventos si llega un mensaje repetido nunca pisa un estado final (`SUCCEEDED`, `FAILED` o `REJECTED`). Si falla el envío del plan a Redis, `revert_simulation()` vuelve las capturas a `QUEUED` y la API devuelve `503`.
- **Sin bloquear el servidor y con apagado limpio:** los endpoints que hablan con PostgreSQL o Redis son funciones `def` comunes para que FastAPI los ejecute en su pool de hilos sin trabar otras requests, y el lector de eventos corre en segundo plano con `asyncio.to_thread`. Al bajar los contenedores ambos servicios capturan `SIGTERM` para terminar ordenadamente.
- **Fallos reproducibles y tests rápidos:** el simulador usa su propio generador `random.Random(random_seed)` con un orden fijo de capturas, así las mismas entradas siempre producen los mismos fallos. Los tests de la API reemplazan PostgreSQL y Redis por versiones en memoria usando `app.dependency_overrides` para correr rápido sin levantar Docker.

## 3. Algoritmo de Scheduling

El modelo orbital y las reglas implementadas en `services/planner/scheduler.py` son:

- Los satélites se mueven en un anillo circular de `0°` a `360°`. Cada satélite usa su propia velocidad angular `ω_i > 0` si la define en el YAML, o la `ω` global por defecto.
- Cada corrida cubre una vuelta completa del satélite más lento, ticks enteros `t` desde `0` hasta `ceil(360 / min(ω_i))` (sin incluir el límite superior). Si hay satélites más rápidos, pueden dar más de una vuelta y generar más de una ventana para el mismo objetivo.
- En cada tick `t`, la posición de un satélite es `(θ_start + t * ω_i) mod 360`.
- Un satélite puede capturar un objetivo en el tick `t` si la distancia circular más corta entre ambos es menor o igual a `capture_tolerance` (`d(a, b) = min(|a - b|, 360° - |a - b|)`).
- Después de una captura, el mismo satélite tiene que avanzar al menos `slew_distance` grados antes de volver a capturar (incluyendo el paso de `360°` a `0°`). En ticks enteros eso equivale a esperar al menos `ceil(slew_distance / ω_i)` ticks (mínimo 1).

Elegir siempre las capturas de mayor prioridad primero no siempre da el mejor resultado. Por ejemplo, un pedido de prioridad 1 puede bloquear por slew a dos pedidos de prioridad 2, cuando el objetivo principal es meter la mayor cantidad posible de capturas.

Por eso el planificador busca la mejor combinación válida:

1. Para cada par `(pedido, satélite)`, busca las ventanas de ticks donde el satélite pasa dentro de `±capture_tolerance`.
2. Ordena esas ventanas cronológicamente (primero por fin de ventana y después por inicio).
3. Prueba combinaciones asignando o salteando cada ventana (respetando una captura por pedido y la espera de slew de cada satélite), y corta las ramas que ya no pueden empatar la cantidad de capturas del mejor plan encontrado hasta ese momento.
4. Compara los planes completos aplicando los desempates del enunciado en orden:
   1. Mayor cantidad de capturas.
   2. Mayor prioridad (menor número).
   3. Capturas más tempranas (menor tick).
   4. `request_id` (orden alfabético).
   5. `satellite_id` (orden alfabético).

Los pedidos que no entran en el mejor plan quedan en estado `REJECTED`.

## 4. Observabilidad (Métricas, Dashboard y Alertas)

Ambos servicios exponen métricas en `/metrics` que **Prometheus** recolecta cada 5 segundos y **Grafana** muestra en `http://localhost:3000` (dashboard *FMPE Mission Control*, listo sin login al correr `make infra-up`).

- **Qué medimos:** tráfico y latencia p95 del API (agrupados por ruta), tiempo de planificación, simulaciones activas, capturas planificadas/rechazadas y resultados por satélite y motivo de fallo.
- **Alertas configuradas (`observability/prometheus/alerts.yml`):**
  - `ServiceDown`: algún servicio deja de responder por más de 30s.
  - `HighCaptureFailureRate`: fallos por encima del 25% (superior al baseline de 15%).
  - `PlannerConflictSpike`: 5 o más respuestas `409 Conflict` en 5 minutos.
  - `PlannerHighScheduleLatency`: p95 del planificador por encima de 1 segundo.

![Dashboard FMPE Mission Control en Grafana](docs/grafana-dashboard.png)

![Alertas activas en Prometheus](docs/prometheus-alerts.jpg)

## 5. Production Readiness (100+ Satélites en Múltiples Planos)

Para llevar este prototipo a una constelación real de más de 100 satélites repartidos en varios planos orbitales, haría estos cambios:

- **Planificador separado y más rápido:** probar todas las combinaciones funciona bien con pocos satélites, pero se vuelve demasiado lento con cientos. Sacaría el planificador fuera de la API (a workers dedicados), dividiría la planificación por plano orbital y usaría una solución aproximada con un límite de tiempo de cálculo en vez de evaluar todas las combinaciones posibles.
- **Órbitas reales y contacto con antenas en tierra:** hoy todos los satélites giran en un mismo círculo y se asume conexión permanente. En producción habría que calcular órbitas reales en distintos planos y tener en cuenta cuándo cada satélite tiene contacto con una antena en tierra para enviarle el plan y recibir los resultados.
- **Base de datos y colas a escala:** en lugar de frenar toda la flota con un único bloqueo global en PostgreSQL, separaría el bloqueo por plano orbital o por corrida, sumando un pool de conexiones e índices. En la cola de mensajes, agregaría recuperación de mensajes sin confirmar, reintentos con espera creciente y una cola aparte para mensajes que fallen repetidamente.
- **Despliegue en Kubernetes:** correr varias réplicas detrás de un balanceador con actualizaciones sin corte, autoescalado según la carga, chequeos de salud separados (uno para ver si el proceso sigue vivo y otro para ver si PostgreSQL y Redis responden), límites de CPU/memoria y manejo seguro de credenciales (por ejemplo con AWS Secrets Manager, nunca en archivos de texto).
- **Observabilidad a escala:** sobre las métricas y alertas que ya tenemos con Prometheus y Grafana, sumaría logs en JSON con ID de simulación y de pedido (tracing distribuido) y ruteo de alertas vía Alertmanager a Slack o PagerDuty.

## 6. Flujo de Git (Gitflow)

- `master`: versión estable con tags (`v1.0.0`).
- `develop`: integración (Test / QA), donde entran los PRs de las features.
- `feature/*`: una rama por bloque (`feature/planner-service`, `feature/orbit-execution-service`, `feature/docker-and-demo`, `feature/variable-satellite-speeds`, `feature/observability`).
- `release/*`: sale de `develop` para validación final; al cerrar se mergea a `master` (con tag) y de vuelta a `develop`.
