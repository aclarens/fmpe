# Fleet Mission Planner & Orbit Execution Engine (FMPE)

Prototipo distribuido para planificación de capturas satelitales y simulación de ejecución orbital en una constelación sobre órbita circular compartida.

## Arquitectura general

- **`planner-service`**: recibe solicitudes de captura (`POST /api/v1/captures`), gestiona el estado con idempotencia y transacciones atómicas en **PostgreSQL**, calcula el cronograma orbital respetando restricciones de *slew* y publica el plan completo una única vez en **Redis Streams** al iniciar la simulación (`POST /api/v1/simulations`).
- **`orbit-execution-service`**: consume el plan desde **Redis Streams**, simula el avance orbital de los satélites y la probabilidad reproducible de falla (`random_seed`), y reporta eventos de inicio y resultado hacia el planner.

## Estado

Configuración inicial del repositorio y entorno base de Python 3.12. La documentación completa de despliegue (`make infra-up`, `make demo`, `make infra-down`), decisiones de diseño, algoritmo de scheduling y escalabilidad se irá completando en cada rama de desarrollo.
