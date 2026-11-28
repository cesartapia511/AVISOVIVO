# AVISOVIVO

Motor colaborativo para recolectar, estructurar, diseñar y publicar comunicados oficiales de Tarija.

## Estructura del proyecto y responsabilidades

| Módulo / Archivo | Responsabilidad |
| --- | --- |
| `collector/` | Recolección y estructuración de comunicados oficiales usando **Firecrawl** y **Gemini**. |
| `design/` | Generación de imágenes informativas a partir del contrato común usando **Pillow** y plantillas en `design/templates/`. |
| `telegram_bot/` | Flujo de revisión, aprobación y publicación en canales de **Telegram**. |
| `shared/` y `main.py` | Contrato común de datos (`shared/models.py`), datos de ejemplo (`shared/example_notice.json`) e integración del pipeline principal (`main.py`). |
| `assets/` | Recursos estáticos compartidos (fuentes, logotipos, íconos). |
| `tests/` | Pruebas unitarias y de integración. |
| `output/` | Salidas locales generadas (ignorado por Git). |

## Configuración rápida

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
