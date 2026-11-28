# AVISOVIVO

Motor colaborativo para recolectar, estructurar, diseñar y publicar comunicados oficiales de Tarija.

## Estructura del proyecto y responsabilidades

| Módulo / Archivo | Responsabilidad |
| --- | --- |
| `collector/` | Recolector oficial Firecrawl/Gemini, scraper ciudadano y cliente HTTP opcional. |
| `design/` | Punto de partida para el diseño de imágenes con Pillow. |
| `telegram_bot/` | Consulta ciudadana y preferencias de notificación en Telegram. |
| `shared/` y `main.py` | Contratos y ejemplos. El orquestador principal está pendiente. |
| `assets/` | Recursos estáticos compartidos (fuentes, logotipos, íconos). |
| `tests/` | Pruebas unitarias y de integración. |
| `output/` | Salidas locales generadas (ignorado por Git). |

## Configuración rápida

Para reproducir el MVP de valor ciudadano con Python 3.13, usa un checkout propio:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install python-telegram-bot==22.8 tzdata==2026.6
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m collector.scraper --limit 5
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_*.py'
```

El scraper genera `output/avisos.json`, `output/horarios.json`, `output/servicios.json` y `output/metrics.json`. La extracción estructurada funciona sin credenciales. Configura `OPENAI_API_KEY` y `OPENAI_MODEL=gpt-4.1-mini` en el `.env` privado si quieres interpretar noticias mediante OpenAI.

Telegram lee esos JSON directamente. Usa `AVISOVIVO_DATA_DIR` para indicar un directorio distinto de `output/`. En un entorno sin polling previo, con un token autorizado y `AVISOVIVO_BOT_USERNAME` ajustado a su bot, se ejecuta con `.\.venv\Scripts\python.exe -m telegram_bot.bot`. La revisión editorial queda visible y el envío automático parte desactivado. Consulta la [guía de Telegram](telegram_bot/README.md) y el [contrato del catálogo](collector/README.md#catálogo-ciudadano).

## Arquitectura y límites del release

El flujo reproducible es **fuentes → scraper → JSON locales → Telegram**. Los horarios y servicios son fichas publicadas, con tarifas referenciales, disponibilidad sin confirmar y registros pendientes de revisión. Los JSON de producción, el `.env` y las preferencias privadas están excluidos de Git.

Para el recolector oficial Firecrawl/Gemini, instala sus dependencias con el bloque siguiente y consulta [su guía](collector/README.md). Ejecuta un solo productor por carpeta de salida para evitar que los recolectores sobrescriban `avisos.json`. Este repositorio contiene un cliente de backend y un módulo de diseño, sin servidor HTTP ni aplicación web ejecutables. Usa los comandos por módulo.

## Configuración completa del recolector oficial

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
Copy-Item .env.example .env
```

Completa tus variables locales en `.env` (archivo excluido de Git).

## Flujo de trabajo en equipo

- Todo el equipo trabaja sobre `main` (sin crear ramas nuevas salvo acuerdo previo).
- Cada integrante trabaja únicamente dentro de su módulo asignado para evitar conflictos.
- Cualquier cambio al contrato de datos debe coordinarse en `shared/models.py`.
