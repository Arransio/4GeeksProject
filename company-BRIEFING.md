# HealthCore — Company Briefing (Data Pipelines)

## Destination Tables

### reporting.incident_kpi_detail

Una fila por incidencia por período. Almacena el detalle de cada incidencia
procesada por el pipeline ejecutivo.

| Columna | Tipo | Descripción |
|---|---|---|
| `incident_id` | TEXT PK | Identificador único de la incidencia |
| `period` | TEXT | Período YYYY-MM |
| `title` | TEXT | Título de la incidencia |
| `incident_type` | TEXT | Tipo (catálogo) |
| `severity` | TEXT | Severidad (catálogo) |
| `country` | TEXT | País (Estados Unidos / Reino Unido) |
| `channel` | TEXT | Canal de entrada |
| `responsible_area` | TEXT | Área responsable |
| `status` | TEXT | Estado actual |
| `is_reopened` | INTEGER | 1 si fue reabierta, 0 si no |
| `created_at` | TEXT | Fecha de creación (ISO 8601) |
| `resolved_at` | TEXT | Fecha de resolución (ISO 8601, NULL si no resuelta) |
| `mttr_seconds` | INTEGER | Tiempo de resolución en segundos |
| `sla_compliant` | INTEGER | 1= dentro de SLA, 0= incumplido, NULL= no aplica |
| `updated_at` | TEXT | Última actualización de la incidencia |
| `_pipeline_updated_at` | TEXT | Trazabilidad de cuándo el pipeline procesó esta fila |

### reporting.incident_kpi_summary

KPIs agregados por período, severidad y país.

| Columna | Tipo | Descripción |
|---|---|---|
| `period` | TEXT PK | Período YYYY-MM |
| `severity` | TEXT PK | Severidad |
| `country` | TEXT PK | País |
| `total_incidents` | INTEGER | Total de incidencias en el grupo |
| `open_incidents` | INTEGER | Incidencias abiertas (no resueltas ni cerradas) |
| `resolved_incidents` | INTEGER | Incidencias resueltas |
| `reopened_incidents` | INTEGER | Incidencias reabiertas |
| `avg_mttr_seconds` | INTEGER | MTTR promedio |
| `max_mttr_seconds` | INTEGER | MTTR máximo |
| `min_mttr_seconds` | INTEGER | MTTR mínimo |
| `critical_open` | INTEGER | Incidencias críticas abiertas |
| `sla_compliant_incidents` | INTEGER | Resueltas dentro del SLA |
| `sla_eligible_incidents` | INTEGER | Resueltas con SLA definido |

## KPIs a Medir

| KPI | Fórmula | Para quién |
|---|---|---|
| **Volumen de incidencias por severidad** | `COUNT(*) GROUP BY severity` | Dra. Okonkwo, Claire Whitfield |
| **Volumen de incidencias por país** | `COUNT(*) GROUP BY country` | Claire Whitfield (UK vs US) |
| **Tiempo medio de resolución (MTTR)** | `AVG(resolved_at - created_at)` por severidad | Dra. Okonkwo, James Osei |
| **Tasa de reincidencia (reopened/total)** | `COUNT(reopened) / COUNT(*)` | Claire Whitfield |
| **Incidencias críticas abiertas** | `COUNT(*) WHERE severity = 'Crítica' AND status NOT IN ('Resuelto', 'Cerrado')` | Dra. Okonkwo (alerta) |
| **Distribución por área responsable** | `COUNT(*) GROUP BY responsible_area` | Diane Foster, James Osei |
| **Tasa de cumplimiento de SLA** | `COUNT(MTTR < umbral) / COUNT(*)` por severidad (Crítica < 72h, Alta < 7d) | Claire Whitfield |

## SLA Thresholds

| Severidad | SLA | Umbral (segundos) |
|---|---|---|
| Crítica | 72 horas | 259200 |
| Alta | 7 días | 604800 |
| Media | 14 días (implícito) | 1209600 |
| Baja | 30 días (implícito) | 2592000 |

## Data Sources

| Fuente | Tabla | Propósito |
|---|---|---|
| Incident Manager | `incidents` | Datos maestros de incidencias |
| Incident Manager | `incident_events` | Auditoría de cambios de estado (resoluciones, reaperturas) |

## Constraints

- `services/telemetry/` y la tabla `telemetry_events` **no deben ser modificados** por el pipeline.
- `services/incident_manager/analysis.py` **no debe ser modificado** por el pipeline.
- El pipeline debe ser **idempotente**: re-ejecutarlo no debe duplicar datos.
- La tabla `reporting.incident_kpi_detail` usa `incident_id` como clave primaria.
- La tabla `reporting.incident_kpi_summary` usa `(period, severity, country)` como clave primaria compuesta.