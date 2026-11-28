# design

Módulo responsable de la generación de imágenes a partir de los comunicados estructurados.

## Responsabilidad

- `generator.py`: renderizar piezas gráficas con **Pillow** consumiendo el contrato `shared/models.py` (puede probarse con `shared/example_notice.json`).
- `templates/`: plantillas base por categoría o institución.
