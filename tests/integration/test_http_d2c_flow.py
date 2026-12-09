import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from djua_sms_gateway.config import D2SecurityConfig, HttpConfig
from djua_sms_gateway.http.client import HttpResult
from djua_sms_gateway.mqtt.publisher import MqttPublisher
from djua_sms_gateway.services.http_outbox_worker import HttpOutboxWorker
from djua_sms_gateway.services.ingestion import SmsIngestionService
from djua_sms_gateway.services.outbox_worker import MqttOutboxWorker
from djua_sms_gateway.storage import Database, SmsRepository
from djua_sms_gateway.storage.models import InboundStatus, OutboxStatus, RawSmsInput
from tests.fixtures.d1_messages import D1_VALID_ALL, replace_field
from tests.unit.http.fakes import FakeHttpClient
from tests.unit.mqtt.fakes import FakeTransport


KEY = bytes(range(32))
D2C = "D2C,DJUA-KIN-000001,9IX,T70400,255S0,05,3E,8,I,01,cm7X9uxsaME"


class HttpD2CFlowTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "gateway.db"
        self.now = datetime(2026, 12, 9, tzinfo=timezone.utc)

    def tearDown(self):
        self.tempdir.cleanup()

    def repository(self, mode):
        return SmsRepository(Database(self.path), backend_transport=mode)

    def service(self, repository):
        return SmsIngestionService(
            repository,
            d2_security=D2SecurityConfig(
                mode="production",
                hmac_keys={"DJUA-KIN-000001": KEY},
                sender_bindings={"DJUA-KIN-000001": ("+243810000001",)},
            ),
        )

    def ingest_telemetry(self, repository, index):
        body = replace_field(D1_VALID_ALL, 1, f"DJUA-KIN-{index:06d}")
        return self.service(repository).ingest(RawSmsInput(
            sender=f"+243810000{index:03d}",
            modem_timestamp=f"t{index}",
            raw_body=body,
        ))

    def ingest_d2c(self, repository):
        return self.service(repository).ingest(RawSmsInput(
            sender="+243810000001",
            modem_timestamp="d2c",
            raw_body=D2C,
        ))

    def worker(self, repository, client, **config):
        values = {
            "backend_url": "https://backend.invalid/api/iot/telemetry",
            "events_url": "https://backend.invalid/api/iot/alerts",
            "batch_limit": 10,
            "retry_base_seconds": 2,
            "retry_max_seconds": 30,
        }
        values.update(config)
        return HttpOutboxWorker(repository, client, HttpConfig(**values), clock=lambda: self.now)

    def test_d2c_precedes_telemetry_and_uses_components_url(self):
        repository = self.repository("http")
        for index in range(2, 22):
            self.ingest_telemetry(repository, index)
        d2c = self.ingest_d2c(repository)
        original = repository.get_outbox(d2c.outbox_id).payload_json
        client = FakeHttpClient()

        result = self.worker(
            repository,
            client,
            components_url="https://backend.invalid/api/iot/{device_id}/components",
        ).run_once()

        self.assertEqual(result.due, 10)
        url, body, headers = client.calls[0]
        self.assertEqual(url, "https://backend.invalid/api/iot/DJUA-KIN-000001/components")
        self.assertEqual(body, original)
        self.assertEqual(headers["Idempotency-Key"], "D2:DJUA-KIN-000001:9IX")
        self.assertEqual(headers["X-DJUA-Topic"], "djua/test/DJUA-KIN-000001/components/events")
        self.assertTrue(all(call[2]["X-DJUA-Topic"].endswith("/telemetry") for call in client.calls[1:]))
        self.assertEqual(repository.get_outbox(d2c.outbox_id).status, OutboxStatus.PUBLISHED)

    def test_without_components_url_d2c_uses_backend_url_with_kit_id(self):
        repository = self.repository("http")
        self.ingest_d2c(repository)
        client = FakeHttpClient()

        self.worker(repository, client).run_once()

        self.assertEqual(
            client.calls[0][0],
            "https://backend.invalid/api/iot/DJUA-KIN-000001/telemetry",
        )

    def test_both_mode_mqtt_ack_does_not_prevent_http_delivery(self):
        repository = self.repository("both")
        d2c = self.ingest_d2c(repository)
        mqtt = FakeTransport(mids=[51])
        MqttOutboxWorker(repository, mqtt, MqttPublisher(mqtt, repository)).run_once()
        mqtt.ack(51)
        self.assertTrue(repository.get_outbox(d2c.outbox_id).mqtt_done)
        self.assertEqual(repository.get_outbox(d2c.outbox_id).status, OutboxStatus.PENDING)

        http = FakeHttpClient([HttpResult(503), HttpResult(201)])
        worker = self.worker(
            repository,
            http,
            components_url="https://backend.invalid/components",
        )
        self.assertEqual(worker.run_once().failed, 1)
        self.now += timedelta(seconds=3)
        self.assertEqual(worker.run_once().published, 1)

        self.assertEqual([call[0] for call in http.calls], ["https://backend.invalid/components"] * 2)
        self.assertEqual(http.calls[0][2]["Idempotency-Key"], http.calls[1][2]["Idempotency-Key"])
        self.assertEqual(repository.get_outbox(d2c.outbox_id).status, OutboxStatus.PUBLISHED)
        self.assertEqual(repository.get_inbound(d2c.sms_id).status, InboundStatus.PUBLISHED)
        self.assertEqual(len(mqtt.calls), 1)


if __name__ == "__main__":
    unittest.main()
