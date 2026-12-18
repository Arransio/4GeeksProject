# Plan de telemetría — Backoffice de inventario HealthCore

## Alcance y fuente de verdad

Este catálogo instrumenta el flujo real implementado en `inventoryManager/` y `uis/backoffice/inventory/`.

Las métricas y entidades obligatorias proceden de `specs/inventory-manager/spec.md` y del comportamiento implementado:

- Entidades: `product`, `lot`, `movement`, `invoice`, `reconciliation`.
- Métricas: `stock`, `reorder_point`, productos bajo reorden y productos con existencia positiva.
- Umbral obligatorio: bajo reorden cuando `stock < reorder_point`; igualdad no genera alerta.
- Invariantes: stock derivado de movimientos, stock mayor o igual que cero, movimientos append-only y sin edición directa de existencia.
- El texto de briefing recibido anteriormente describe el gestor de incidencias y no define un catálogo de inventario. Por tanto, no se inventan métricas distintas; este plan usa las entidades y restricciones ya aprobadas en la especificación de inventario.

## Flujo completo mapeado

1. **Acceso al sistema** — el operador accede al backoffice de inventario.
2. **Carga del dashboard** — se consulta `/api/inventory`, se calculan existencia, umbral y conteos resumidos.
3. **Localización del artículo** — el operador busca o selecciona un producto y puede abrir edición, movimiento o historial.
4. **Inicio de entrada o salida** — el operador abre `Registrar movimiento` y selecciona producto y tipo.
5. **Selección de lote** — el sistema carga lotes existentes; en una entrada también puede usar un lote nuevo.
6. **Validación** — el frontend recoge cantidad y motivo; el backend valida producto, lote, cantidad, tipo y stock.
7. **Commit o rechazo** — el movimiento válido crea o reutiliza el lote y persiste un movimiento inmutable; el movimiento inválido no cambia stock, lotes ni movimientos.
8. **Recalculo** — la existencia se deriva sumando entradas y ajustes positivos y restando salidas, ajustes negativos y merma.
9. **Umbral** — si `stock < reorder_point`, se activa la alerta; si vuelve a igualar o superar el umbral, se limpia.
10. **Trazabilidad** — el operador puede revisar el historial de movimientos por producto.

Los flujos de recepción de factura y reconciliación mensual se representan como variantes del mismo ciclo: se reciben líneas y escaneos o se comparan conteos físicos con la existencia derivada, con rollback ante discrepancia o validación fallida.

## Eventos obligatorios

| `event_type` | Justificación requerida |
|---|---|
| `product_created` | Capturamos `product_created` porque necesitamos saber cuándo se registra un artículo válido con identificador único, unidad y punto de reorden, lo que nos permite tomar la decisión de auditar altas y verificar capacidad operativa. |
| `product_create_rejected` | Capturamos `product_create_rejected` porque necesitamos saber cuándo se rechaza un producto por datos duplicados o inválidos, lo que nos permite tomar la decisión de corregir validaciones o prevenir cargas incorrectas. |
| `product_updated` | Capturamos `product_updated` porque necesitamos saber cuándo cambia el catálogo o el punto de reorden sin sustituir movimientos, lo que nos permite tomar la decisión de auditar cambios operativos y revisar umbrales. |
| `direct_stock_modification_rejected` | Capturamos `direct_stock_modification_rejected` porque necesitamos saber si alguien intenta editar directamente `stock`, lo que nos permite tomar la decisión de mantener la invariante y reforzar controles de escritura. |
| `lot_created` | Capturamos `lot_created` porque necesitamos saber cuándo una entrada crea un lote nuevo, lo que nos permite tomar la decisión de mantener trazabilidad por lote y revisar fallos de recepción. |
| `movement_validation_failed` | Capturamos `movement_validation_failed` porque necesitamos saber cuándo falla una validación antes de persistir, lo que nos permite tomar la decisión de corregir formularios o detectar patrones de uso incorrecto. |
| `movement_registered` | Capturamos `movement_registered` porque necesitamos saber qué entrada, salida o ajuste se confirmó, lo que nos permite tomar la decisión de auditar operaciones y explicar cambios de stock. |
| `movement_rejected_negative_stock` | Capturamos `movement_rejected_negative_stock` porque necesitamos saber cuándo una operación dejaría stock negativo, lo que nos permite tomar la decisión de impedir operaciones inviables y ajustar disponibilidad física o capacitación. |
| `unknown_product_rejected` | Capturamos `unknown_product_rejected` porque necesitamos saber cuándo se referencia un producto inexistente, lo que nos permite tomar la decisión de impedir movimientos huérfanos y mejorar la selección de producto. |
| `foreign_or_missing_lot_rejected` | Capturamos `foreign_or_missing_lot_rejected` porque necesitamos saber cuándo un lote falta o pertenece a otro artículo, lo que nos permite tomar la decisión de impedir asignaciones incorrectas y mejorar selección de lote. |
| `movement_immutability_rejected` | Capturamos `movement_immutability_rejected` porque necesitamos saber cuándo se intenta modificar o eliminar un movimiento, lo que nos permite tomar la decisión de exigir correcciones compensatorias. |
| `stock_calculated` | Capturamos `stock_calculated` porque necesitamos saber la existencia derivada de todos los movimientos de un producto, lo que nos permite tomar la decisión de verificar cálculos y detectar divergencias. |
| `low_stock_threshold_activated` | Capturamos `low_stock_threshold_activated` porque necesitamos saber cuándo `stock < reorder_point`, lo que nos permite tomar la decisión de activar reposición o revisión urgente. |
| `low_stock_threshold_cleared` | Capturamos `low_stock_threshold_cleared` porque necesitamos saber cuándo la existencia vuelve al umbral o lo supera, lo que nos permite tomar la decisión de cerrar la alerta y confirmar reposición efectiva. |
| `invoice_receive_started` | Capturamos `invoice_receive_started` porque necesitamos saber cuándo empieza una recepción, lo que nos permite tomar la decisión de medir duración y abandono. |
| `invoice_receive_completed` | Capturamos `invoice_receive_completed` porque necesitamos saber cuándo las líneas coinciden con los escaneos y se generan entradas, lo que nos permite tomar la decisión de confirmar recepción y cerrar el flujo. |
| `invoice_receive_validation_failed` | Capturamos `invoice_receive_validation_failed` porque necesitamos saber cuándo no coinciden factura y escaneos, lo que nos permite tomar la decisión de impedir entradas parciales y revisar recepción. |
| `stock_reconciliation_started` | Capturamos `stock_reconciliation_started` porque necesitamos saber cuándo inicia un conteo físico, lo que nos permite tomar la decisión de medir cobertura y puntualidad. |
| `stock_reconciliation_completed` | Capturamos `stock_reconciliation_completed` porque necesitamos saber qué ajustes compensatorios genera el conteo, lo que nos permite tomar la decisión de auditar discrepancias y mantener el stock derivado. |

## Oportunidades adicionales propuestas

Estas son exploraciones propuestas por la aplicación, no requisitos mínimos derivados del briefing.

| `event_type` | Justificación requerida |
|---|---|
| `operator_session_started` | Capturamos `operator_session_started` porque necesitamos saber si los operadores completan el acceso y comienzan una sesión válida, lo que nos permite tomar la decisión de priorizar soporte y estabilidad de acceso. |
| `login_attempt_failed` | Capturamos `login_attempt_failed` porque necesitamos conocer la frecuencia y el tipo de fallos de credenciales, lo que nos permite tomar la decisión de ajustar soporte, recuperación de acceso y controles antifraude. |
| `session_expired` | Capturamos `session_expired` porque necesitamos saber cuándo una sesión se pierde durante una operación, lo que nos permite tomar la decisión de ajustar duración de sesión, renovación o retención de borrador. |
| `inventory_page_viewed` | Capturamos `inventory_page_viewed` porque necesitamos conocer quién visita el inventario y con qué frecuencia, lo que nos permite tomar la decisión de dimensionar el servicio y priorizar mejoras del flujo principal. |
| `inventory_page_load_completed` | Capturamos `inventory_page_load_completed` porque necesitamos medir el tiempo real de carga del dashboard, lo que nos permite tomar la decisión de optimizar consultas, caché y renderizado. |
| `inventory_api_request_completed` | Capturamos `inventory_api_request_completed` porque necesitamos medir latencia y códigos de resultado por endpoint, lo que nos permite tomar la decisión de fijar objetivos de rendimiento y resolver cuellos de botella. |
| `inventory_search_performed` | Capturamos `inventory_search_performed` porque necesitamos saber qué buscan los operadores y cuántos resultados obtienen, lo que nos permite tomar la decisión de mejorar búsqueda y descubrimiento de artículos. |
| `inventory_action_abandoned` | Capturamos `inventory_action_abandoned` porque necesitamos saber cuándo se cierra o abandona un formulario antes de completar una operación, lo que nos permite tomar la decisión de simplificar campos y reducir abandonos. |
| `frontend_error_uncaught` | Capturamos `frontend_error_uncaught` porque necesitamos saber qué errores no capturados afectan al backoffice, lo que nos permite tomar la decisión de corregir las rutas que bloquean operaciones reales. |
| `movement_history_viewed` | Capturamos `movement_history_viewed` porque necesitamos saber qué historial revisan los operadores y cuánto usan la auditoría, lo que nos permite tomar la decisión de mejorar los controles de trazabilidad y formación. |
| `navigation_section_changed` | Capturamos `navigation_section_changed` porque necesitamos saber qué secciones visitan los operadores y en qué orden, lo que nos permite tomar la decisión de priorizar integración y accesos frecuentes. |
| `navigation_flow_abandoned` | Capturamos `navigation_flow_abandoned` porque necesitamos saber qué navegación conduce a abandonar un flujo, lo que nos permite tomar la decisión de reducir pasos o conservar contexto al volver. |

## Puntos de instrumentación mínimos identificados

1. **Entrada al backoffice** — sesión iniciada y carga inicial de inventario.
2. **Carga y consulta** — tiempo de página, latencia de API y búsqueda.
3. **Edición de producto** — alta, actualización y rechazo de intento directo de modificar `stock`.
4. **Preparación de movimiento** — selección de producto/lote, entrada o salida iniciada.
5. **Validación fallida** — razón vacía, cantidad inválida, producto desconocido, lote faltante o lote ajeno.
6. **Intento de movimiento negativo** — rechazo previo a persistir si la operación dejaría stock negativo.
7. **Commit de movimiento** — creación de lote si corresponde y persistencia append-only.
8. **Recalculo de stock** — existencia derivada y aplicación de ajustes con signo.
9. **Activación de umbral** — transición estrictamente por debajo de `reorder_point`.
10. **Recepción/reconciliación** — recepción de factura o conteo físico completado o fallido.
11. **Abandono o revisión** — cierre de formulario, navegación fuera y consulta de historial.

## Identificadores permitidos

Usar únicamente identificadores operativos y opacos:

- `product_id`
- `lot_id`
- `movement_id`
- `invoice_id`
- `reconciliation_id`
- `operator_ref`
- `session_ref`
- `attempt_ref`

No emitir nombres de pacientes, fechas de nacimiento, números de historia clínica, identificadores nacionales, direcciones, contenido de notas clínicas ni datos sujetos a HIPAA/UK GDPR.

## Implementación actual

- **Obligatorio:** el catálogo no supone autenticación propia en la aplicación actual. Solo el inventario implementado puede emitir movimientos, recepciones, reconciliaciones y umbrales.
- **Oportunidad:** login, credenciales, expiración de sesión y actor autenticado requieren integración previa de autenticación. No deben registrarse hasta existir una identidad pseudonimizada y aprobada.
- **Frontend:** los errores no capturados y abandonos requieren instrumentación explícita en `app.js`.
- **Rendimiento:** carga y latencia requieren medidas de navegador y servidor sincronizadas mediante `session_ref` o `request_ref` no clínico.

## Web Vitals y autenticación

- `performance_web_vital_recorded` se captura una vez por métrica relevante con la ruta explícita `/inventory` o `/incidents` y se procesa en batch periódico junto con telemetría de navegación y carga.
- LCP, FCP y TTFB se obtienen con `PerformanceObserver` o Navigation Timing; CLS e INP se calculan durante la sesión y se registran al ocultar o cerrar la página.
- Los eventos de autenticación se centralizan en el hook de sesión del actor: `auth_session_started` al establecer identidad de backoffice, `auth_session_expired` al borrar sesión y `auth_login_attempt_failed` ante credenciales ausentes o fallos de red.
- `auth_login_attempt_failed` emitirá únicamente `attempt_id` y un `reason_code` estable (`invalid_credentials`, `session_expired` o `network_error`). Nunca emitirá email, contraseña, tokens ni valores ingresados.

## Reglas de calidad

- Todo evento debe contener `occurred_at` en UTC o una marca temporal equivalente del servidor.
- Los campos de contenido libre deben limitarse a razón operativa sin datos de paciente.
- Los intentos rechazados deben registrar el motivo estable y nunca contenido libre sensible.
- Los eventos obligatorios deben trazarse a un criterio EARS o invariante de `spec.md`.
- Las oportunidades solo se conservan si pueden vincularse con una hipótesis y una decisión concreta; todas las entradas de este catálogo cumplen esa regla.

## Procesamiento stream o batch por evento

La decisión siguiente se basa en la urgencia de cada decisión operativa. No se elige batch por simple preferencia técnica ni stream para datos que solo requieren análisis periódico.

| `event_type` | Procesamiento | Justificación operativa |
|---|---|---|
| `product_created` | Stream | Una alta válida puede necesitar disponibilidad inmediata del artículo para recepciones y movimientos. |
| `product_create_rejected` | Stream | Un patrón de productos duplicados o puntos de reorden inválidos debe corregirse antes de seguir cargando catálogo. |
| `product_updated` | Stream | Cambiar el punto de reorden puede activar o limpiar una alerta desde el mismo momento de guardado. |
| `direct_stock_edit_rejected` | Stream | Debe alertar pronto sobre intentos de vulnerar la invariante y posibles controles o errores de UI. |
| `lot_created` | Stream | La trazabilidad de una entrada depende de conocer el lote y su movimiento creados casi inmediatamente. |
| `movement_registered` | Stream | Auditoría y actualización operacional requieren conservar el movimiento confirmado sin demora. |
| `movement_validation_failed` | Stream | Una concentración de rechazos puede indicar capacitación insuficiente o formularios defectuosos que deben corregirse rápido. |
| `stock_negative_rejected` | Stream | La decisión no es histórica: detectar inmediatamente intentos de salida inviable protege el flujo y permite actuar. |
| `movement_immutability_rejected` | Stream | Un intento de modificar o borrar evidencia append-only debe revisarse rápidamente como posible fallo o abuso. |
| `stock_calculated` | Stream | Debe reflejar una recomputación inmediata después de cada movimiento para que el backoffice muestre stock actual. |
| `stock_threshold_triggered` | Stream | El producto puede quedar sin disponibilidad operativa; la reposición debe comenzar al detectar el cruce estrictamente por debajo del umbral. |
| `stock_threshold_cleared` | Stream | Permite cerrar una alerta activa tan pronto como una entrada o ajuste vuelve a colocar el stock en el umbral o por encima. |
| `inbound_invoice_receive_completed` | Stream | La recepción confirma entradas en el inventario y debe quedar visible para cerrar operativamente la orden de entrada. |
| `inbound_invoice_receive_failed` | Stream | Una recepción inválida debe impedir stock parcial y solicitar corrección antes de cerrar la entrada. |
| `reconciliation_started` | Batch o stream de inicio | El inicio se registra al comenzar el conteo; los detalles agregados se procesan al completar. |
| `reconciliation_completed` | Stream | Los ajustes y discrepancias mensuales afectan existencias de forma inmediata y deben auditarse tras el conteo. |
| `auth_session_started` | Stream | Permite detectar fallos de acceso y sesiones abiertas que impidan operar antes de iniciar un flujo. |
| `auth_login_attempt_failed` | Stream | Debe activar pronto alertas ante ráfagas de credenciales fallidas o un incidente de acceso. |
| `auth_session_expired` | Stream | Si una sesión expira durante una operación, conviene ofrecer renovación o explicar pérdida de contexto con baja demora. |
| `api_request_completed` | Stream con agregación corta | Las latencias críticas y errores 5xx deben detectarse rápido, mientras los percentiles se agregan en ventanas pequeñas. |
| `performance_page_load_recorded` | Batch | El desempeño general puede evaluarse por ventanas periódicas; no existe una decisión operativa inmediata por una sola carga. |
| `frontend_error_uncaught` | Stream | Un error no controlado puede bloquear registro de movimientos o cierres de formulario y requiere corrección pronta. |
| `navigation_section_changed` | Batch | Las rutas frecuentes y los patrones de navegación son análisis de uso, no decisiones en tiempo real. |
| `navigation_action_abandoned` | Batch con alertas de volumen | El abandono aislado no requiere intervención inmediata; una tasa agregada sí puede activar una revisión del flujo periódica o al superar un umbral diario. |

### Estrategia throttle/debounce

- **`stock_calculated`:** emitir una vez por movimiento confirmado o por recomputación de reconciliación. No emitir por cada fila intermedia del cálculo. Ventana máxima de 250 ms para coalescer varios ajustes consecutivos del mismo `product_id`.
- **`api_request_completed`:** agregar por `endpoint`, `method` y `status_code` en ventanas de 60 segundos. También conservar los 5xx individuales o latencias que superen el objetivo como eventos prioritarios.
- **`performance_page_load_recorded`:** debounce de 30 minutos o lote diario. Se descartan cargas repetidas sin cambio funcional del mismo `sessionId` si ocurren dentro de 60 segundos.
- **`frontend_error_uncaught`:** deduplicar por combinación `route + error_code + stack_hash` durante 5 minutos. Pasado ese período se vuelve a emitir para que la recurrencia siga visible.
- **`auth_login_attempt_failed`:** no debouncear cada intento legítimo individual; proteger con un lote de 60 segundos por `attempt_id` y alerta inmediata si se supera el umbral de intentos fallidos definido por el proveedor de autenticación.
- **`auth_session_expired`:** una vez por `session_id_ref`; no emitir de nuevo hasta una nueva sesión iniciada.
- **`stock_threshold_triggered` / `stock_threshold_cleared`:** no throttlear la transición individual. Emitir solo al cruzar el umbral: activar una vez al pasar de `stock >= reorder_point` a `stock < reorder_point`, y limpiar una vez al volver al umbral o superarlo.
- **`navigation_section_changed`:** debounce de 500 ms para navegación que ocurra varias veces por enlazado o redirección; posterior batch diario agregado por ruta.
- **`navigation_action_abandoned`:** debounce de 1 segundo por sesión y formulario. Registrar una sola salida por flujo abandonado, no una por cada tecla o evento de cierre.
- **`movement_registered` / `movement_validation_failed`:** nunca coalescer dos movimientos o rechazos distintos. Solo deduplicar por `eventId` o `requestId` ante reintentos de red.

## Riesgos y exclusiones

### Eventos considerados y descartados

| Evento descartado | Motivo |
|---|---|
| `inventory_search_performed` como evento obligatorio | Tiene valor exploratorio y puede inferirse parcialmente de navegación y resultados. Se excluye del diseño canónico para no duplicar costos hasta contar con autenticación y una necesidad confirmada de medir consultas. |
| Detección de intención de tecla por tecla | Alto volumen, bajo valor operativo y riesgo de capturar nombres o texto libre del operador. Se descarta. |
| Captura del contenido completo de formularios | Puede contener nombres, razones operativas sensibles o datos clínicos accidentales. Se descarta; solo se permiten códigos estables y IDs opacos. |
| Historial completo de búsquedas, incluyendo términos escritos | El contenido puede contener datos identificables y no existe una decisión que justifique almacenarlo. Se conserva solo longitud/resultado en el catálogo anterior, no en los esquemas canónicos. |
| Captura del payload HTTP completo | Tiene alto costo, baja higiene de privacidad y puede contener datos duplicados. Se excluyen cuerpos y query strings; solo se usan rutas estáticas y IDs permitidos. |
| Captura de nombres reales de proveedores o documentos | El briefing no requiere esa información para inventario y puede introducir datos contractuales o sensibles. Se excluye. |
| Grabación de session replay o reproducción de pantalla | Alto costo y riesgo de PHI/credenciales accidentales; no se considera aceptable sin revisión jurídica y técnica adicional. |
| Geolocalización y dirección IP granulares | No aportan una decisión aprobada para estas métricas y aumentan exposición de datos personales. Se excluyen o se mantienen como referencias agregadas únicamente. |
| Datos individuales de reclamos, historias clínicas o pacientes | Están fuera del alcance del inventario y prohibidos por la restricción de privacidad. Nunca se incluyen. |
| Métricas de productividad individual de operadores | No existe una decisión aprobada para evaluar personas; no se emitirá ranking individual ni puntuación de operador. |

### Datos que no se capturan

- Nombres, correos, contraseñas, tokens, cookies o cabeceras de autenticación completas.
- Nombres de pacientes, PHI, HIPAA/UK GDPR, MRN, DOB, SSN o cualquier número clínico.
- Motivos libres escritos por operadores salvo categorías sanitizadas mediante `reason_code`.
- Texto, notas o imágenes de facturas, proveedores, escaneos y documentos.
- Direcciones IP completas, ubicación precisa o huellas persistentes de navegador.
- Payload completo de requests/responses, URL con parámetros libres, stack traces crudos o contenido DOM.
- Historial clínico, datos de citas, datos de facturación de pacientes o identificadores nacionales.

### Riesgos operativos

- **Fuga accidental por propiedad nueva:** mitigación con `additionalProperties: false`, validación antes de emitir y revisión de cada cambio del allowlist.
- **Duplicados por reintento:** correlacionar con `requestId` y `eventId`; descartar duplicados durante el procesamiento.
- **Alta cardinalidad:** evitar nombres libres en propiedades, IDs desproporcionados o rutas dinámicas; usar plantillas de ruta y buckets controlados.
- **Pérdida de eventos:** preferir confirmación o cola persistente para movimientos y rechazos; el dashboard no debe considerarlos recuperados si no existe confirmación del productor.
- **Datos sensibles dentro de IDs:** el prefijo o formato de IDs no debe contener nombres, números clínicos o datos personales. Los IDs son opacos y pueden rotarse.
- **Desalineación de umbral:** emitir la transición solo después de recalcular stock; cualquier discrepancia entre backend y UI invalida la alerta y requiere reconciliación.
- **Costos de retención:** retener eventos operativos solo según el período aprobado; agregar métricas de navegación, rendimiento y autenticación y eliminar registros de detalle con menor valor.

## Verificación de completitud

- **Métricas obligatorias:** cubren artículo, lote, movimiento, stock derivado, punto de reorden, umbral bajo reorden, recepción de factura y reconciliación, con sus rechazos e invariantes principales.
- **Cobertura amplia:** además de negocio/inventario, incluye autenticación, latencia y carga, errores frontend y navegación.
- **Justificación:** cada evento canónico tiene descripción, hipótesis operativa en el catálogo anterior y una decisión o acción concreta; no hay eventos incluidos únicamente “por si acaso”.
- **Envelope consistente:** todos los eventos canónicos se emitirán dentro del mismo objeto con `eventId`, `timestamp`, `sessionId`, `userId`, `event_type`, `schemaVersion`, `requestId` y `properties`.
- **Allowlist:** cada evento canónico define claves permitidas y un JSON Schema con `additionalProperties: false`.
- **Consistencia:** `event-schemas.json` contiene el catálogo canónico y el envelope; `telemetry-plan.md` documenta flujo, procesamiento, throttling, riesgos y exclusiones.
- **Stream/batch:** el modo se decide por urgencia operativa: seguridad de stock, rechazo, umbral y recepción son stream; navegación y tendencias agregadas son batch.
- **Privacidad:** datos clínicos y personales están excluidos; los identificadores restantes son opacos y el contenido libre se reemplaza por códigos sanitizados.
- **Instrumentación ejecutable:** otro desarrollador puede mapear cada evento a un punto de backend/frontend, validar `properties` contra su JSON Schema y correlacionarlo mediante `requestId` y `sessionId`.
