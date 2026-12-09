import json
import tempfile
import unittest
from pathlib import Path

from djua_sms_gateway.config import D2SecurityConfig
from djua_sms_gateway.gsm.sms_receiver import ReceiveDisposition, SmsReceiver
from djua_sms_gateway.mqtt.publisher import MqttPublisher
from djua_sms_gateway.services.ingestion import SmsIngestionService
from djua_sms_gateway.services.outbox_worker import MqttOutboxWorker
from djua_sms_gateway.storage import Database, SmsRepository
from djua_sms_gateway.storage.models import OutboxStatus
from tests.unit.gsm.fakes import FakeModem, cmti, modem_sms
from tests.unit.mqtt.fakes import FakeTransport


KEY = bytes.fromhex(
    "000102030405060708090A0B0C0D0E0F"
    "101112131415161718191A1B1C1D1E1F"
)

D2C = "D2C,DJUA-KIN-000001,9IX,T70400,255S0,05,3E,8,I,01,cm7X9uxsaME"


class D2CGsmMqttFlowTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.repository = SmsRepository(
            Database(Path(self.tempdir.name) / "gateway.db")
        )
        self.ingestion = SmsIngestionService(
            self.repository,
            d2_security=D2SecurityConfig(
                mode="production",
                hmac_keys={"DJUA-KIN-000001": KEY},
                sender_bindings={"DJUA-KIN-000001": ("+243810000001",)},
            ),
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_simulated_sim868_d2c_reaches_mqtt_components_topic(self):
        modem = FakeModem([modem_sms(D2C, index=32)], [cmti(32)])
        receive = SmsReceiver(modem, self.ingestion).poll_once()
        self.assertEqual(receive.disposition, ReceiveDisposition.STORED)
        self.assertTrue(receive.deleted)
        self.assertEqual(modem.deleted, [("SM", 32)])

        pending = self.repository.list_pending_outbox()
        self.assertEqual(len(pending), 1)
        outbox = pending[0]
        self.assertEqual(
            outbox.topic,
            "djua/test/DJUA-KIN-000001/components/events",
        )

        mqtt = FakeTransport(mids=[302])
        MqttOutboxWorker(
            self.repository,
            mqtt,
            MqttPublisher(mqtt, self.repository),
        ).run_once()
        published = next(call for call in mqtt.calls if call[1] == outbox.topic)
        payload = json.loads(published[2])
        self.assertEqual(payload["protocol"], "D2C")
        self.assertEqual(payload["kit_id"], "DJUA-KIN-000001")
        self.assertFalse(payload["components"]["battery"]["present"])
        self.assertFalse(payload["components"]["ac"]["present"])

        mqtt.ack(302)
        self.assertEqual(
            self.repository.get_outbox(outbox.id).status,
            OutboxStatus.PUBLISHED,
        )


if __name__ == "__main__":
    unittest.main()
