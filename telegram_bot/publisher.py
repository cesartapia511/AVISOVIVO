"""Preferencias privadas y entrega de avisos elegibles."""

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telegram.error import TelegramError

try:
    LOCAL = ZoneInfo("America/La_Paz")
except ZoneInfoNotFoundError:
    LOCAL = timezone(timedelta(hours=-4), "America/La_Paz")

TOPICS = {
    "important": "Avisos importantes", "services": "Agua y electricidad", "mobility": "Movilidad",
    "activities": "Actividades", "sports": "Deportes",
}
SPORTS = {"partido", "partido_futbol", "futbol", "deportes"}
ACTIVITIES = {"actividad_programada", "cambio_extraordinario"}


def date_of(value, *, end=False):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return None
    instant = instant.replace(tzinfo=LOCAL) if instant.tzinfo is None else instant.astimezone(LOCAL)
    return instant + timedelta(days=1) if end and len(value) == 10 else instant


def active_notice(row, now):
    ends = date_of(row.get("ends_at"), end=True)
    return row.get("temporal_status") != "expired" and (ends is None or ends > now)


def source_url(row):
    value = row.get("source_url")
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        pass
    return None


class Preferences:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                chat_id INTEGER NOT NULL, topic TEXT NOT NULL, PRIMARY KEY(chat_id, topic)
            );
            CREATE TABLE IF NOT EXISTS attempted (
                chat_id INTEGER NOT NULL, notice_id TEXT NOT NULL, PRIMARY KEY(chat_id, notice_id)
            );
        """)

    def enabled(self, chat_id):
        return {r[0] for r in self.db.execute("SELECT topic FROM subscriptions WHERE chat_id=?", (chat_id,))}

    def toggle(self, chat_id, topic):
        if topic not in TOPICS:
            return
        with self.db:
            deleted = self.db.execute("DELETE FROM subscriptions WHERE chat_id=? AND topic=?", (chat_id, topic))
            if not deleted.rowcount:
                self.db.execute("INSERT INTO subscriptions VALUES (?, ?)", (chat_id, topic))

    def stop(self, chat_id):
        with self.db:
            self.db.execute("DELETE FROM subscriptions WHERE chat_id=?", (chat_id,))

    def recipients(self, topics):
        return {chat for chat, topic in self.db.execute("SELECT chat_id, topic FROM subscriptions")
                if topic in topics}

    def claim(self, chat_id, notice_id):
        # Persistir antes del envío evita duplicados incluso si se pierde la respuesta de Telegram.
        with self.db:
            return bool(self.db.execute("INSERT OR IGNORE INTO attempted VALUES (?, ?)", (chat_id, notice_id)).rowcount)

    def close(self):
        self.db.close()


def topics_for(row):
    category = row.get("category")
    kind = row.get("event_type")
    topics = set()
    if category == "servicios_basicos":
        topics.add("services")
    if category == "movilidad":
        topics.add("mobility")
    if category == "eventos" or kind in ACTIVITIES:
        topics.add("activities")
    if category in SPORTS or kind in SPORTS:
        topics.add("sports")
    if row.get("priority") == "high":
        topics.add("important")
    return topics


async def publish(bot, preferences, rows, now, started):
    sent = 0
    for row in rows:
        published = date_of(row.get("published_at"))
        url = source_url(row)
        if not (row.get("review_status") == "approved" and row.get("notification_eligible") is True
                and str(row.get("city", "")).casefold() == "tarija" and row.get("id") and row.get("title")
                and row.get("verification_status") in {"official", "verified"} and url
                and published and max(started, now - timedelta(hours=24)) <= published <= now
                and active_notice(row, now)):
            continue
        for chat_id in preferences.recipients(topics_for(row)):
            if not preferences.claim(chat_id, row["id"]):
                continue
            try:
                await bot.send_message(chat_id, f"🔔 {row['title']}\n{str(row.get('action') or '')[:350]}\n{url}",
                                       disable_web_page_preview=True)
            except TelegramError as exc:
                logging.getLogger(__name__).warning("Envío sin confirmación: %s", type(exc).__name__)
            else:
                sent += 1
    return sent
