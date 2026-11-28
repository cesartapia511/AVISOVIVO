"""Pruebas locales del consumidor de Telegram sin conexión ni envíos reales."""

import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram_bot import bot
from telegram_bot.publisher import LOCAL, Preferences, publish

NOW = datetime(2026, 11, 28, 15, tzinfo=LOCAL)
SOURCE = "https://example.invalid/ficha"
MARKET = {"id": "fixture-market", "name": "Mercado de prueba", "category": "mercados",
          "weekly_hours": [{"days": None, "opens_at": "06:00", "closes_at": "19:00", "last_entry_at": None}],
          "source_url": SOURCE, "fetched_at": NOW.isoformat(), "review_status": "pending"}
EVENT = {"id": "fixture-event", "title": "Actividad de prueba", "category": "eventos",
         "event_type": "actividad_programada", "starts_at": "2026-11-29T08:00:00-04:00",
         "ends_at": "2026-11-29T12:00:00-04:00", "is_free": True,
         "source_url": SOURCE, "review_status": "pending"}


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.temp)
        self.prefs = Preferences(self.root / "private.sqlite3")
        self.addCleanup(self.prefs.close)
        self.save("horarios", [MARKET])
        self.save("avisos", [EVENT])
        self.save("metrics", {"sources": [{"status": "ok"}]})
        self.data = bot.Data(self.root)
        self.citizen = bot.Citizen(self.data, self.prefs, True)

    def save(self, name, value):
        (self.root / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")

    async def test_navigation_edits_the_message_and_links_original(self):
        update = SimpleNamespace(effective_chat=SimpleNamespace(id=123),
                                 effective_message=SimpleNamespace(reply_text=AsyncMock()),
                                 callback_query=SimpleNamespace(answer=AsyncMock(), edit_message_text=AsyncMock()))
        await self.citizen.start(update, None)
        args = update.effective_message.reply_text.await_args
        self.assertIn("AVISOVIVO", args.args[0])
        self.assertTrue(any(row[0].callback_data == "v:markets:0" for row in args.kwargs["reply_markup"].inline_keyboard))
        query = update.callback_query
        for action in ("v:markets:0", "d:markets:0:fixture-market", "v:markets:0", "menu"):
            query.data = action
            await self.citizen.select(update, None)
        detail = query.edit_message_text.await_args_list[1]
        self.assertIn("Días de atención sin confirmar", detail.args[0])
        self.assertIn("06:00–19:00", detail.args[0])
        self.assertIn("Pendiente de revisión", detail.args[0])
        self.assertEqual(detail.kwargs["reply_markup"].inline_keyboard[0][0].url, SOURCE)
        self.assertEqual(detail.kwargs["reply_markup"].inline_keyboard[1][0].callback_data, "v:markets:0")
        self.assertEqual(query.answer.await_count, 4)

    def test_category_empty_demo_and_expiration(self):
        _, markup = self.citizen.view("v:today:0", now=NOW)
        self.assertIn("Mañana", markup.inline_keyboard[0][0].text)
        self.assertIn(bot.MISSING, self.citizen.view("v:services:0", now=NOW)[0])
        self.assertIn(bot.MISSING, self.citizen.view("v:today:0", now=NOW + timedelta(days=3))[0])
        public = bot.Citizen(self.data, self.prefs, False)
        self.assertIn(bot.MISSING, public.view("v:markets:0", now=NOW)[0])

    def test_reloads_data_and_survives_bad_json(self):
        self.assertEqual(self.data.read()[1][0]["name"], MARKET["name"])
        self.save("horarios", [dict(MARKET, name="Ficha nueva")])
        self.assertEqual(self.data.read()[1][0]["name"], "Ficha nueva")
        (self.root / "horarios.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.data.read()[1][0]["name"], "Ficha nueva")
        self.assertIsNotNone(self.data.updated)

    async def test_catalog_navigation_and_accent_insensitive_search(self):
        route = {"id": "fixture-transport", "name": "San Andrés · Operador", "category": "transporte",
                 "catalog_url": SOURCE, "source_url": SOURCE, "review_status": "pending",
                 "departure_times": ["18:30"], "reference_price": "5 Bs.", "limitation": "Confirma cupos."}
        self.save("servicios", [route])
        _, hub = self.citizen.view("explore", now=NOW)
        self.assertEqual(hub.inline_keyboard[0][0].callback_data, "v:travel:0")
        _, listing = self.citizen.view("v:travel:0", now=NOW)
        text, detail = self.citizen.view(listing.inline_keyboard[0][0].callback_data, now=NOW)
        self.assertIn("Salidas publicadas: 18:30", text)
        self.assertIn("Tarifa referencial: 5 Bs.", text)
        self.assertIn("Confirma cupos.", text)
        self.assertNotIn("Abierto", text)
        self.assertEqual(detail.inline_keyboard[0][0].url, SOURCE)
        update = SimpleNamespace(effective_message=SimpleNamespace(reply_text=AsyncMock()))
        await self.citizen.search(update, SimpleNamespace(args=["andres"]))
        result = update.effective_message.reply_text.await_args
        self.assertEqual(result.kwargs["reply_markup"].inline_keyboard[0][0].text, route["name"])
        self.assertIn(bot.MISSING, bot.Citizen(self.data, self.prefs, False).view("v:travel:0", now=NOW)[0])

    async def test_preferences_persist_and_stop_cancels_all(self):
        self.assertEqual(self.prefs.enabled(123), set())
        query = SimpleNamespace(data="t:mobility", answer=AsyncMock(), edit_message_text=AsyncMock())
        update = SimpleNamespace(effective_chat=SimpleNamespace(id=123), callback_query=query,
                                 effective_message=SimpleNamespace(reply_text=AsyncMock()))
        await self.citizen.select(update, None)
        second_connection = Preferences(self.root / "private.sqlite3")
        self.addCleanup(second_connection.close)
        self.assertEqual(second_connection.enabled(123), {"mobility"})
        await self.citizen.stop(update, None)
        self.assertEqual(second_connection.enabled(123), set())

    async def test_publisher_filters_and_claims_once_across_topics(self):
        self.prefs.toggle(123, "activities")
        self.prefs.toggle(123, "important")
        self.prefs.toggle(456, "services")
        sender = SimpleNamespace(send_message=AsyncMock())
        started = NOW - timedelta(minutes=20)
        eligible = dict(EVENT, city="Tarija", notification_eligible=True, review_status="approved",
                        verification_status="official", priority="high", published_at=NOW.isoformat())
        cases = [
            eligible, dict(eligible, id="pending", review_status="pending"),
            dict(eligible, id="unverified", verification_status="reported"),
            dict(eligible, id="old", published_at=(started - timedelta(minutes=1)).isoformat()),
            dict(eligible, id="wrong-city", city="Sucre"), dict(eligible, id="expired", temporal_status="expired"),
            dict(eligible, id="no-opt-in", notification_eligible=False),
        ]
        self.assertEqual(await publish(sender, self.prefs, cases, NOW, started), 1)
        self.assertEqual(await publish(sender, self.prefs, cases, NOW, started), 0)
        self.assertEqual(sender.send_message.await_args.args[0], 123)
        self.assertEqual(sender.send_message.await_count, 1)

    async def test_identity_and_webhook_block_without_mutation(self):
        fake = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(username="AvisoVivobot")),
                               get_webhook_info=AsyncMock(return_value=SimpleNamespace(url="")),
                               delete_webhook=AsyncMock())
        await bot.identity_check(fake)
        fake.get_webhook_info.return_value.url = "https://example.invalid/webhook"
        with self.assertRaises(bot.StartupBlocked):
            await bot.identity_check(fake)
        fake.delete_webhook.assert_not_called()
        fake.get_me.return_value.username = "otro_bot"
        with self.assertRaises(bot.StartupBlocked):
            await bot.identity_check(fake)

    def test_split_schedule_uses_local_time(self):
        windows = [{"days": [6], "opens_at": "08:00", "closes_at": "12:00"},
                   {"days": [6], "opens_at": "16:00", "closes_at": "19:00"}]
        self.assertEqual(bot.schedule_status(windows, NOW), "Cerrado según horario publicado.")
        self.assertEqual(bot.schedule_status(windows, NOW.replace(hour=17)), "Abierto según horario publicado.")
