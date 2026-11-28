"""Comprobaciones del scraper sin red ni credenciales."""

import io
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from collector import scraper
from collector.scraper_services import catalog
from collector.scraper_schedules import directory, parse_windows, temporal_schedule


class ScraperTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-11-28T13:00:00-04:00")
        self.sample = scraper.load(scraper.ROOT / "shared" / "example_scraper_alerts.json", None)

    def test_array_contract(self):
        self.assertIsInstance(self.sample, list)
        expected = {
            "id", "title", "summary", "category", "city", "source_name", "source_url",
            "source_type", "verification_status", "review_status", "temporal_status", "priority", "action",
        }
        for alert in self.sample:
            self.assertTrue(all(isinstance(alert[field], str) and alert[field] for field in expected))
            for key in ("published_at", "fetched_at", "starts_at", "ends_at", "location"):
                self.assertTrue(alert[key] is None or isinstance(alert[key], str))
            self.assertEqual(alert["review_status"], "pending")
            self.assertEqual(alert["verification_status"], "reported")
            self.assertIn(alert["category"], scraper.CATEGORIES)
            self.assertTrue(0 <= alert["utility_score"] <= 100)
            for key in ("published_at", "fetched_at", "starts_at", "ends_at"):
                self.assertTrue(alert[key] is None or scraper.local_date(alert[key]))
            scraper.canonical(alert["source_url"])

    def test_duplicates_and_validity(self):
        self.assertEqual(scraper.canonical("https://example.invalid/evento/?utm_source=rss#intro"),
                         scraper.canonical("https://example.invalid/evento"))
        one = dict(self.sample[0], starts_at="2026-11-29", ends_at="2026-11-29")
        duplicate = dict(one, id="duplicado", source_url="https://example.invalid/otro")
        self.assertEqual(len(scraper.deduplicate_alerts([one, duplicate])), 1)
        self.assertEqual(scraper.temporal(one["starts_at"], one["ends_at"], self.now), "upcoming")
        after = datetime.fromisoformat("2026-12-01T08:00:00-04:00")
        self.assertEqual(scraper.temporal(one["starts_at"], one["ends_at"], after), "expired")
        self.assertEqual(scraper.temporal(None, None, after), "unknown")

    def test_preserves_output_when_source_fails(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            scraper.write(root / "output" / "avisos.json", self.sample)
            sample_hours = scraper.load(scraper.ROOT / "shared" / "example_scraper_schedules.json", [])
            scraper.write(root / "output" / "horarios.json", sample_hours)
            services = [{"id": "sample-catalog", "name": "Ficha de prueba", "category": "recreacion",
                         "catalog_url": "https://example.invalid/directorio"}]
            scraper.write(root / "output" / "servicios.json", services)
            scraper.write(root / "collector" / "scraper_sources.json", [
                {"url": "https://example.invalid/feed", "format": "rss"},
            ])
            with patch.object(scraper, "ROOT", root), patch.dict(scraper.os.environ, {"OPENAI_API_KEY": ""}), \
                 patch.object(scraper, "download", side_effect=URLError("fallo simulado")), patch("builtins.print"):
                scraper.run(5, None)
            output = scraper.load(root / "output" / "avisos.json", None)
            self.assertEqual(output, self.sample)
            retained = scraper.load(root / "output" / "horarios.json", None)
            self.assertEqual(retained[0]["weekly_hours"], sample_hours[0]["weekly_hours"])
            self.assertEqual(retained[0]["fetched_at"], sample_hours[0]["fetched_at"])
            self.assertEqual(scraper.load(root / "output" / "servicios.json", []), services)
            metrics = scraper.load(root / "output" / "metrics.json", {})
            self.assertEqual(metrics["sources"][0]["status"], "error")

    def test_regular_hours_from_directory(self):
        card = (
            '<article><h2 class="entry-title"><a href="/museo/">Museo de prueba</a></h2>'
            '<p>Dirección Calle de ejemplo Teléfono 000 Entrada Reserva 24 HRS. antes Menores: 3 Bs.</p>'
            '<p>Horarios Lunes a viernes: 8:30 a 12:30, última entrada 12:00 y 15:00 – 18:00 '
            'Sábados y domingos: 09:00 a 12:00</p></article>'
        )
        source = {"name": "Fuente de prueba", "url": "https://example.invalid/directorio", "format": "museums"}
        row, = directory(card, source, self.now)
        self.assertEqual(row["source_url"], "https://example.invalid/museo/")
        self.assertEqual(row["location"], "Calle de ejemplo")
        self.assertTrue(row["reservation_required"])
        self.assertFalse(row["is_free"])
        self.assertEqual(row["weekly_hours"][0]["last_entry_at"], "12:00")
        self.assertEqual(row["weekly_hours"][2]["days"], [6, 7])
        self.assertEqual(row["review_status"], "pending")
        self.assertEqual(row.keys(), scraper.load(scraper.ROOT / "shared" / "example_scraper_schedules.json", [])[0].keys())

    def test_temporal_schedule_split_and_unknown_days(self):
        windows = parse_windows("Lunes a viernes: 08:00–12:00 y 14:00–18:00")
        lunch = datetime.fromisoformat("2026-11-27T13:00:00-04:00")
        self.assertEqual(temporal_schedule(windows, lunch),
                         ("closed_by_schedule", "2026-11-27T14:00:00-04:00", "2026-11-27T18:00:00-04:00"))
        self.assertEqual(temporal_schedule(windows, lunch.replace(hour=15))[0], "open_by_schedule")
        unknown = parse_windows("06:00–19:00")
        self.assertEqual(temporal_schedule(unknown, self.now), ("insufficient_information", None, None))

    def test_transport_uses_departure_column_and_preserves_rowspan(self):
        source = {"name": "Directorio", "url": "https://example.invalid/viajes", "format": "transport"}
        html = """<table><tr><th>LUGAR</th><th>EMPRESA</th><th>TELÉFONO</th><th>HORARIO</th>
        <th>PRECIO REFERENCIAL</th><th>HORARIO/ATENCIÓN</th></tr>
        <tr><td rowspan="2">DE TARIJA A SUCRE</td><td>Empresa A</td><td>1234567</td>
        <td>18:00/21:00</td><td>100 Bs.</td><td>08:00/20:00</td></tr>
        <tr><td>Empresa B</td><td></td><td>19:30</td><td></td><td>06:00/18:00</td></tr></table>"""
        first, second = catalog(html, source, self.now)
        self.assertTrue(all(row["destination"] == "SUCRE" for row in (first, second)))
        self.assertEqual(first["departure_times"], ["18:00", "21:00"])
        self.assertEqual(second["departure_times"], ["19:30"])
        self.assertEqual(first["reference_price"], "100 Bs.")
        self.assertIsNone(second["reference_price"])
        self.assertNotEqual(first["id"], second["id"])

    def test_social_and_recreation_do_not_invent_hours(self):
        source = {"name": "Municipio", "url": "https://example.invalid/programa", "format": "older_people"}
        html = """<header>Abierto de 08:00 a 19:00</header><h2>Club Terapéutico del Adulto Mayor</h2>
        <p>Servicios gratuitos:</p><ul><li>Orientación</li></ul>"""
        social, = catalog(html, source, self.now)
        self.assertIsNone(social["hours_published"])
        self.assertIsNone(social["published_at"])
        self.assertTrue(social["is_free"])
        self.assertEqual(social["services"], ["Orientación"])
        card = """<article><h2 class="entry-title"><a href="/plaza/">Plaza A</a></h2>
        <p>Dirección Calle A</p><p>Reseña Texto fuera del catálogo.</p></article>"""
        place, = catalog(card, dict(source, format="attractions"), self.now)
        self.assertEqual(place["location"], "Calle A")
        self.assertIsNone(place["hours_published"])
        self.assertEqual(place["source_url"], "https://example.invalid/plaza/")

    def test_keeps_queue_and_does_not_repeat_unauthorized(self):
        self._verify_cached_result(unauthorized=True)

    def test_does_not_reprocess_an_unchanged_rejected_article(self):
        self._verify_cached_result(unauthorized=False)

    def _verify_cached_result(self, unauthorized):
        source = {"name": "Fuente sintética", "url": "https://example.invalid/feed", "format": "rss",
                  "source_type": "news", "local": True, "api_input": True}
        feed = ("<rss><channel><item><title>Nota de prueba</title>"
                "<link>https://example.invalid/nota</link></item></channel></rss>")
        reply = {"output": [{"content": [{"type": "output_text", "text": '{"actionable":false}'}]}],
                 "usage": {"total_tokens": 0}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            scraper.write(root / "collector" / "scraper_sources.json", [source])
            with patch.object(scraper, "ROOT", root), patch.dict(scraper.os.environ, {"OPENAI_API_KEY": "fixture"}), \
                 patch.object(scraper, "download", return_value=feed), patch.object(scraper, "api", return_value=reply) as api, \
                 patch("builtins.print"):
                if unauthorized:
                    api.side_effect = HTTPError(source["url"], 401, "Unauthorized", {}, io.BytesIO(b"{}"))
                scraper.run(5, None)
                scraper.run(5, None)
                self.assertEqual(api.call_count, 1 if unauthorized else 2)
            pending = scraper.load(root / "output" / "pending.json", [])
            self.assertEqual(len(pending), 1 if unauthorized else 0)
