# shared

Módulo compartido de integración para **AVISOVIVO**.

## Responsabilidad

- Definir el contrato común de datos en `models.py` (`Comunicado` / `Notice`).
- Proveer `example_notice.json` como fixture de prueba para que `design` y `telegram_bot` trabajen en paralelo sin depender del recolector en vivo.
- Coordinar junto a `main.py` la integración entre todos los módulos.
