# Reporting Service

API de reporting con soporte de tareas asíncronas mediante Celery + Redis.

## Endpoints

### `POST /reporting/pipeline/trigger`

Inicia la ejecución del pipeline de reporting de forma asíncrona.

- **Response**: `202 Accepted` con `task_id` de Celery
- El pipeline se ejecuta en un worker separado (no bloquea la API)

### `GET /reporting/tasks/{task_id}`

Consulta el estado de una tarea asíncrona.

- **Response**:
  - `PENDING`: En cola o en ejecución
  - `STARTED`: Worker empezó a procesar
  - `SUCCESS`: Completada (incluye resultado)
  - `FAILURE`: Falló tras reintentos (incluye error)

## Infraestructura

### Redis (broker)

```bash
docker compose up -d redis
```

Puerto: `6379`

### Celery Worker

```bash
python3 -m celery -A services.celery_app worker --loglevel=info
```

El worker es un proceso independiente. Detener la API no afecta al worker.

### Flower (monitoreo)

Opción 1 — vía Docker Compose:

```bash
docker compose up -d flower
```

Opción 2 — vía Python:

```bash
python3 -c "from flower.command import Flower; Flower(celery_app='services.celery_app', broker='redis://localhost:6379/0', address='0.0.0.0', port=5555).start()"
```

Puerto: `5555`

## Dead Letter Queue (DLQ)

Tras 3 reintentos fallidos con backoff progresivo, la tarea se registra en la tabla `task_dlq` de `pipeline.sqlite3` con:

- `task_id` — ID de la tarea
- `attempt` — Número de intento
- `error_message` — Mensaje de error
- `traceback` — Traza completa

## Variables de Entorno

| Variable | Descripción | Default |
|---|---|---|
| `REDIS_URL` | URL de conexión a Redis | `redis://localhost:6379/0` |

## Dependencias

Ver `requirements.txt`. Instalar con:

```bash
pip install -r services/reporting/requirements.txt
```