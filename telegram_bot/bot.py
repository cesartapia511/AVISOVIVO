"""Interfaz ciudadana de Telegram para los JSON de AvisoVivo."""

import asyncio
import json
import logging
import os
import sys
import unicodedata
from datetime import datetime, time, timedelta
from pathlib import Path

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Conflict, InvalidToken, NetworkError, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler

from telegram_bot.publisher import (
    ACTIVITIES, LOCAL, SPORTS, TOPICS, Preferences, active_notice, date_of, publish, source_url,
)

ROOT = Path(__file__).resolve().parents[1]
SIZE = 5
MISSING = "No tenemos información actualizada de esta categoría en nuestras fuentes."
MENU = "🔔 AVISOVIVO | TARIJA\n\nTu ciudad, sin sorpresas.\nEntérate antes, actúa a tiempo.\n\n¿Qué necesitas saber hoy?"
SECTIONS = {
    "today": "📅 Qué hacer hoy", "markets": "🛒 Mercados y horarios", "culture": "🏛 Museos y turismo",
    "free": "🎉 Actividades gratuitas", "sports": "⚽ Próximos partidos", "services": "⚡ Agua y electricidad",
    "mobility": "🚧 Movilidad y restricciones", "seismic": "🌎 Sismos registrados",
}
MORE = {
    "travel": "🚌 Transporte y viajes", "support": "🤝 Ayudas y servicios",
    "recreation": "🌳 Turismo y recreación", "opportunities": "📆 Actividades y oportunidades",
}
TYPES = {"actividad_programada": "Actividad programada", "cambio_extraordinario": "Cambio extraordinario",
         "cancelacion": "Cancelación"}
COMMANDS = {
    "start": "Abrir el menú principal",
    "help": "Ver las opciones disponibles",
    "avisos": "Consultar los avisos actuales",
    "mercados": "Consultar mercados y horarios",
    "turismo": "Consultar museos y turismo",
    "buscar": "Buscar un lugar o destino",
    "stop": "Desactivar las notificaciones",
}
COMMAND_VIEWS = {"avisos": "v:notices:0", "mercados": "v:markets:0", "turismo": "v:culture:0"}


class Data:
    def __init__(self, directory):
        self.directory = directory
        self.cache = {}
        self.updated = None

    def read(self):
        for name, kind in (("avisos", list), ("horarios", list), ("servicios", list), ("metrics", dict)):
            path = self.directory / (name + ".json")
            try:
                stamp = path.stat()
                signature = (stamp.st_size, stamp.st_mtime_ns)
                if name in self.cache and self.cache[name][0] == signature:
                    continue
                value = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(value, kind):
                    continue
                if kind is list and not all(isinstance(row, dict) and isinstance(row.get("id"), str)
                                            for row in value):
                    continue
                self.cache[name] = signature, value
                if name == "metrics" and any(isinstance(row, dict) and row.get("status") in {"ok", "ok_empty"}
                                             for row in value.get("sources") or []):
                    self.updated = datetime.fromtimestamp(stamp.st_mtime, LOCAL)
            except (OSError, ValueError, TypeError):
                continue
        return self.cache.get("avisos", (None, []))[1], self.cache.get("horarios", (None, []))[1]

    @property
    def catalog(self):
        return self.cache.get("servicios", (None, []))[1]


def shown(value):
    instant = date_of(value)
    return instant.strftime("%d/%m/%Y" if len(value) == 10 else "%d/%m/%Y %H:%M") if instant else None


def cancellation(row):
    title = str(row.get("title", "")).casefold()
    return row.get("event_type") == "cancelacion" or any(word in title for word in ("suspens", "suspend", "cancel"))


def upcoming(row, now):
    start = date_of(row.get("starts_at"))
    return bool(start and now.date() <= start.date() <= now.date() + timedelta(days=7) and not cancellation(row))


def categories(alerts, hours, now, demo, services=()):
    visible = {"approved", "pending"} if demo else {"approved"}
    alerts = [row for row in alerts if row.get("review_status") in visible and active_notice(row, now)]
    hours = [row for row in hours if row.get("review_status") in visible]
    services = [row for row in services if row.get("review_status") in visible]
    events = sorted((row for row in alerts if upcoming(row, now) and
                     (row.get("category") == "eventos" or row.get("event_type") in ACTIVITIES)),
                    key=lambda row: date_of(row["starts_at"]))
    return {
        "today": events,
        "notices": alerts,
        "markets": [row for row in hours if row.get("category") == "mercados"],
        "culture": [row for row in hours if row.get("category") == "turismo"],
        "free": [row for row in (*events, *hours) if row.get("is_free") is True],
        "sports": [row for row in alerts if upcoming(row, now)
                   and (row.get("category") in SPORTS or row.get("event_type") in SPORTS)],
        "services": [row for row in alerts if row.get("category") == "servicios_basicos"],
        "mobility": [row for row in alerts if row.get("category") == "movilidad" or cancellation(row)
                     or row.get("event_type") == "cambio_extraordinario"],
        "seismic": [row for row in alerts if row.get("event_type") in {"sismo", "sismo_registrado"}],
        "travel": [row for row in services if row.get("category") == "transporte"],
        "support": [row for row in services if row.get("category") == "servicios_sociales"],
        "recreation": [row for row in services if row.get("category") == "recreacion"],
        "opportunities": [*events, *(row for row in alerts if row.get("category") == "oportunidades"
                                     and row not in events)],
    }


def schedule_status(windows, now):
    if not windows:
        return "Información insuficiente para estimar la apertura."
    if any(not window.get("days") for window in windows):
        return "Horario publicado. Días de atención sin confirmar."
    try:
        clock, weekday = now.time(), now.isoweekday()
        for window in windows:
            start, end = (time.fromisoformat(window[key]) for key in ("opens_at", "closes_at"))
            days = window["days"]
            if start < end and weekday in days and start <= clock < end:
                return "Abierto según horario publicado."
            if start > end and ((weekday in days and clock >= start) or ((weekday - 2) % 7 + 1 in days and clock < end)):
                return "Abierto según horario publicado."
    except (KeyError, ValueError, TypeError):
        return "Información insuficiente para estimar la apertura."
    return "Cerrado según horario publicado."


def details(row, now):
    pending = "\n⚠ Pendiente de revisión · demostración" if row.get("review_status") == "pending" else ""
    if "catalog_url" in row:
        lines = [str(row.get("name") or "Ficha") + pending]
        if row.get("category") == "transporte":
            times = row.get("departure_times")
            lines.append("Salidas publicadas: " + ", ".join(times) if times else "Horarios de salida sin publicación.")
            if row.get("reference_price"):
                lines.append(f"Tarifa referencial: {row['reference_price']}")
        else:
            if row.get("hours_published"):
                lines.append(f"Horario publicado: {row['hours_published']}")
            else:
                lines.append("Horario sin confirmar.")
            if row.get("admission_published"):
                lines.append(f"Entrada publicada: {row['admission_published']}")
            if row.get("reservation_required") is True:
                lines.append("La ficha menciona reserva para algunas visitas.")
            lines.extend(str(value) for field in ("services", "requirements", "access_modes")
                         for value in (row.get(field) or [])[:6])
        for label, field in (("Contacto publicado", "contact"), (None, "action"), (None, "limitation")):
            if value := row.get(field):
                lines.append(f"{label}: {value}" if label else str(value))
    elif "weekly_hours" in row:
        windows = row.get("weekly_hours") or []
        lines = [str(row.get("name") or "Horario") + pending, schedule_status(windows, now)]
        days = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
        for window in windows[:8]:
            weekdays = ", ".join(days[day - 1] for day in window.get("days") or [] if type(day) is int and 1 <= day <= 7)
            entry = f" · última entrada {window['last_entry_at']}" if window.get("last_entry_at") else ""
            lines.append(f"{weekdays + ' · ' if weekdays else ''}{window.get('opens_at') or '?'}–{window.get('closes_at') or '?'}{entry}")
        if row.get("reservation_required") is True:
            lines.append("Requiere reserva o coordinación previa.")
        lines.extend(str(value) for value in (row.get("requirements") or [])[:4])
        lines.append("Confirma feriados y cambios con la fuente antes de salir.")
    else:
        kind = "Cancelación" if cancellation(row) else TYPES.get(row.get("event_type"))
        lines = [str(row.get("title") or "Aviso") + pending]
        if kind:
            lines.append(kind)
        if row.get("summary"):
            lines.append(str(row["summary"]))
        for label, field in (("Inicio", "starts_at"), ("Hasta", "ends_at")):
            if stamp := shown(row.get(field)):
                lines.append(f"{label}: {stamp}")
        if row.get("action"):
            lines.append(str(row["action"]))
    lines.append(f"Lugar: {row['location']}" if row.get("location") else "Ubicación sin confirmar.")
    if row.get("is_free") is True:
        lines.append("Gratuito.")
    elif row.get("cost"):
        lines.append(f"Precio: {row['cost']}")
    if row.get("source_name"):
        lines.append(f"Fuente: {row['source_name']}")
    if stamp := shown(row.get("fetched_at")):
        lines.append(f"Última consulta: {stamp} (Bolivia)")
    return "\n".join(lines)[:2800]


def button(label, action):
    return InlineKeyboardButton(label, callback_data=action)


class Citizen:
    def __init__(self, data, preferences, demo):
        self.data, self.preferences, self.demo = data, preferences, demo

    def view(self, action="menu", chat_id=None, now=None):
        now = now or datetime.now(LOCAL)
        available = categories(*self.data.read(), now, self.demo, self.data.catalog)
        home = button("🏠 Menú principal", "menu")
        if action == "menu":
            order = sorted(SECTIONS, key=lambda key: not available[key])
            buttons = [[button(SECTIONS[key], "v:" + key + ":0")] for key in order]
            buttons.insert(sum(bool(available[key]) for key in order), [button("🧭 Explorar Tarija", "explore")])
            buttons.append([button("🔔 Mis notificaciones", "prefs")])
            update = self.data.updated
            stamp = "\n\nÚltima actualización: " + update.strftime("%d/%m/%Y %H:%M") + " (Bolivia)" if update else ""
            return MENU + stamp, InlineKeyboardMarkup(buttons)
        if action == "explore":
            options = [[button(label, f"v:{key}:0")] for key, label in MORE.items()]
            return ("🧭 Explorar Tarija\nTambién puedes escribir /buscar seguido de un nombre o destino.",
                    InlineKeyboardMarkup([*options, [home]]))
        if action == "prefs":
            if chat_id is None or chat_id <= 0:
                return "Abre el bot en un chat privado para gestionar tus notificaciones.", InlineKeyboardMarkup([[home]])
            enabled = self.preferences.enabled(chat_id)
            options = [[button(("✅ " if key in enabled else "⬜ ") + label, "t:" + key)]
                       for key, label in TOPICS.items()]
            return ("Elige los temas que quieres recibir. Solo se envían avisos elegibles y aprobados.",
                    InlineKeyboardMarkup([*options, [home]]))
        parts = action.split(":")
        if len(parts) not in {3, 4} or parts[1] not in available or not parts[2].isascii() or not parts[2].isdigit():
            return "Opción no disponible.", InlineKeyboardMarkup([[home]])
        mode, key, page_text, *wanted = parts
        data = available[key]
        page = min(int(page_text), max(0, (len(data) - 1) // SIZE))
        if mode == "d" and wanted:
            row = next((item for item in data if item["id"] == wanted[0]), None)
            buttons = [[button("⬅ Volver", f"v:{key}:{page}"), home]]
            if row and (url := source_url(row)):
                buttons.insert(0, [InlineKeyboardButton("Consultar fuente original", url=url)])
            return (details(row, now) if row else "El registro ya no está disponible.", InlineKeyboardMarkup(buttons))
        if mode != "v":
            return "Opción no disponible.", InlineKeyboardMarkup([[home]])
        header = "🔔 Avisos actuales" if key == "notices" else (SECTIONS.get(key) or MORE[key])
        if key == "today":
            header += " y próximos días"
        back = [button("⬅ Explorar Tarija", "explore"), home] if key in MORE else [home]
        if not data:
            alternatives = {
                "services": [InlineKeyboardButton("Consultar cortes de SETAR",
                                                 url="https://www.setar.com.bo/comunicacion/cortes-programados/")],
                "sports": [button("Ver actividades próximas", "v:today:0")],
                "seismic": [button("Ver avisos actuales", "v:notices:0")],
            }.get(key)
            return f"{header}\n\n{MISSING}", InlineKeyboardMarkup([alternatives, back] if alternatives else [back])
        buttons = []
        for row in data[page * SIZE:(page + 1) * SIZE]:
            label = row.get("name") or row.get("title") or "Ver ficha"
            if key == "today":
                day = date_of(row["starts_at"]).date()
                prefix = ("Hoy" if day == now.date() else "Mañana" if day == now.date() + timedelta(days=1)
                          else day.strftime("%d/%m"))
                label = f"{prefix} · {label}"
            detail = f"d:{key}:{page}:{row['id']}"
            if len(detail.encode()) <= 64:
                buttons.append([button(str(label)[:66], detail)])
        paging = []
        if page:
            paging.append(button("‹ Anterior", f"v:{key}:{page - 1}"))
        if (page + 1) * SIZE < len(data):
            paging.append(button("Siguiente ›", f"v:{key}:{page + 1}"))
        if paging:
            buttons.append(paging)
        note = "\n⚠ Demostración · incluye registros pendientes de revisión." if self.demo and any(
            row.get("review_status") == "pending" for row in data) else ""
        return f"{header} · {len(data)}{note}", InlineKeyboardMarkup([*buttons, back])

    async def search(self, update, context):
        def normalized(value):
            return "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                           if not unicodedata.combining(c))

        terms = normalized(" ".join(context.args or [])[:80]).split()
        available = categories(*self.data.read(), datetime.now(LOCAL), self.demo, self.data.catalog)
        matches = []
        for key in ("travel", "support", "recreation", "markets", "culture"):
            for row in available[key]:
                label = str(row.get("name") or row.get("title") or "")
                action = f"d:{key}:0:{row['id']}"
                if terms and label and all(term in normalized(label) for term in terms) and len(action.encode()) <= 64:
                    matches.append([button(label[:66], action)])
        text = "Resultados del catálogo."
        if not matches:
            text = "Sin coincidencias en el catálogo." if terms else "Escribe /buscar seguido de un nombre o destino."
        elif len(matches) > 8:
            text += " Se muestran hasta ocho. Acota la búsqueda para encontrar una ficha concreta."
        await update.effective_message.reply_text(
            text, reply_markup=InlineKeyboardMarkup([*matches[:8], [button("🧭 Explorar Tarija", "explore")]])
        )

    async def start(self, update, _context):
        message, markup = self.view()
        await update.effective_message.reply_text(message, reply_markup=markup)

    async def help(self, update, _context):
        lines = [f"/{name} — {description}" for name, description in COMMANDS.items()]
        await update.effective_message.reply_text(
            "🔔 Ayuda de AvisoVivo\n\n" + "\n".join(lines),
            reply_markup=InlineKeyboardMarkup([[button("🏠 Menú principal", "menu")]]),
        )

    async def shortcut(self, update, _context):
        incoming = update.effective_message.text.split(maxsplit=1)[0]
        name = incoming.removeprefix("/").partition("@")[0].casefold()
        message, markup = self.view(COMMAND_VIEWS.get(name, "menu"))
        await update.effective_message.reply_text(message, reply_markup=markup)

    async def stop(self, update, _context):
        chat_id = update.effective_chat.id
        if chat_id > 0:
            self.preferences.stop(chat_id)
        await update.effective_message.reply_text("Notificaciones desactivadas.", reply_markup=InlineKeyboardMarkup(
            [[button("🏠 Menú principal", "menu")]]))

    async def select(self, update, _context):
        query = update.callback_query
        await query.answer()
        action = query.data if isinstance(query.data, str) else "menu"
        chat_id = update.effective_chat.id if update.effective_chat else None
        if action.startswith("t:"):
            if chat_id is not None and chat_id > 0:
                self.preferences.toggle(chat_id, action[2:])
            action = "prefs"
        text, markup = self.view(action, chat_id)
        try:
            await query.edit_message_text(text, reply_markup=markup)
        except BadRequest as exc:
            if "message is not modified" not in str(exc).casefold():
                raise


class StartupBlocked(RuntimeError):
    pass


def settings():
    keys = {"TELEGRAM_BOT_TOKEN", "AVISOVIVO_BOT_USERNAME", "AVISOVIVO_DATA_DIR",
            "AVISOVIVO_DEMO", "AVISOVIVO_SEND_NOTICES"}
    for name in (".env.local", ".env"):
        path = ROOT / name
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                key, sep, value = line.strip().removeprefix("export ").partition("=")
                if sep and key.strip() in keys:
                    os.environ.setdefault(key.strip(), value.strip().strip("'\""))


async def identity_check(bot):
    identity = await bot.get_me()
    names = [identity.username or ""]
    names.extend((getattr(identity, "api_kwargs", {}) or {}).get("active_usernames") or [])
    expected = os.getenv("AVISOVIVO_BOT_USERNAME", "AvisoVivobot").strip().removeprefix("@")
    actual = next((name for name in names if name and name.casefold() == expected.casefold()), None)
    if not actual:
        raise StartupBlocked("El token no corresponde al usuario de Telegram configurado.")
    if (await bot.get_webhook_info()).url:
        raise StartupBlocked("El bot tiene un webhook activo. No se inició el polling.")
    return actual


async def run(token, directory, demo, notifications):
    app = Application.builder().token(token).updater(None).build()
    async with app:
        username = await identity_check(app.bot)
        prefs = Preferences(ROOT / "output" / "telegram_preferences.sqlite3")
        data = Data(directory)
        citizen = Citizen(data, prefs, demo)
        app.add_handler(CommandHandler(["start", "menu"], citizen.start))
        app.add_handler(CommandHandler("help", citizen.help))
        app.add_handler(CommandHandler(list(COMMAND_VIEWS), citizen.shortcut))
        app.add_handler(CommandHandler("buscar", citizen.search))
        app.add_handler(CommandHandler("stop", citizen.stop))
        app.add_handler(CallbackQueryHandler(citizen.select))

        async def on_error(_update, context):
            logging.getLogger(__name__).warning("Error de interacción: %s", type(context.error).__name__)

        app.add_error_handler(on_error)
        await app.start()
        offset = None
        polling_started = False
        registration_attempts = 0
        started = datetime.now(LOCAL)
        print(f"Identidad de @{username} verificada. Sin webhook activo. PID={os.getpid()}.", flush=True)
        try:
            while True:
                try:
                    updates = await app.bot.get_updates(offset=offset, timeout=15, read_timeout=10,
                                                        allowed_updates=["message", "callback_query"])
                except NetworkError:
                    await asyncio.sleep(3)
                    continue
                if not polling_started:
                    polling_started = True
                    print(f"Polling activo en @{username}.", flush=True)
                if registration_attempts < 2:
                    registration_attempts += 1
                    try:
                        registered = await app.bot.set_my_commands(
                            [BotCommand(name, text) for name, text in COMMANDS.items()]
                        )
                    except TelegramError as error:
                        logging.getLogger(__name__).warning("setMyCommands falló: %s", type(error).__name__)
                    else:
                        if registered:
                            registration_attempts = 2
                            print("Comandos registrados en Telegram.", flush=True)
                        else:
                            logging.getLogger(__name__).warning("Telegram no confirmó setMyCommands.")
                for update in updates:
                    await app.process_update(update)
                    offset = update.update_id + 1
                if notifications:
                    await publish(app.bot, prefs, data.read()[0], datetime.now(LOCAL), started)
        finally:
            await app.stop()
            prefs.close()


def main():
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    settings()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("Bot sin iniciar: falta TELEGRAM_BOT_TOKEN autorizado.", file=sys.stderr)
        return 2
    directory = Path(os.getenv("AVISOVIVO_DATA_DIR") or ROOT / "output")
    if not directory.is_absolute():
        directory = ROOT / directory
    try:
        asyncio.run(run(token, directory, os.getenv("AVISOVIVO_DEMO", "1") == "1",
                        os.getenv("AVISOVIVO_SEND_NOTICES", "0") == "1"))
    except KeyboardInterrupt:
        return 0
    except StartupBlocked as error:
        print(str(error), file=sys.stderr)
        return 2
    except TelegramError as error:
        message = {
            InvalidToken: "Token de Telegram inválido.",
            Conflict: "Conflicto de Telegram: webhook u otro proceso de polling.",
        }.get(type(error), f"Telegram no disponible: {type(error).__name__}.")
        print(message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
