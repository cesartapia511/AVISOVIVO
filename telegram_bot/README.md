# telegram_bot

Interfaz ciudadana para [@Aviso_Vivobot](https://t.me/Aviso_Vivobot). Desde la raíz, con la dependencia de Telegram de `requirements.txt` disponible:

```powershell
python -m telegram_bot.bot
python -m unittest discover -s tests -p 'test_telegram_bot.py'
```

### Datos y demostración

`AVISOVIVO_DATA_DIR` apunta al directorio con `avisos.json`, `horarios.json` y `metrics.json`. Por defecto usa `output/` en el repositorio. Los archivos provienen del [PR del scraper](https://github.com/cesartapia511/AVISOVIVO/pull/1). Se leen en UTF-8 al navegar, sin reiniciar el bot. Si una lectura falla durante el proceso, se mantiene el último contenido válido. El menú indica la última adquisición exitosa cuando las métricas la confirman. El bot no ejecuta el scraper periódicamente.

`TELEGRAM_BOT_TOKEN` se toma del entorno o de `.env.local` / `.env`, excluidos de Git. Al iniciar, el bot verifica la identidad y evita el polling si detecta un webhook activo. `AVISOVIVO_DEMO=1` (por defecto) permite mostrar registros pendientes con una etiqueta visible. `AVISOVIVO_DEMO=0` muestra solo registros aprobados. El estado de apertura se calcula con el horario publicado en hora de Bolivia y no confirma la apertura efectiva.

La identidad esperada se configura con `AVISOVIVO_BOT_USERNAME=Aviso_Vivobot`. El comando `/help` muestra el atajo al menú y los comandos de avisos, mercados, turismo y suscripciones.

El botón **Explorar Tarija** abre transporte, ayudas, recreación y oportunidades. Usa `output/servicios.json` como catálogo opcional en el mismo directorio. `/buscar` filtra localmente por nombre o destino. Las fichas de transporte distinguen salidas de horarios de atención, etiquetan tarifas referenciales y conservan el enlace original.

### Notificaciones

Cada chat privado elige temas en **Mis notificaciones** y puede desactivarlos todos con `/stop`. Las preferencias y la deduplicación se guardan localmente en `output/telegram_preferences.sqlite3`. El envío automático requiere `AVISOVIVO_SEND_NOTICES=1`. Solo considera avisos aprobados, habilitados explícitamente para notificación, con fuente verificada, publicados después del arranque, vigentes y de Tarija. Cada aviso tiene como máximo un intento por chat. Los registros de demostración nunca se envían.
