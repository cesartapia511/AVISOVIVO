"""Comprobaciones del scraper sin red ni credenciales."""

import io
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from collector import scraper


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
            scraper.write(root / "collector" / "scraper_sources.json", [
                {"url": "https://example.invalid/feed", "format": "rss"},
            ])
            with patch.object(scraper, "ROOT", root), patch.dict(scraper.os.environ, {"OPENAI_API_KEY": ""}), \
                 patch.object(scraper, "download", side_effect=URLError("fallo simulado")), patch("builtins.print"):
                scraper.run(5, None)
            output = scraper.load(root / "output" / "avisos.json", None)
            self.assertEqual(output, self.sample)
            metrics = scraper.load(root / "output" / "metrics.json", {})
            self.assertEqual(metrics["sources"][0]["status"], "error")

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
