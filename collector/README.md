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

## Salida compartida

Cada ejecución exporta `output/comunicados.json` con:

- `metadata`: fecha/hora (`America/La_Paz`), modo, conteos por vigencia, duplicados omitidos y consumo de Firecrawl/Gemini.
- `alertas_nuevas`: lista de objetos compatibles con `shared.models.Comunicado` listos para `design` y `telegram_bot` (siempre vacía en `--historical-test`).
- `comunicados`: todos los comunicados validados con `shared.models.Comunicado` en la corrida.
- `registros_detallados`: cada comunicado acompañado de `vigencia`, `es_nueva_alerta`, `es_nuevo_en_sqlite`, `evidencia_textual` y `source_id`.
