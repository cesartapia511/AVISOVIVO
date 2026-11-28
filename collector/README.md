# collector

Módulo responsable de la recolección, validación y deduplicación de comunicados oficiales de Tarija.

## Archivos del módulo

- `sources.json`: catálogo de fuentes oficiales (`SETAR`, `SETAR histórico`, `UAJMS`, `COSAALT`).
- `firecrawl_engine.py`: extracción en Markdown con **Firecrawl** (sin reintentos excesivos).
- `gemini_engine.py`: estructuración controlada con **Gemini** (`gemini-3.5-flash-lite`) usando salida JSON estructurada.
- `storage.py`: persistencia local en SQLite (`output/collector_state.db`) para control de cambios por hash y deduplicación de avisos.
- `collector.py`: orquestador principal que expone `collect_notices()` y ejecución manual por CLI.
- `check_engines.py`: verificación independiente de conexión a Firecrawl y Gemini.

## Cómo consumir `collect_notices()` desde otros módulos

La función pública devuelve una lista de instancias validadas de `shared.models.Comunicado`:

```python
from collector import collect_notices

# Modo normal (producción): devuelve solo alertas nuevas no históricas ni duplicadas
nuevas_alertas = collect_notices()

for aviso in nuevas_alertas:
    print(aviso.id, aviso.institucion, aviso.titulo, aviso.zonas_afectadas)
```

Si un módulo necesita también metadatos de vigencia (`vigente`, `historico`, `desconocida`), evidencia textual y métricas de consumo:

```python
from collector import collect_notices_detailed

resultado = collect_notices_detailed(mode="live")
alertas = resultado["alerts"]              # list[Comunicado] elegibles para publicar
todos = resultado["notices"]               # list[Comunicado] validados en la corrida
detalles = resultado["payload"]["registros_detallados"]
```

## Ejecución manual (CLI)

Usando el entorno virtual del repositorio:

```powershell
# Prueba limitada con el histórico oficial de SETAR (no entrega avisos antiguos como alertas nuevas)
.\.venv\Scripts\python.exe -m collector.collector --historical-test

# Ejecución en modo vigente sobre todas las fuentes activas
.\.venv\Scripts\python.exe -m collector.collector

# Ejecución selectiva sobre una fuente específica
.\.venv\Scripts\python.exe -m collector.collector --sources cosaalt_comunicados
```

## Scraper de valor ciudadano (OpenAI)

Desde la raíz del repositorio, con Python 3.13:

```powershell
python -m collector.scraper --limit 5
python -m unittest discover -s tests -p 'test_scraper.py'
```

El módulo usa la biblioteca estándar. Lee las fuentes de `collector/scraper_sources.json` y usa `OPENAI_API_KEY` de `.env` o del entorno. El modelo es `gpt-4.1-mini`. En modo respaldo genera avisos del calendario municipal y conserva las noticias en cola.

Entrega `output/avisos.json` (arreglo UTF-8 de avisos) y `output/metrics.json`. Los avisos conservan URL original, fechas ISO 8601 en hora de Bolivia, ID para deduplicación y `review_status: "pending"`. Los campos adicionales de utilidad y audiencia son opcionales. Hay un [ejemplo sintético](../shared/example_scraper_alerts.json) para probar el consumo del arreglo sin realizar llamadas.

La integración disponible es por archivo. El cliente debe conservar `id` al volver a importar y mantener el estado de revisión. El modelo `shared.models.Comunicado` sigue siendo el contrato del otro recolector, con campos y supuestos distintos. Para habilitar el envío faltan una URL autorizada, el método de autenticación y la confirmación de qué contrato acepta el backend. `BACKEND_IMPORT_URL` y `BACKEND_API_TOKEN` quedan reservadas para esa conexión.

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
