from datetime import datetime, timezone
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from djua_sms_gateway.config import HttpConfig
from djua_sms_gateway.services.http_outbox_worker import HttpOutboxWorker
from djua_sms_gateway.storage import Database, SmsRepository
from tests.unit.http.fakes import FakeHttpClient
from tests.unit.mqtt.fakes import seed_outbox


COMPONENTS_TOPIC = "djua/test/DJUA-KIN-000007/components/events"


class HttpOutboxWorkerD2CTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.repository = SmsRepository(
            Database(Path(self.tempdir.name) / "gateway.db"),
            backend_transport="http",
        )
        self.now = datetime(2026, 12, 9, tzinfo=timezone.utc)

    def tearDown(self):
        self.tempdir.cleanup()

    def send(self, row_topic, payload, **config):
        seed_outbox(self.repository, key="7", topic=row_topic, payload=payload)
        client = FakeHttpClient()
        values = {"backend_url": "https://backend.invalid/telemetry-route"}
        values.update(config)
        HttpOutboxWorker(
            self.repository,
            client,
            HttpConfig(**values),
            clock=lambda: self.now,
        ).run_once()
        return client.calls[0]

    def test_components_url_is_used_for_d2c(self):
        url, _, headers = self.send(
            COMPONENTS_TOPIC,
            json.dumps({"kit_id": "DJUA-KIN-000007"}),
            events_url="https://backend.invalid/alerts",
            components_url="https://backend.invalid/components",
        )
        self.assertEqual(url, "https://backend.invalid/components")
        self.assertEqual(headers["X-DJUA-Topic"], COMPONENTS_TOPIC)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertIn("Idempotency-Key", headers)

    def test_empty_components_url_falls_back_to_backend_url_not_events_url(self):
        url, _, _ = self.send(
            COMPONENTS_TOPIC,
            json.dumps({"kit_id": "DJUA-KIN-000007"}),
            events_url="https://backend.invalid/alerts",
        )
        self.assertEqual(url, "https://backend.invalid/telemetry-route")

    def test_device_id_comes_from_kit_id_not_from_topic(self):
        # Le repli par topic donnerait "components" : kit_id doit primer.
        url, _, _ = self.send(
            COMPONENTS_TOPIC,
            json.dumps({"kit_id": "DJUA-KIN-000099"}),
            components_url="https://backend.invalid/api/iot/{device_id}/components",
        )
        self.assertEqual(url, "https://backend.invalid/api/iot/DJUA-KIN-000099/components")

    def test_fallback_backend_url_applies_same_device_substitution(self):
        url, _, _ = self.send(
            COMPONENTS_TOPIC,
            json.dumps({"kit_id": "DJUA-KIN-000007"}),
            backend_url="https://backend.invalid/api/iot/telemetry",
        )
        self.assertEqual(url, "https://backend.invalid/api/iot/DJUA-KIN-000007/telemetry")

    def test_geofence_and_telemetry_ignore_components_url(self):
        url, _, _ = self.send(
            "djua/test/DJUA-KIN-000007/geofence/events",
            '{"x":1}',
            events_url="https://backend.invalid/alerts",
            components_url="https://backend.invalid/components",
        )
        self.assertEqual(url, "https://backend.invalid/alerts")

    def test_telemetry_ignores_components_url(self):
        url, _, _ = self.send(
            "djua/test/DJUA-KIN-000007/telemetry",
            '{"x":1}',
            components_url="https://backend.invalid/components",
        )
        self.assertEqual(url, "https://backend.invalid/telemetry-route")


class HttpConfigComponentsUrlTests(unittest.TestCase):
    def test_invalid_components_url_is_rejected_like_events_url(self):
        for bad in ("ftp://backend.invalid/x", "https://user:pw@backend.invalid/x", "backend"):
            with self.subTest(bad):
                with self.assertRaises(ValueError) as raised:
                    HttpConfig("https://backend.invalid/t", components_url=bad).validate()
                self.assertIn("HTTP_COMPONENTS_URL", str(raised.exception))

    def test_from_env_reads_optional_components_url(self):
        base = {"HTTP_BACKEND_URL": "https://backend.invalid/t"}
        with mock.patch.dict(os.environ, base, clear=True):
            self.assertIsNone(HttpConfig.from_env().components_url)
        with mock.patch.dict(os.environ, {**base, "HTTP_COMPONENTS_URL": " https://backend.invalid/c "}, clear=True):
            self.assertEqual(HttpConfig.from_env().components_url, "https://backend.invalid/c")

    def test_positional_construction_is_unchanged(self):
        config = HttpConfig("https://backend.invalid/full/route")
        self.assertEqual(config.backend_url, "https://backend.invalid/full/route")
        self.assertIsNone(config.events_url)
        self.assertIsNone(config.components_url)


if __name__ == "__main__":
    unittest.main()
