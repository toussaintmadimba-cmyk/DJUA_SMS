import tempfile
import unittest
from pathlib import Path

from djua_sms_gateway.storage import Database, SmsRepository
from tests.unit.mqtt.fakes import seed_outbox


class HttpOutboxD2CPriorityTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.repository = SmsRepository(
            Database(Path(self.tempdir.name) / "gateway.db"),
            backend_transport="http",
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_components_and_geofence_events_precede_telemetry_by_id(self):
        telemetry_1 = seed_outbox(self.repository, key="1")
        components = seed_outbox(
            self.repository,
            key="2",
            topic="djua/test/DJUA-KIN-000002/components/events",
        )
        telemetry_3 = seed_outbox(self.repository, key="3")
        geofence = seed_outbox(
            self.repository,
            key="4",
            topic="djua/test/DJUA-KIN-000004/geofence/events",
        )

        ordered = [row.id for row in self.repository.list_pending_http_outbox()]

        self.assertEqual(
            ordered,
            [components.id, geofence.id, telemetry_1.id, telemetry_3.id],
        )

    def test_telemetry_only_order_is_unchanged(self):
        rows = [seed_outbox(self.repository, key=str(i)) for i in range(1, 6)]
        self.assertEqual(
            [row.id for row in self.repository.list_pending_http_outbox(limit=3)],
            [row.id for row in rows[:3]],
        )

    def test_similar_but_different_topic_is_not_prioritised(self):
        telemetry = seed_outbox(self.repository, key="1")
        lookalike = seed_outbox(
            self.repository,
            key="2",
            topic="djua/test/DJUA-KIN-000002/components/events/extra",
        )
        self.assertEqual(
            [row.id for row in self.repository.list_pending_http_outbox()],
            [telemetry.id, lookalike.id],
        )


if __name__ == "__main__":
    unittest.main()
