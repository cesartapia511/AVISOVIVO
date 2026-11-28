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
