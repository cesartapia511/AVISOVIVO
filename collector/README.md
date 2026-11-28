# collector — AvisoVivo Tarija

Módulo recolector de comunicados oficiales y avisos ciudadanos accionables de Tarija (Firecrawl + Gemini `gemini-3.5-flash-lite` + SQLite + Contrato Backend V1).

## Contrato Backend V1 definitivo (19 campos)

`output/avisos.json` exporta un arreglo JSON UTF-8 validado con `collector.adapter.AvisoV1` (`extra="allow"` para aceptar campos adicionales del backend) en zona horaria `America/La_Paz` e ISO 8601:

`id`, `title`, `summary`, `category`, `city`, `location`, `published_at`, `fetched_at`, `starts_at`, `ends_at`, `source_name`, `source_url`, `source_type`, `verification_status`, `review_status`, `temporal_status`, `priority`, `action`, `processing_method`.

Reglas aplicadas:
- `source_type`: `"official"` o `"news"` (`"citizen"` soportado por esquema).
- `verification_status`: `"official"` para fuentes oficiales, `"reported"` para fuentes periodísticas.
- `review_status`: siempre `"pending"` para nuevos avisos (fuente oficial no implica aprobación administrativa).
- `temporal_status`: `"upcoming" | "active" | "expired" | "unknown" | "cancelled"`. Nunca se clasifica como `"active"` solo por fecha de publicación reciente; si falta fecha confirmada del evento, se marca `"unknown"`.
- `processing_method`: `"gemini_api"` únicamente cuando fue procesado realmente por Gemini (`"local_snapshot"` en `--demo`).
- Fechas aceptan ISO 8601 completo, `YYYY-MM-DD` o `null`, sin inventar horarios.

## Nota de entorno en Antigravity IDE

Para eliminar avisos falsos de resolución de importaciones en el editor:
1. Abrir directamente `C:\HACKATON\AVISOVIVO` como carpeta de trabajo (en lugar de `C:\HACKATON`).
2. Seleccionar el intérprete `C:\HACKATON\AVISOVIVO\.venv\Scripts\python.exe`.

## Configuración del Backend Central (pendiente de confirmación)

Variables previstas (sin modificar `.env` ni `.env.example`):
- `AVISOVIVO_BACKEND_URL`
- `AVISOVIVO_BACKEND_API_KEY`
- `AVISOVIVO_BACKEND_AUTH_METHOD` (`bearer`, `x-api-key` o `none`)
- `AVISOVIVO_BACKEND_ALLOWED_HOSTS`

## Comandos finales de ejecución (desde `C:\HACKATON\AVISOVIVO`)

```powershell
# 1. Suite completa de pruebas locales (0 créditos API)
.\.venv\Scripts\python.exe -m collector.run_audit_tests

# 2. Modo demostración offline (0 créditos API -> output/demo_avisos.json y output/demo_comunicados.json)
.\.venv\Scripts\python.exe -m collector.collector --demo

# 3. Regeneración local de salidas y migración de outbox sin consumir APIs
.\.venv\Scripts\python.exe -m collector.collector --regenerate-local

# 4. Recolección manual acotada sobre fuentes activas
.\.venv\Scripts\python.exe -m collector.collector --max-firecrawl-calls 6 --max-gemini-calls 3

# 5. Recolección + envío explícito al backend (solo tras confirmar URL y autenticación)
.\.venv\Scripts\python.exe -m collector.collector --sync-backend

# 6. Automatización periódica opcional (mínimo 15 min, nunca automática)
.\.venv\Scripts\python.exe -m collector.scheduler --interval-minutes 60 --max-cycles 1
```
## Scraper de valor ciudadano (OpenAI)

Desde la raíz del repositorio, con Python 3.13:

```powershell
python -m collector.scraper --limit 5
python -m unittest discover -s tests -p 'test_scraper.py'
```

El módulo usa la biblioteca estándar. Lee las fuentes de `collector/scraper_sources.json` y usa `OPENAI_API_KEY` de `.env` o del entorno. El modelo es `gpt-4.1-mini`. En modo respaldo genera avisos del calendario municipal y conserva las noticias en cola.

Entrega `output/avisos.json` (arreglo UTF-8 de avisos) y `output/metrics.json`. Los avisos conservan URL original, fechas ISO 8601 en hora de Bolivia, ID para deduplicación y `review_status: "pending"`. Los campos adicionales de utilidad y audiencia son opcionales. Hay un [ejemplo sintético](../shared/example_scraper_alerts.json) para probar el consumo del arreglo sin realizar llamadas.

Telegram recibe el arreglo por archivo y conserva `id` y el estado de revisión. El cliente HTTP admite avisos `AvisoV1` en `/api/avisos/import`. Las pruebas pueden inyectar un transporte simulado. Para un envío real faltan confirmar despliegue, host autorizado y autenticación.

### Lectura desde Telegram

Arranca el scraper desde la raíz y lee `output/avisos.json` y `output/horarios.json` como arreglos JSON independientes en UTF-8. Por ejemplo, desde un módulo en `telegram_bot/`:

```python
import json
from pathlib import Path

output = Path(__file__).resolve().parents[1] / "output"
avisos = json.loads((output / "avisos.json").read_text(encoding="utf-8"))
horarios = json.loads((output / "horarios.json").read_text(encoding="utf-8"))
```

Conserva `id`, `source_url` y `review_status`. Los registros salen como `pending`. Los avisos municipales pueden incluir `event_type` (`actividad_programada`, `cambio_extraordinario` o `cancelacion`). Usa `starts_at` para agrupar hoy, mañana y los siguientes siete días en hora de Bolivia. Una cancelación sin inicio válido se muestra aparte.

El [ejemplo sintético de horarios](../shared/example_scraper_schedules.json) enumera el contrato completo. `weekly_hours` es un arreglo de tramos: `days` usa ISO 1–7 (lunes a domingo) o `null` si la fuente no publica días. Cada tramo trae `opens_at`, `closes_at` y `last_entry_at` en `HH:MM` o `null` cuando falta la última entrada. `status_by_schedule` es `open_by_schedule`, `closed_by_schedule` o `insufficient_information`. `status_as_of`, `next_open_at` y `next_close_at` son instantes ISO 8601 en `America/La_Paz` (los próximos pueden ser `null`). Presenta el estado como estimación basada en el horario publicado y verifica feriados, cambios y reservas con el enlace oficial. Para refrescar el estado, vuelve a ejecutar el scraper.

### Catálogo ciudadano

`output/servicios.json` es un arreglo UTF-8 que complementa avisos y horarios. Cada ficha conserva `id`, `name`, `category`, `city`, `source_name`, `source_url`, `catalog_url`, `fetched_at`, `published_at` (puede ser `null`), `review_status`, `processing_method`, `data_status`, `action` y `limitation`.

- `transporte` añade `destination`, `operator`, `departure_times` (lista HH:MM o `null`), `reference_price`, `contact` y `location`. Son salidas y tarifas publicadas de referencia.
- `servicios_sociales` añade `audience`, `services`, `location`, `hours_published`, `requirements`, `is_free`, `contact` y, cuando está disponible, `access_modes`. La ficha no confirma elegibilidad.
- `recreacion` añade `location`, `hours_published`, `admission_published`, `reservation_required`, `requirements` e `is_free`. Son condiciones publicadas, sin inferir apertura actual.

El catálogo se genera una vez para todos los usuarios con el comando habitual del scraper. Una fuente que falla conserva sus fichas anteriores con la fecha original de consulta. Todos los registros quedan en `pending`.

## Salida compartida del recolector oficial

Cada ejecución exporta `output/comunicados.json` con:

- `metadata`: fecha/hora (`America/La_Paz`), modo, conteos por vigencia, duplicados omitidos y consumo de Firecrawl/Gemini.
- `alertas_nuevas`: lista de objetos compatibles con `shared.models.Comunicado` listos para `design` y `telegram_bot` (siempre vacía en `--historical-test`).
- `comunicados`: todos los comunicados validados con `shared.models.Comunicado` en la corrida.
- `registros_detallados`: cada comunicado acompañado de `vigencia`, `es_nueva_alerta`, `es_nuevo_en_sqlite`, `evidencia_textual` y `source_id`.
