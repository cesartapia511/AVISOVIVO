# telegram_bot

Módulo responsable del flujo de aprobación y publicación en Telegram.

## Responsabilidad

- `bot.py`: recibir comunicados pendientes, solicitar aprobación y actualizar su `estado`.
- `publisher.py`: publicar el comunicado y la imagen generada en los canales configurados.
- Puede probarse en paralelo utilizando `shared/example_notice.json`.
