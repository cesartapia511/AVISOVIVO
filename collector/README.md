# collector

Módulo responsable de la recolección y estructuración de comunicados oficiales de Tarija.

## Responsabilidad

- `sources.json`: catálogo de fuentes oficiales a monitorear.
- `firecrawl_engine.py`: extracción de contenido web con **Firecrawl**.
- `gemini_engine.py`: normalización y estructuración con **Gemini** hacia el contrato definido en `shared/models.py`.
