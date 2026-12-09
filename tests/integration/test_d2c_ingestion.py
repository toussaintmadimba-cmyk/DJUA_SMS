import json
import tempfile
import unittest
from pathlib import Path

from djua_sms_gateway.config import D2SecurityConfig
from djua_sms_gateway.services.ingestion import (
    IngestionDisposition,
    SmsIngestionService,
)
from djua_sms_gateway.storage import Database, SmsRepository
from djua_sms_gateway.storage.models import InboundStatus, RawSmsInput


KEY = bytes.fromhex(
    "000102030405060708090A0B0C0D0E0F"
    "101112131415161718191A1B1C1D1E1F"
)

D2C = "D2C,DJUA-KIN-000001,9IX,T70400,255S0,05,3E,8,I,01,cm7X9uxsaME"
D2C_DEV = "D2C,DJUA-KIN-000001,9IX,T70400,255S0,0G,33,CN40,I,01,-"
# Meme sequence 9IX que D2C, contenu different : conflit de message_id.
D2T2_SAME_SEQUENCE = (
    "D2T2,DJUA-KIN-000001,"
    "AAAwOWq5NngHW80VA4R-WaCBdhPGDgAH0AB8RxgBM4AOAAAR"
    "gj9B9AmNBZ4ABfgjA-AyAAGLAAHuAH_A,"
    "rHcRllcP4gs"
)


class D2CIngestionTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.repository = SmsRepository(
            Database(Path(self.tempdir.name) / "gateway.db")
        )
        self.service = SmsIngestionService(
            self.repository,
            d2_security=D2SecurityConfig(
                mode="production",
                hmac_keys={"DJUA-KIN-000001": KEY},
                sender_bindings={"DJUA-KIN-000001": ("+243810000001",)},
            ).validate(),
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def raw(self, body, *, sender="+243810000001", modem_timestamp="t1"):
        return RawSmsInput(
            sender=sender,
            raw_body=body,
            modem_timestamp=modem_timestamp,
            gateway_received_at="2025-12-09T12:00:07.000000+00:00",
        )

    def test_d2c_queues_components_events_topic(self):
        result = self.service.ingest(self.raw(D2C))
        self.assertEqual(result.disposition, IngestionDisposition.QUEUED)

        inbound = self.repository.get_inbound(result.sms_id)
        outbox = self.repository.get_outbox(result.outbox_id)
        payload = json.loads(outbox.payload_json)
        self.assertEqual(inbound.protocol_version, "D2C")
        self.assertEqual(inbound.message_id, "D2:DJUA-KIN-000001:9IX")
        self.assertEqual(inbound.auth_status, "VERIFIED")
        self.assertEqual(
            outbox.topic,
            "djua/test/DJUA-KIN-000001/components/events",
        )
        self.assertEqual(payload["kit_id"], "DJUA-KIN-000001")
        self.assertEqual(payload["protocol"], "D2C")
        self.assertEqual(payload["timestamp"], "2025-12-09T13:00:00+01:00")
        self.assertFalse(payload["components"]["battery"]["present"])
        self.assertTrue(payload["components"]["ac"]["changed"])

    def test_identical_replay_is_duplicate_logical(self):
        first = self.service.ingest(self.raw(D2C, modem_timestamp="t1"))
        second = self.service.ingest(self.raw(D2C, modem_timestamp="t2"))
        self.assertEqual(first.disposition, IngestionDisposition.QUEUED)
        self.assertEqual(second.disposition, IngestionDisposition.DUPLICATE_LOGICAL)
        self.assertEqual(second.duplicate_of_sms_id, first.sms_id)
        self.assertEqual(self.repository.count_outbox(), 1)

    def test_sequence_shared_with_d2t2_conflicts_on_different_content(self):
        old = self.service.ingest(self.raw(D2T2_SAME_SEQUENCE, modem_timestamp="old"))
        new = self.service.ingest(self.raw(D2C, modem_timestamp="new"))
        self.assertEqual(old.disposition, IngestionDisposition.QUEUED)
        self.assertEqual(new.disposition, IngestionDisposition.INVALID)
        row = self.repository.get_inbound(new.sms_id)
        self.assertEqual(row.security_status, "MESSAGE_ID_CONFLICT")
        self.assertEqual(row.conflict_with_sms_id, old.sms_id)
        self.assertEqual(self.repository.count_outbox(), 1)

    def test_bad_hmac_is_archived_without_outbox(self):
        result = self.service.ingest(self.raw(D2C[:-1] + "A", modem_timestamp="bad"))
        self.assertEqual(result.disposition, IngestionDisposition.INVALID)
        inbound = self.repository.get_inbound(result.sms_id)
        self.assertEqual(inbound.status, InboundStatus.INVALID)
        self.assertEqual(inbound.security_status, "AUTH_INVALID")
        self.assertEqual(self.repository.count_outbox(), 0)

    def test_production_rejects_dash_auth_and_unbound_sender(self):
        dash = self.service.ingest(self.raw(D2C_DEV, modem_timestamp="dash"))
        self.assertEqual(dash.disposition, IngestionDisposition.INVALID)
        self.assertEqual(
            self.repository.get_inbound(dash.sms_id).security_status,
            "AUTH_REQUIRED",
        )
        stranger = self.service.ingest(
            self.raw(D2C, sender="+243899999999", modem_timestamp="x")
        )
        self.assertEqual(stranger.disposition, IngestionDisposition.INVALID)
        row = self.repository.get_inbound(stranger.sms_id)
        self.assertEqual(row.security_status, "SENDER_DEVICE_MISMATCH")
        self.assertEqual(row.auth_status, "VERIFIED")
        self.assertEqual(self.repository.count_outbox(), 0)

    def test_development_dash_is_queued_not_verified(self):
        service = SmsIngestionService(
            self.repository,
            d2_security=D2SecurityConfig(mode="development"),
        )
        result = service.ingest(self.raw(D2C_DEV, modem_timestamp="dev"))
        self.assertEqual(result.disposition, IngestionDisposition.QUEUED)
        payload = json.loads(self.repository.get_outbox(result.outbox_id).payload_json)
        self.assertEqual(payload["auth_status"], "NOT_VERIFIED")

    def test_malformed_d2c_is_invalid_not_sent_to_d2_codec(self):
        result = self.service.ingest(self.raw("D2C,DJUA-KIN-000001,9IX", modem_timestamp="m"))
        self.assertEqual(result.disposition, IngestionDisposition.INVALID)
        self.assertEqual(
            self.repository.get_inbound(result.sms_id).validation_status,
            "FIELD_COUNT",
        )


if __name__ == "__main__":
    unittest.main()
