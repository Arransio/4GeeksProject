# Pipeline Design Document — Incident Executive Summary

## Fase 1 — Análisis del Estado Actual

### Estado actual del sistema

**Telemetría existente:**

La plataforma captura actualmente eventos de telemetría técnica y de negocio a través de un endpoint `POST /telemetry/events` en `services/telemetry/`. Estos eventos se almacenan de forma append-only con el siguiente esquema:

| Campo | Tipo | Descripción |
|---|---|---|
| `event_id` | `text PK` | Identificador único opaco del evento |
| `timestamp` | `timestamptz` | Marca temporal del evento |
| `session_id` | `text` | Sesión del operador |
| `user_id` | `text` | Identificador opaco del usuario |
| `event_type` | `text` | Tipo de evento (ej. `product_created`, `movement_registered`) |
| `schema_version` | `text` | Versión del esquema (`"1.0"`) |
| `request_id` | `text` | ID de solicitud para correlación |
| `tags` | `jsonb` / `text` | Propiedades específicas del evento (según allowlist) |

Los eventos se almacenan tanto en `telemetry_events` (SQLite local para desarrollo) como en `telemetry_events` (Supabase/PostgreSQL para producción) con el mismo esquema, índices en `timestamp`, `event_type` y GIN en `tags`, y triggers inmutables que impiden UPDATE/DELETE.

**Reporte técnico existente:**

El endpoint `GET /telemetry/report` (en `services/telemetry/analysis.py`) genera un reporte orientado a **ingeniería** que responde preguntas como:
- Volumen de eventos por `event_type`
- Distribución de errores y latencia de API
- Navegación y abandono de flujos

Este reporte está diseñado para **James Osei (CTO)** y su equipo de tecnología — métricas de rendimiento, tasas de error, patrones de uso del sistema.

**Incident Manager existente:**

Paralelamente, el gestor de incidencias en `services/incident_manager/` ya implementa:
- CRUD de incidencias con los campos del BRIEFING: `clinic_location`, `country`, `channel`, `type`, `severity`, `responsible_area`, `title`, `description`, `status`, `assigned_to`, `patient_ref`, `created_at`, `updated_at`
- Catálogos aprobados del §3 del BRIEFING
- Ciclo de vida de estados (`open → assigned → in_progress → resolved → closed` y `reopened`)
- Auditoría append-only en `incident_events` que registra cada transición de estado, cambio de `assigned_to` y de `responsible_area`

### La brecha (gap analysis)

Lo que **ningún reporte responde hoy** es la pregunta de negocio que el BRIEFING plantea explícitamente:

> **"¿Cuántas incidencias de sistema tuvimos en las clínicas del Reino Unido este trimestre?"**
> — Claire Whitfield, Cumplimiento, durante una revisión regulatoria

Y su corolario ejecutivo:

> **"¿Cuál es nuestra tasa de resolución por severidad este mes?"**
> — Dra. Sandra Okonkwo, CEO

El reporte técnico de telemetría sabe cuántos eventos técnicos ocurrieron, pero **no sabe qué incidencias de negocio se registraron, con qué severidad, en qué país, cuánto tardaron en resolverse, ni quién las resolvió**. Esa información vive exclusivamente en el gestor de incidencias (`incidents` + `incident_events`), y hoy solo se puede consultar mediante llamadas individuales a la API — no existe un consolidado ejecutivo.

---

## Fase 2 — Diseño del Pipeline

### 2.1 Propósito del Pipeline

> **Producir el consolidado ejecutivo de incidencias que alimenta el reporte semanal de la Dra. Okonkwo y el dashboard de cumplimiento de Claire Whitfield, con la cadencia, granularidad y trazabilidad que exige una revisión regulatoria HIPAA/UK GDPR.**

Este pipeline responde preguntas que hoy nadie en HealthCore puede responder de forma confiable.

### KPIs a calcular (según company-BRIEFING)

De la sección "KPIs a medir" del company-BRIEFING de data pipelines:

| KPI | Fórmula | Para quién |
|---|---|---|
| **Volumen de incidencias por severidad** | `COUNT(*) GROUP BY severity` | Dra. Okonkwo, Claire Whitfield |
| **Volumen de incidencias por país** | `COUNT(*) GROUP BY country` | Claire Whitfield (UK vs US) |
| **Tiempo medio de resolución (MTTR)** | `AVG( resolved_at - created_at )` por severidad | Dra. Okonkwo, James Osei |
| **Tasa de reincidencia (reopened/total)** | `COUNT(reopened) / COUNT(*)` | Claire Whitfield |
| **Incidencias críticas abiertas** | `COUNT(*) WHERE severity = 'Crítica' AND status NOT IN ('Resuelto', 'Cerrado')` | Dra. Okonkwo (alerta) |
| **Distribución por área responsable** | `COUNT(*) GROUP BY responsible_area` | Diane Foster, James Osei |
| **Tasa de cumplimiento de SLA** | `COUNT(MTTR < umbral) / COUNT(*)` por severidad (Crítica < 72h, Alta < 7d) | Claire Whitfield |

### Métricas obligatorias que alimentan estos KPIs

De la telemetría y del gestor de incidencias:

| Métrica | Fuente | Evento/proceso relacionado |
|---|---|---|
| `incident_created` | `incident_events` (event_type = "created") | Cada alta de incidencia |
| `incident_resolved` | `incident_events` (event_type = "status_changed", new_value = "resolved") | Cada resolución |
| `incident_reopened` | `incident_events` (event_type = "status_changed", new_value = "reopened") | Cada reapertura |
| `incident_severity` | `incidents.severity` | Nivel de severidad asignado |
| `incident_country` | `incidents.country` (derivado de clinic_location) | País de la incidencia |
| `incident_area` | `incidents.responsible_area` | Área responsable |
| `incident_mttr` | Diferencia entre `resolved_at` y `created_at` | Tiempo hasta resolución |

### 2.2 Formato de extracción

| Aspecto | Especificación |
|---|---|
| **Fuente primaria** | Tabla `incidents` en SQLite/Supabase (gestor de incidencias) |
| **Fuente secundaria** | Tabla `incident_events` (log de auditoría) |
| **Formato de origen** | Filas SQL con tipos: `text`, `timestamptz` (ISO 8601) |
| **Volumen estimado** | ~50-200 incidencias/mes (operacional, no transaccional) |
| **Frecuencia de actualización** | Las incidencias se actualizan varias veces al día; el pipeline corre con **cadencia diaria** (una vez cada 24h, al final del día hábil) |
| **Modo de extracción** | **Incremental con ventana de reprocesamiento**: extraer registros cuyo `updated_at` sea posterior al watermark, **más** todas las incidencias creadas en los últimos 7 días (aunque su `updated_at` no haya cambiado). Esto garantiza que eventos tardíos —como un cambio de severidad en una incidencia de días anteriores— se recalculen sin inflar los números. |
| **Ventana de reprocesamiento** | 7 días hacia atrás desde la fecha de ejecución. Configurable por parámetro del flow. |
| **Clave de deduplicación** | `(incident_id, period_date)` en detail; `period_date` en summary. Garantiza que el UPSERT reemplace la fila existente sin duplicar. |

### 2.3 Flujo de datos (diagrama Mermaid)

```mermaid
flowchart LR
    subgraph Extracción
        A1[(incidents)] -->|"Incremental<br/>(updated_at)"| B[Extractor]
        A2[(incident_events)] -->|"Join por<br/>incident_id"| B
    end

    subgraph Transformación
        B --> C[Calcular MTTR<br/>por incidencia]
        C --> D[Clasificar por<br/>severidad, país, área]
        D --> E[Calcular KPIs<br/>agregados]
        E --> F[Detectar<br/>incidencias críticas<br/>abiertas]
    end

    subgraph Carga
        F --> G[(reporting.incident_kpi_summary<br/>Una fila por período)]
        F --> H[(reporting.incident_kpi_detail<br/>Una fila por incidencia)]
    end

    style A1 fill:#f9f,stroke:#333
    style A2 fill:#f9f,stroke:#333
    style G fill:#bbf,stroke:#333
    style H fill:#bbf,stroke:#333
```

### 2.4 Estrategia contra duplicados

La fuente (`incidents`) actualiza **registros existentes** cuando una incidencia cambia de estado, responsable o asignación. Esto crea el riesgo de duplicados si el pipeline no distingue entre "nueva fila" y "actualización de fila existente".

**Estrategia: Merge basado en `updated_at` con clave natural `incident_id`**

1. **Marcador de progreso (watermark):** El pipeline mantiene un registro del último `updated_at` procesado (en una tabla de control `pipeline_watermarks` o un archivo de estado).
2. **Extracción incremental:** En cada ejecución, extrae solo las filas donde `incidents.updated_at > watermark`.
3. **UPSERT por `incident_id`:** En la tabla de destino `reporting.incident_kpi_detail`, se usa `INSERT ... ON CONFLICT (incident_id) DO UPDATE` para reemplazar la fila existente con los datos actualizados.
4. **Granularidad de detección:** Se compara el `updated_at` de la fila extraída con el `updated_at` almacenado en la tabla de destino. Si son iguales, se omite la actualización (optimización).
5. **Agregados recalculados:** Después del UPSERT, se recalculan los KPIs agregados en `reporting.incident_kpi_summary` para el período afectado.

**Caso específico:** Cuando una incidencia pasa de `open` → `resolved`, el `updated_at` cambia. En la siguiente ejecución incremental, el pipeline detecta el cambio, recalcula el MTTR (ahora con fecha de resolución) y actualiza la fila en la tabla de detalle. Las agregaciones se recalculan automáticamente.

**Eventos tardíos:** Un incidente creado el 2025-12-18 que se actualiza (cambio de severidad) el 2025-12-20 —después de que el pipeline ya publicó KPIs del 2025-12-18— se captura gracias a la ventana de reprocesamiento de 7 días. El pipeline de hoy extrae tanto la incidencia (por su `updated_at` reciente) como todas las incidencias creadas en los últimos 7 días, recalcula los KPIs del período afectado, y el UPSERT reemplaza la fila de KPI diaria sin duplicar. El campo `_pipeline_updated_at` se actualiza, dejando trazabilidad de que se recalculó posteriormente.

### 2.5 Tablas de destino y endpoints

#### Tablas destino (esquema `reporting`)

**`reporting.incident_kpi_detail`** — Una fila por incidencia por período:

```sql
CREATE TABLE reporting.incident_kpi_detail (
    incident_id TEXT PRIMARY KEY,
    period TEXT NOT NULL,              -- '2026-12' (YYYY-MM)
    title TEXT NOT NULL,
    incident_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    country TEXT NOT NULL,
    channel TEXT NOT NULL,
    responsible_area TEXT NOT NULL,
    status TEXT NOT NULL,
    is_reopened BOOLEAN DEFAULT FALSE,
    created_at TEXT NOT NULL,
    resolved_at TEXT,                  -- NULL si no resuelta
    mttr_seconds INTEGER,             -- Diferencia en segundos, NULL si no resuelta
    updated_at TEXT NOT NULL,
    _pipeline_updated_at TEXT NOT NULL -- Trazabilidad del pipeline
);
```

**`reporting.incident_kpi_summary`** — KPIs agregados por período:

```sql
CREATE TABLE reporting.incident_kpi_summary (
    period TEXT NOT NULL,              -- '2026-12' (YYYY-MM)
    severity TEXT NOT NULL,
    country TEXT NOT NULL,
    total_incidents INTEGER NOT NULL,
    open_incidents INTEGER NOT NULL,
    resolved_incidents INTEGER NOT NULL,
    reopened_incidents INTEGER NOT NULL,
    avg_mttr_seconds INTEGER,
    max_mttr_seconds INTEGER,
    min_mttr_seconds INTEGER,
    critical_open INTEGER NOT NULL,
    PRIMARY KEY (period, severity, country)
);
```

#### Endpoints nuevos en `services/reporting/`

| Endpoint | Método | Propósito |
|---|---|---|
| `GET /reporting/health` | GET | Estado del pipeline (última ejecución, watermark) |
| `POST /reporting/pipeline/trigger` | POST | Disparo manual del pipeline (fuera de la cadencia diaria) |
| `GET /reporting/kpis/summary?period=2026-12` | GET | KPIs agregados por período, con filtros opcionales por `severity`, `country` |
| `GET /reporting/kpis/detail?period=2026-12&severity=critical` | GET | Detalle por incidencia para un período y filtros |
| `GET /reporting/kpis/critical-open` | GET | Alerta: lista de incidencias críticas aún abiertas |

Estos endpoints viven en `services/reporting/`, **completamente separados** de:
- `services/telemetry/` y su endpoint `GET /telemetry/report`
- La tabla `telemetry_events` (los datos fuente siguen siendo `incidents` + `incident_events`)

### 2.6 Orquestación con Prefect (borrador conceptual simplificado)

> **Nota:** Este borrador muestra la estructura básica del pipeline (extracción → transformación → carga). La versión completa con 9 tasks, detección de concurrencia, validación de volumen y trazabilidad extendida está documentada en la **Fase 4 — Mapeo a Prefect** (§4.1).

```python
from prefect import flow, task

@task
def extract_incidents(watermark: str, reprocess_window_days: int = 7) -> list[dict]:
    """Extracción incremental con ventana de reprocesamiento para eventos tardíos.

    Trae:
    1. Incidencias con updated_at > watermark (incremental normal)
    2. Incidencias creadas en los últimos N días (ventana de reprocesamiento)

    Esto asegura que cambios en incidencias de días anteriores (eventos tardíos)
    se recalculen sin necesidad de un backfill completo.
    """
    ...

@task
def extract_events(incident_ids: list[str]) -> list[dict]:
    """Extracción de incident_events para las incidencias detectadas."""
    ...

@task
def compute_kpis(incidents: list[dict], events: list[dict]) -> tuple[list, list]:
    """Calcular MTTR, clasificar, detectar reincidencias, calcular agregados."""
    ...

@task
def upsert_detail(rows: list[dict]) -> None:
    """UPSERT en reporting.incident_kpi_detail."""
    ...

@task
def upsert_summary(aggregates: list[dict]) -> None:
    """UPSERT en reporting.incident_kpi_summary."""
    ...

@flow
def incident_executive_pipeline():
    watermark = load_watermark()
    incidents = extract_incidents(watermark, reprocess_window_days=7)
    if not incidents:
        return
    incident_ids = [inc["incident_id"] for inc in incidents]
    events = extract_events(incident_ids)
    detail_rows, summary_rows = compute_kpis(incidents, events)
    upsert_detail(detail_rows)
    upsert_summary(summary_rows)
    save_watermark(max(inc["updated_at"] for inc in incidents))
```

---

## Fase 3 — Resiliencia e Idempotencia

### 3.1 Estrategia de idempotencia

El pipeline debe garantizar que **re-ejecutarlo tras un fallo no corrompe ni duplica datos**. La estrategia combina tres mecanismos:

#### UPSERT como operación base

La tabla `reporting.incident_kpi_detail` usa `incident_id` como `PRIMARY KEY`. La carga se realiza mediante `INSERT ... ON CONFLICT (incident_id) DO UPDATE`. Esto significa que:

- Si una fila **no existe** (primera vez que se ve esa incidencia), se inserta.
- Si una fila **ya existe** (incidencia ya procesada en una ejecución anterior), se actualizan sus campos con los nuevos valores.
- **No hay duplicados posibles** porque la clave primaria es unívoca por incidencia.

```
Ejecución 1: INSERTS incidente INC-001 → fila creada OK
Ejecución 2 (fallo en mitad de carga): INC-001 ya existe → UPSERT la reemplaza
Ejecución 3 (reintento): INC-001 ya existe con datos correctos → UPSERT sin cambios
```

#### Watermark transaccional

El marcador de progreso (watermark) se guarda **después** de que el upsert haya completado, dentro de la misma transacción. Si el pipeline falla, el watermark permanece en su valor anterior y la siguiente ejecución reprocesa las mismas incidencias — que son reemplazadas limpiamente por el UPSERT.

```
flowchart LR
    A[Extraer incidents<br/>WHERE updated_at > watermark] --> B[Calcular KPIs]
    B --> C[UPSERT en<br/>detail y summary]
    C --> D[Guardar nuevo<br/>watermark]
    D --> E[✅ OK]
    C -.->|❌ Fallo| F[Watermark sin cambios]
    F -.->|Reintento| A
```

#### Campo `_pipeline_updated_at` para trazabilidad

Cada fila en `reporting.incident_kpi_detail` incluye `_pipeline_updated_at` con la marca temporal de la ejecución del pipeline. Esto permite:
- Verificar en producción cuándo se actualizó cada fila por última vez
- Detectar si una re-ejecución dejó datos sin actualizar
- Auditar la cobertura del pipeline sin mirar logs externos

### 3.2 Prevención de corridas concurrentes

**Problema:** El schedule dispara el pipeline a las 23:00 UTC, pero Claire Whitfield dispara uno manual a las 22:59. Ambos corren en paralelo y compiten por escribir en las mismas tablas.

**Solución — Lock ligero vía `pipeline_runs`:**

```sql
-- Al inicio del flow:
SELECT state FROM pipeline_runs
WHERE flow_name = 'incident_executive_pipeline'
  AND state = 'Running'
ORDER BY started_at DESC
LIMIT 1;

-- Si existe un Running, la nueva corrida se aborta silenciosamente
-- con un log de advertencia.
```

El flujo es:

```
1. Pipeline A (schedule 23:00) inicia → INSERT en pipeline_runs con state='Running'
2. Pipeline B (manual 22:59, se solapó) inicia → detecta un Running activo → aborta
3. Pipeline A termina → UPDATE pipeline_runs SET state='Completed'
4. Pipeline B podría reintentar en el próximo ciclo
```

**¿Por qué no un advisory lock de PostgreSQL?** Porque en desarrollo usamos SQLite, que no soporta `pg_advisory_lock`. La solución sobre `pipeline_runs` es portable entre SQLite y Supabase/PostgreSQL.

**Nota sobre el UPSERT concurrente:** Si dos pipelines llegaran a escribir simultáneamente (ej. por un error en la detección de concurrencia), el `INSERT ... ON CONFLICT DO UPDATE` garantiza que la última escritura "gana" sin duplicar filas. La ventana de concurrencia es pequeña y el resultado final es consistente (los datos más frescos prevalecen).

### 3.3 ¿Qué pasa si el fallo ocurre en la fase de carga?

| Escenario | Consecuencia | Recuperación |
|---|---|---|
| Fallo **antes del primer UPSERT** | No se escribió nada | El watermark no cambió. Al reintentar, reprocesa todo igual que la primera vez. |
| Fallo **a mitad del UPSERT** | Algunas filas de detail se actualizaron, otras no. El summary puede estar incompleto. | El watermark no cambió. Al reintentar, los UPSERTs reemplazan las filas ya escritas y completan las faltantes. El summary se recalcula desde cero para el período. |
| Fallo **después del UPSERT pero antes de guardar el watermark** | Todos los datos se escribieron correctamente pero el progreso no se marcó. | Al reintentar, reprocesa las mismas incidencias. El UPSERT detecta que los datos no cambiaron (mismo `updated_at`) y las actualizaciones son no-operativas. |
| Fallo **en la extracción** (fuente caída) | No hay datos que cargar. | El flow termina con estado `Failed`. El watermark no cambia. El reintento ocurre en la siguiente ventana programada o manualmente. |

### 3.4 Log de ejecución del pipeline (run log)

Cada ejecución del pipeline registra los siguientes campos en una tabla `pipeline_runs` (o estructura equivalente):

| Campo | Ejemplo | ¿Por qué es necesario? |
|---|---|---|
| `run_id` | `run-20261220-001` | Identificador único de la ejecución. Necesario para correlacionar con logs de aplicación, alertas y consultas de soporte. |
| `flow_name` | `incident_executive_pipeline` | Nombre del flow ejecutado. Permite filtrar ejecuciones por pipeline en un sistema con múltiples pipelines. |
| `started_at` | `2026-12-20T23:00:00Z` | Marca temporal de inicio. Necesaria para calcular duración, detectar ejecuciones colgadas (started_at sin finished_at), y auditar la cadencia SLA. |
| `finished_at` | `2026-12-20T23:02:31Z` | Marca temporal de fin. Diferencia con `started_at` → duración de la ejecución. Permite detectar degradaciones de rendimiento. |
| **`execution_time_seconds`** | `151` | Duración total en segundos. Se añade como campo calculado para facilitar consultas sin tener que restar fechas. Útil para alertar si el pipeline se alarga más de lo normal (ej. +3σ). |
| `watermark_start` | `2026-12-19T23:00:00Z` | Valor del watermark al inicio. Necesario para saber qué rango de datos cubrió esta ejecución. Sin esto no se puede auditar si hubo saltos en la cobertura. |
| `watermark_end` | `2026-12-20T23:00:00Z` | Nuevo valor del watermark al finalizar. Permite verificar que el avance fue correcto. |
| `rows_extracted` | `7` | Número de incidencias extraídas de la fuente. Sirve para detectar anomalías (ej. 0 filas cuando se esperaban 15 puede indicar un error en la extracción o un watermark corrupto). |
| `rows_upserted_detail` | `7` | Número de filas insertadas o actualizadas en la tabla de detalle. Debería coincidir con `rows_extracted`. Una discrepancia indica un problema de lógica. |
| `rows_upserted_summary` | `4` | Número de filas insertadas o actualizadas en la tabla de summary. |
| `state` | `Completed`, `Failed`, `Running` | Estado final de la ejecución. Necesario para alertar sobre fallos. |
| `error_message` | `ConnectionError: Supabase unreachable` | Mensaje de error si falló. Necesario para diagnosticar sin tener que buscar en logs de aplicación externos. |
| `triggered_by` | `schedule`, `manual` | Cómo se inició la ejecución. Distingue ejecuciones programadas de disparos manuales (backfill, debugging). |
| `volume_warnings` | `{"anomaly_type": "burst", "ratio_vs_avg": 3.2}` | JSON con alertas de volumen si se detectan anomalías. Ver §3.6. |

### 3.5 Esquema de la tabla de log

```sql
CREATE TABLE pipeline_runs (
    run_id TEXT PRIMARY KEY,
    flow_name TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    execution_time_seconds INTEGER,
    watermark_start TEXT NOT NULL,
    watermark_end TEXT,
    rows_extracted INTEGER DEFAULT 0,
    rows_upserted_detail INTEGER DEFAULT 0,
    rows_upserted_summary INTEGER DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'Running',  -- Running, Completed, Failed
    error_message TEXT,
    triggered_by TEXT NOT NULL DEFAULT 'schedule',
    volume_warnings TEXT   -- JSON: alertas de volumen anómalo
);
```

### 3.6 Validación de volumen — Detectar crecimiento vs. pérdida de datos

**Problema:** Hoy se extrajeron 10 incidentes, ayer 20. ¿Es porque el negocio está decreciendo o porque el pipeline perdió datos?

**Solución — Tres verificaciones:**

1. **Ratio contra promedio histórico:** Al finalizar la extracción, el pipeline calcula:
   ```sql
   SELECT AVG(rows_extracted) as avg_rows
   FROM pipeline_runs
   WHERE flow_name = 'incident_executive_pipeline'
     AND state = 'Completed'
     AND started_at > datetime('now', '-7 days');
   ```
   Si `rows_extracted / avg_rows < 0.5` → **sospecha de pérdida** (alerta).
   Si `rows_extracted / avg_rows > 3.0` → **sospecha de ráfaga o duplicación** (alerta).

2. **Conteo de verificación contra la fuente:** El pipeline ejecuta al inicio:
   ```sql
   SELECT COUNT(*) FROM incidents
   WHERE created_at BETWEEN :watermark_start AND :now;
   ```
   Si el resultado difiere significativamente de `rows_extracted`, hay un problema en la lógica de extracción.

3. **Coherencia detail vs events:** Si se extrajeron 10 incidents pero `incident_events` solo tiene eventos para 2 de ellos, algo está mal (a menos que sean incidencias recién creadas sin eventos).

Las alertas se registran en `pipeline_runs.volume_warnings` y, si son graves, se envían a Slack vía el `SlackWebhook` block.

---

## Fase 4 — Mapeo a Prefect

### 4.1 Flow principal y tasks

#### `incident_executive_pipeline` — Flow único principal

Este flow encapsula la ejecución completa del pipeline. Se dispara por **schedule** (diario a las 23:00 UTC) o **manualmente** (backfill o debugging).

Incluye:
- Prevención de corridas concurrentes (vía `pipeline_runs`)
- Ventana de reprocesamiento de 7 días para eventos tardíos
- Validación de volumen contra promedio histórico
- Detección de ráfagas con alerta en `volume_warnings`

```python
from prefect import flow, task
from prefect.logging import get_run_logger
from datetime import datetime, timedelta

# ── Tasks ──────────────────────────────────────────────────────

@task(retries=2, retry_delay_seconds=60)
def check_concurrent_run(flow_name: str) -> bool:
    """Verifica si ya hay una corrida activa del mismo flow.

    Si hay un Running, aborta la nueva corrida para evitar
    condiciones de carrera en las tablas de destino.
    """
    logger = get_run_logger()
    active = query_db(
        "SELECT run_id FROM pipeline_runs "
        "WHERE flow_name = :flow_name AND state = 'Running' "
        "ORDER BY started_at DESC LIMIT 1",
        flow_name=flow_name,
    )
    if active:
        logger.warning("Corrida concurrente detectada: %s, saltando", active[0]["run_id"])
        return False
    return True

@task(retries=2, retry_delay_seconds=60)
def extract_incidents(watermark: str, reprocess_window_days: int = 7) -> list[dict]:
    """Extracción incremental con ventana de reprocesamiento para eventos tardíos.

    Tasks de extracción.
    Retry: 2 reintentos con 60s de espera si la fuente está caída.

    Trae:
    1. Incidencias con updated_at > watermark (incremental normal)
    2. Incidencias creadas en los últimos N días (ventana de reprocesamiento)
       para que cambios en incidencias viejas (eventos tardíos) se recalculen.
    """
    logger = get_run_logger()
    reprocess_since = (datetime.utcnow() - timedelta(days=reprocess_window_days)).isoformat()
    logger.info("Extracting incidents since %s (reprocess window: %d days, since %s)",
                watermark, reprocess_window_days, reprocess_since)
    rows = query_db(
        """SELECT * FROM incidents
           WHERE updated_at > :watermark
              OR created_at > :reprocess_since
           ORDER BY updated_at ASC""",
        watermark=watermark,
        reprocess_since=reprocess_since,
    )
    return rows

@task(retries=2, retry_delay_seconds=30)
def extract_events(incident_ids: list[str]) -> list[dict]:
    """Extracción de incident_events para las incidencias detectadas.

    Tasks de extracción.
    Puede fallar si incident_ids está vacío (no se ejecuta).
    """
    if not incident_ids:
        return []
    logger = get_run_logger()
    logger.info("Extracting events for %d incidents", len(incident_ids))
    rows = query_db(
        "SELECT * FROM incident_events WHERE incident_id IN :ids ORDER BY event_id",
        ids=incident_ids,
    )
    return rows

@task
def compute_kpis(incidents: list[dict], events: list[dict]) -> tuple[list[dict], list[dict]]:
    """Calcular MTTR, clasificar, detectar reincidencias, calcular agregados.

    Tasks de transformación.
    Operación pura (sin IO): no necesita retry.
    """
    logger = get_run_logger()
    logger.info("Computing KPIs for %d incidents", len(incidents))
    # ... lógica de transformación ...
    return detail_rows, summary_rows

@task(retries=1, retry_delay_seconds=10)
def validate_volume(incidents: list[dict], watermark: str) -> dict:
    """Valida el volumen extraído contra el promedio histórico.

    Detecta:
    - Pérdida de datos (ratio < 0.5 vs promedio 7 días)
    - Ráfagas (ratio > 3.0 vs promedio 7 días)
    - Discrepancias contra conteo directo en la fuente
    """
    logger = get_run_logger()
    n = len(incidents)
    warnings = {}

    # 1. Ratio contra promedio histórico
    avg_rows = query_db(
        "SELECT AVG(rows_extracted) as avg_rows "
        "FROM pipeline_runs "
        "WHERE flow_name = 'incident_executive_pipeline' "
        "  AND state = 'Completed' "
        "  AND started_at > datetime('now', '-7 days')"
    )[0]["avg_rows"]

    if avg_rows and avg_rows > 0:
        ratio = n / avg_rows
        if ratio < 0.5:
            warnings["low_volume"] = {
                "ratio": round(ratio, 2),
                "rows_extracted": n,
                "avg_7_days": round(avg_rows, 1),
            }
            logger.warning("Volumen anómalamente bajo: %d (promedio 7d: %.1f, ratio: %.2f)",
                           n, avg_rows, ratio)
        elif ratio > 3.0:
            warnings["burst"] = {
                "ratio": round(ratio, 2),
                "rows_extracted": n,
                "avg_7_days": round(avg_rows, 1),
            }
            logger.warning("Posible ráfaga: %d incidents (promedio 7d: %.1f, ratio: %.2f)",
                           n, avg_rows, ratio)

    # 2. Conteo de verificación contra la fuente
    source_count = query_db(
        "SELECT COUNT(*) as cnt FROM incidents "
        "WHERE created_at BETWEEN :watermark AND datetime('now')",
        watermark=watermark,
    )[0]["cnt"]
    if abs(source_count - n) > 2:  # tolerancia de 2 filas
        warnings["source_mismatch"] = {
            "rows_extracted": n,
            "rows_in_source": source_count,
        }
        logger.warning("Discrepancia con fuente: extraídas %d, en tabla %d", n, source_count)

    return warnings

@task(retries=1, retry_delay_seconds=10)
def upsert_detail(rows: list[dict]) -> int:
    """UPSERT en reporting.incident_kpi_detail.

    Tasks de carga.
    Si falla, 1 reintento. Si vuelve a fallar, el flow entero se marca Failed.
    """
    logger = get_run_logger()
    logger.info("Upserting %d detail rows", len(rows))
    for row in rows:
        execute_db(
            """INSERT INTO reporting.incident_kpi_detail
               (incident_id, period, title, incident_type, severity, country,
                channel, responsible_area, status, is_reopened,
                created_at, resolved_at, mttr_seconds, updated_at, _pipeline_updated_at)
               VALUES (...)
               ON CONFLICT (incident_id) DO UPDATE SET
                   severity=EXCLUDED.severity, status=EXCLUDED.status,
                   resolved_at=EXCLUDED.resolved_at, mttr_seconds=EXCLUDED.mttr_seconds,
                   updated_at=EXCLUDED.updated_at, _pipeline_updated_at=EXCLUDED._pipeline_updated_at""",
            **row,
        )
    return len(rows)

@task(retries=1, retry_delay_seconds=10)
def upsert_summary(rows: list[dict]) -> int:
    """UPSERT en reporting.incident_kpi_summary.

    Tasks de carga.
    """
    logger = get_run_logger()
    logger.info("Upserting %d summary rows", len(rows))
    for row in rows:
        execute_db(
            """INSERT INTO reporting.incident_kpi_summary
               (period, severity, country, total_incidents, open_incidents,
                resolved_incidents, reopened_incidents, avg_mttr_seconds,
                max_mttr_seconds, min_mttr_seconds, critical_open)
               VALUES (...)
               ON CONFLICT (period, severity, country) DO UPDATE SET
                   total_incidents=EXCLUDED.total_incidents, ...""",
            **row,
        )
    return len(rows)

@task
def save_watermark(new_watermark: str) -> None:
    """Persiste el nuevo watermark tras una ejecución exitosa."""
    logger = get_run_logger()
    logger.info("Saving watermark: %s", new_watermark)
    store_watermark(new_watermark)

@task
def log_run(run_id: str, state: str, metrics: dict) -> None:
    """Registra la ejecución en pipeline_runs."""
    execute_db(
        """INSERT INTO pipeline_runs
           (run_id, flow_name, started_at, finished_at, execution_time_seconds,
            watermark_start, watermark_end, rows_extracted,
            rows_upserted_detail, rows_upserted_summary,
            state, error_message, triggered_by, volume_warnings)
           VALUES (...)""",
        **metrics,
    )

# ── Flow principal ─────────────────────────────────────────────

@flow(
    name="incident_executive_pipeline",
    description="Consolidado ejecutivo de incidencias para Dra. Okonkwo y Claire Whitfield",
    version="1.0.0",
)
def incident_executive_pipeline(triggered_by: str = "schedule"):
    """Flow principal: extrae, transforma y carga KPIs de incidencias."""
    run_id = f"run-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}"
    started_at = datetime.utcnow()
    watermark = load_watermark()

    # ── Prevención de concurrencia ──
    can_proceed = check_concurrent_run("incident_executive_pipeline")
    if not can_proceed:
        log_run(run_id, "Cancelled", {
            "started_at": started_at.isoformat(),
            "state": "Cancelled",
            "triggered_by": triggered_by,
            "error_message": "Concurrent run detected, skipped",
        })
        return

    # ── Extracción (con ventana de reprocesamiento de 7 días) ──
    incidents = extract_incidents(watermark, reprocess_window_days=7)
    if not incidents:
        log_run(run_id, "Completed", {
            "started_at": started_at.isoformat(),
            "finished_at": datetime.utcnow().isoformat(),
            "state": "Completed",
            "watermark_start": watermark,
            "rows_extracted": 0,
            "triggered_by": triggered_by,
        })
        return

    # ── Validación de volumen ──
    volume_warnings = validate_volume(incidents, watermark)

    # ── Transformación ──
    incident_ids = [inc["incident_id"] for inc in incidents]
    events = extract_events(incident_ids)
    detail_rows, summary_rows = compute_kpis(incidents, events)

    # ── Carga ──
    n_detail = upsert_detail(detail_rows)
    n_summary = upsert_summary(summary_rows)

    # ── Watermark ──
    new_watermark = max(inc["updated_at"] for inc in incidents)
    save_watermark(new_watermark)

    # ── Log de finalización ──
    finished_at = datetime.utcnow()
    execution_time = int((finished_at - started_at).total_seconds())
    log_run(run_id, "Completed", {
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "execution_time_seconds": execution_time,
        "watermark_start": watermark,
        "watermark_end": new_watermark,
        "rows_extracted": len(incidents),
        "rows_upserted_detail": n_detail,
        "rows_upserted_summary": n_summary,
        "state": "Completed",
        "triggered_by": triggered_by,
        "volume_warnings": json.dumps(volume_warnings) if volume_warnings else None,
    })
```

### 4.2 Silencio vs. ausencia real — Reglas para el dashboard

**Problema:** El dashboard muestra "0 incidentes críticos". ¿Es porque realmente no hay ninguno, o porque el pipeline no corrió, o porque la BD estuvo caída?

**Regla de oro:** El dashboard **nunca debe mostrar 0 como valor real si no hay una corrida exitosa que lo respalde**.

| Señal en `pipeline_runs` | Significado | Acción en dashboard |
|---|---|---|
| Último registro con `state = 'Completed'` y `finished_at` < hoy | Pipeline corrió OK. Los KPIs son confiables. | Mostrar KPIs normalmente. |
| Último registro con `state = 'Failed'` | Pipeline falló. Los KPIs pueden estar desactualizados. | Mostrar banner: "⚠️ KPIs no actualizados. Última corrida: [fecha] falló". |
| Último registro con `state = 'Running'` y `started_at` > 30 min | Pipeline colgado. | Mostrar banner: "⚠️ Pipeline en ejecución desde hace >30 min". |
| No hay registros en `pipeline_runs` | Pipeline nunca se ha ejecutado. | Mostrar banner: "📡 Pipeline no iniciado. Los KPIs estarán disponibles tras la primera ejecución programada (23:00 UTC)". |
| Último `Completed` con `rows_extracted = 0` | Pipeline corrió, no había datos nuevos. | Mostrar: "✅ Actualizado — Sin cambios desde la última corrida". No mostrar 0 como KPI. |
| Último `Completed` con `volume_warnings` no vacío | Se detectó una anomalía de volumen (ráfaga o pérdida). | Mostrar badge: "⚠️ Volumen anómalo detectado" con tooltip explicativo. |

**Implementación en `GET /reporting/health`:**

```python
@router.get("/health")
def reporting_health() -> dict:
    last_run = query_db(
        "SELECT * FROM pipeline_runs "
        "WHERE flow_name = 'incident_executive_pipeline' "
        "ORDER BY started_at DESC LIMIT 1"
    )
    if not last_run:
        return {
            "status": "not_initialized",
            "kpis_available": False,
            "message": "Pipeline no iniciado. Los KPIs estarán disponibles tras la primera ejecución.",
        }
    if last_run["state"] != "Completed":
        return {
            "status": "degraded",
            "kpis_available": False,
            "last_run_state": last_run["state"],
            "last_run_at": last_run.get("started_at"),
            "message": f"KPIs no actualizados. Última corrida: {last_run['state']}",
        }
    return {
        "status": "healthy",
        "kpis_available": True,
        "last_run": {
            "run_id": last_run["run_id"],
            "finished_at": last_run["finished_at"],
            "rows_extracted": last_run["rows_extracted"],
            "execution_time_seconds": last_run["execution_time_seconds"],
            "volume_warnings": last_run.get("volume_warnings"),
        },
    }
```

### 4.3 States relevantes

| State | ¿Cuándo ocurre? | Acción |
|---|---|---|
| **Running** | Desde que el flow se dispara hasta que termina. También visible task a task durante la ejecución. | Consultar logs en tiempo real. Si un task concreto queda en Running por más de 5 min, investigar posible bloqueo. |
| **Completed** | El flow terminó sin errores. Todas las tasks se ejecutaron correctamente. | Normal. Verificar métricas en el run log. |
| **Failed** | Una task crítica falló después de agotar los reintentos. El flow se detiene. | Alerta automática a Slack/email. El watermark no se actualizó → el siguiente reintento reprocesa los mismos datos sin duplicar. |
| **Crashed** | El proceso del agente Prefect murió inesperadamente (OOM, kill externo). | Requiere intervención manual. El watermark no cambió. Revisar si la mitad de las tareas alcanzaron a completarse. |
| **Cancelled** | El operador canceló el flow manualmente desde la UI de Prefect, o se detectó una corrida concurrente. | Ninguna — el operador es responsable de decidir si reintentar. Las cancelaciones por concurrencia son esperadas y no requieren acción. |

### 4.4 Configuración y credenciales como Prefect blocks

| Recurso | Tipo de Block | Propósito |
|---|---|---|
| **Conexión a Supabase** | `SupabaseCredentials` (custom) o `SQLAlchemy Connector` | URL de Supabase (`SUPABASE_URL`), `service_role_key` para autenticación. Permite al pipeline leer de `incidents` y escribir en `reporting.*`. |
| **Conexión a SQLite (dev)** | `LocalFileSystem` + `Path` | Ruta al archivo SQLite local para desarrollo local sin infraestructura. |
| **Watermark storage** | `JSON` block o `Secret` | Almacena el último watermark como un valor JSON simple `{"last_updated_at": "..."}`. |
| **Notificaciones** | `SlackWebhook` | Envía alerta si el pipeline falla, si se detectan incidencias críticas abiertas, o si hay alertas de volumen (`volume_warnings`). |
| **Schedule** | `Deployment Schedule` | Configuración de cron para ejecución diaria a las 23:00 UTC. |
| **Log table** | (No es un block, es la tabla `pipeline_runs` en Supabase) | Almacena el registro de ejecuciones. Se escribe directamente desde `log_run()` task. |
| **Promedio histórico** | (Consulta a `pipeline_runs`) | Se usa en `validate_volume()` para calcular el promedio de `rows_extracted` de los últimos 7 días. No requiere block aparte. |

### 4.5 Segundo flow opcional: backfill

```python
@flow(name="incident_backfill")
def incident_backfill(start_period: str, end_period: str):
    """Backfill: reprocesa un rango completo de períodos.

    Útil cuando se detecta un error en la lógica de transformación
    y hay que regenerar KPIs históricos. Ignora el watermark y
    extrae TODAS las incidencias en el rango de fechas especificado.
    """
    incidents = extract_all_incidents(start_period, end_period)
    events = extract_all_events(start_period, end_period)
    detail_rows, summary_rows = compute_kpis(incidents, events)
    upsert_detail(detail_rows)
    upsert_summary(summary_rows)
```

Este flow es útil para:
- Corregir KPIs históricos tras un cambio en la lógica de transformación
- Poblar la tabla por primera vez (backfill inicial)
- Verificar la corrección de los datos sin alterar la ejecución programada

---

## Fase 5 — Integración con la aplicación (solo diseño)

### 5.1 Endpoints del servicio de reporting

Se crea un nuevo servicio `services/reporting/` (independiente de `services/telemetry/`) que expone los resultados del pipeline a la UI y a consumidores externos.

| Método | Ruta | Propósito | ¿Quién lo consume? |
|---|---|---|---|
| `GET` | `/reporting/health` | Health-check del servicio de reporting | Dra. Okonkwo (dashboard), operaciones |
| `POST` | `/reporting/pipeline/trigger` | Disparar ejecución del pipeline manualmente | Claire Whitfield, DevOps |
| `GET` | `/reporting/kpis/summary` | KPIs consolidados para el dashboard ejecutivo | Dra. Okonkwo (dashboard) |

#### GET `/reporting/health`

```python
# Conceptual — services/reporting/api.py

@router.get("/health")
def reporting_health() -> dict:
    """Health-check del servicio de reporting.

    Verifica:
    - Conexión a Supabase (o SQLite en dev)
    - Existencia de las tablas reporting.incident_kpi_detail y reporting.incident_kpi_summary
    - Última ejecución exitosa del pipeline en pipeline_runs

    Response (200 OK):
    {
        "status": "healthy",
        "database": "connected",
        "tables": {
            "incident_kpi_detail": True,
            "incident_kpi_summary": True
        },
        "last_pipeline_run": {
            "run_id": "run-20251219-230000",
            "state": "Completed",
            "executed_at": "2025-12-19T23:05:00Z",
            "rows_upserted_detail": 42,
            "rows_upserted_summary": 7
        }
    }
    """
    ...
```

#### POST `/reporting/pipeline/trigger`

```python
# Conceptual — services/reporting/api.py

from data.pipelines.flows import incident_executive_pipeline
from data.pipelines.models import PipelineRunResponse

@router.post("/pipeline/trigger")
def trigger_pipeline(triggered_by: str = "manual") -> PipelineRunResponse:
    """Disparar el pipeline de KPIs ejecutivos manualmente.

    Útil para:
    - Backfill después de una corrección
    - Verificación en desarrollo
    - Ejecución ad-hoc solicitada por Claire Whitfield

    Request body (opcional):
    {
        "triggered_by": "manual"  # o "backfill"
    }

    Response (202 Accepted):
    {
        "run_id": "run-20251219-150000",
        "state": "Running",
        "triggered_by": "manual",
        "started_at": "2025-12-19T15:00:00Z",
        "message": "Pipeline incident_executive_pipeline iniciado"
    }
    """
    # Llama directamente al flow de Prefect desde data/pipelines/
    run = incident_executive_pipeline(triggered_by=triggered_by)
    return PipelineRunResponse(**run)
```

#### GET `/reporting/kpis/summary`

```python
# Conceptual — services/reporting/api.py

from pydantic import BaseModel
from datetime import date
from typing import Optional

class KPISummaryParams(BaseModel):
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    severity: Optional[str] = None
    responsible_area: Optional[str] = None

@router.get("/kpis/summary")
def get_kpi_summary(params: KPISummaryParams = Depends()) -> list[dict]:
    """KPIs consolidados del pipeline ejecutivo.

    Filtros opcionales (query parameters):
    - period_start / period_end: rango de fechas (ISO 8601)
    - severity: filtrar por severidad (usa valores del catálogo: Crítica, Alta, Media, Baja)
    - responsible_area: filtrar por área responsable (valores del catálogo)

    Response (200 OK):
    [
        {
            "period_date": "2025-12-18",
            "total_incidents": 15,
            "by_severity": {
                "Crítica":  2,
                "Alta":     5,
                "Media":    6,
                "Baja":     2
            },
            "by_area": {
                "Operaciones Clínicas": 4,
                "Infraestructura TI": 5,
                "Atención al Paciente": 3,
                "Facturación y Cobros": 2,
                "Laboratorio": 1,
                "Farmacia": 0,
                "Administración General": 0
            },
            "mttr_hours": 4.5,
            "p95_mttr_hours": 12.0,
            "reopened_rate": 0.05,
            "critical_open": 1
        }
    ]

    Notas:
    - Los valores de severity y responsible_area usan EXACTAMENTE los mismos
      strings definidos en services/incident_manager/catalogs.json
    - El campo period_date corresponde a la fecha del período de agregación (YYYY-MM-DD)
    """
    ...
```

### 5.2 Separación explícita de servicios

| Aspecto | `services/telemetry/` | `services/reporting/` (nuevo) |
|---|---|---|
| **Propósito** | Ingeniería: eventos crudos de UI, rendimiento, errores | Negocio: KPIs ejecutivos de incidencias |
| **Fuente de datos** | `telemetry_events` (tabla en Supabase) | `incidents` + `incident_events` + `reporting.*` (tablas en Supabase) |
| **Audiencia** | Equipo de ingeniería, debugging técnico | Dra. Okonkwo, Claire Whitfield, gerencia |
| **Trigger** | Event-driven (la UI envía eventos en tiempo real) | Schedule diario (23:00 UTC) + manual |
| **Volumen** | Alto (cientos de eventos/día) | Bajo (decenas de filas de KPIs/día) |
| **Latencia esperada** | Tiempo real (segundos) | Diaria (batch) |
| **Endpoint existente** | `GET /telemetry/report` | `GET /reporting/kpis/summary` |

**Regla**: `services/reporting/` **nunca** lee de `telemetry_events`. El pipeline ejecutivo se construye exclusivamente sobre `incidents` e `incident_events` del módulo `services/incident_manager/`.

### 5.3 Alineación de vocabulario con el dominio

Todos los campos que expone `services/reporting/` deben usar los valores exactos definidos en `services/incident_manager/catalogs.json`.

| Catálogo | Valores (de catalogs.json) | ¿Dónde se usa en reporting? |
|---|---|---|
| `incident_types` | `Disponibilidad de clínica/sede`, `Falla de sistema`, `Violación de datos/seguridad`, `Error de facturación/cobro`, `Problema de laboratorio`, `Problema de farmacia`, `Otro` | Desglose en KPI detail |
| `severities` | `Crítica`, `Alta`, `Media`, `Baja` | Filtro en `GET /kpis/summary`, desglose `by_severity` |
| `channels` | `Portal del paciente`, `App móvil`, `Call center`, `Correo electrónico`, `Presencial` | Métrica de canal en detail |
| `areas` | `Operaciones Clínicas`, `Infraestructura TI`, `Atención al Paciente`, `Facturación y Cobros`, `Laboratorio`, `Farmacia`, `Administración General` | Filtro en `GET /kpis/summary`, desglose `by_area` |
| `statuses` | `Abierto`, `Asignado`, `En Progreso`, `Resuelto`, `Cerrado` | Cálculo de `critical_open` (cualquier estado excepto `Resuelto` y `Cerrado`) |
| `closed_statuses` | `Resuelto`, `Cerrado` | Determinación de incidentes cerrados para MTTR |

**Importante**: Aunque el BRIEFING de HealthCore usa términos en inglés (ej. `system_outage`, `critical`, `clinical_operations`), el pipeline y los endpoints de reporting deben usar exclusivamente los valores en español de `catalogs.json`. Si en el futuro se necesita una interfaz en inglés, se crea un mapping en la capa de presentación (UI), **no** en el pipeline ni en la API.

### 5.4 Integración desde la UI (backoffice)

El dashboard existente en `uis/backoffice/incidents/` puede consumir los nuevos endpoints:

```javascript
// Conceptual — uis/backoffice/incidents/app.js

// 1. Health check al cargar el dashboard
fetch("/reporting/health")
  .then(r => r.json())
  .then(data => {
    if (data.last_pipeline_run?.state !== "Completed") {
      showAlert("⚠️ Los KPIs ejecutivos no están actualizados");
    }
  });

// 2. Cargar KPIs al abrir la vista de dashboard
fetch("/reporting/kpis/summary?period_start=2025-12-01&period_end=2025-12-19")
  .then(r => r.json())
  .then(renderKpiCards);  // Renderiza las tarjetas de KPIs

// 3. Botón "Refrescar KPIs" (solo para Claire Whitfield / admin)
document.getElementById("refresh-kpis").onclick = () => {
  fetch("/reporting/pipeline/trigger", { method: "POST" })
    .then(r => r.json())
    .then(data => {
      showToast(`Pipeline iniciado: ${data.run_id}`);
    });
};
```

### 5.5 Resumen de integración

```
┌─────────────────────┐     ┌──────────────────────────┐     ┌──────────────────┐
│  services/incident  │ ──> │  data/pipelines/         │ ──> │  services/       │
│  _manager/          │     │  (Prefect flows + KPIs)  │     │  reporting/      │
│                     │     │                          │     │  (FastAPI)       │
│  - incidents        │     │  incident_executive_     │     │                  │
│  - incident_events  │     │  pipeline()              │     │  GET /health     │
│                     │     │                          │     │  POST /trigger   │
│                     │     │  compute_kpis()          │     │  GET /kpis/      │
│                     │     │  upsert_detail/summary() │     │      summary     │
└─────────────────────┘     └──────────────────────────┘     └────────┬─────────┘
                                                                      │
                                                                      ▼
                                                           ┌──────────────────┐
                                                           │  uis/backoffice/ │
                                                           │  incidents/      │
                                                           │                  │
                                                           │  Dashboard KPIs  │
                                                           │  Botón refresh   │
                                                           │  Health alert    │
                                                           └──────────────────┘
```

---

## Resumen general del pipeline

El diseño completo del pipeline ejecutivo de incidencias abarca:

1. **Estado actual** — Telemetría (ingeniería) e Incident Manager (negocio) coexisten sin compartir datos. El pipeline llena ese vacío desde el lado de negocio.
2. **KPIs y extracción** — 6 KPIs ejecutivos, extracción incremental con **ventana de reprocesamiento de 7 días** para eventos tardíos, UPSERT con deduplicación por `(incident_id, period_date)`, dos tablas destino (`detail` y `summary`).
3. **Resiliencia** — Idempotencia vía UPSERT + watermark + `_pipeline_updated_at`. 5 escenarios de fallo cubiertos. **Prevención de corridas concurrentes** vía `pipeline_runs`. Run log con 13 campos de trazabilidad (incluye `execution_time_seconds` y `volume_warnings`). **Validación de volumen** contra promedio histórico para detectar pérdidas o ráfagas.
4. **Prefect** — Flow único con 9 tasks (añadidos `check_concurrent_run` y `validate_volume`), 5 estados, 7 bloques de configuración. Backfill flow para reprocesamiento histórico. **Detección de ráfagas** con alerta en `volume_warnings`.
5. **Integración** — 3 endpoints REST en `services/reporting/`, vocabulario alineado con `catalogs.json`, separación total de `services/telemetry/`. **Reglas de dashboard** para distinguir silencio vs. ausencia real (nunca mostrar 0 sin una corrida exitosa que lo respalde).