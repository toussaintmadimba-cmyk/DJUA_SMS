import unittest

from djua_sms_gateway.protocol.d2 import D2AuthStatus, D2ProtocolError
from djua_sms_gateway.protocol.d2c import (
    d2c_backend_topic,
    normalize_d2c_to_backend,
    parse_d2c,
    verify_d2c_security,
)
from djua_sms_gateway.protocol.dispatch import detect_protocol


KEY = bytes(range(32))

# Batterie et AC perdues (batterie hors plage), detection a 13:00 GMT+1.
BATTERY_AC_LOST = "D2C,DJUA-KIN-000001,9IX,T70400,255S0,05,3E,8,I,01,cm7X9uxsaME"
BOOT = "D2C,DJUA-KIN-000001,9HO,T702RK,N5C,00,33,CN40,2R,03,4HbinyT6RV0"
RTC_INVALID = "D2C,DJUA-KIN-000001,9J2,-,4ABK0,1S,2N,0,7,00,zSG2CIypOlU"


class D2CProtocolTests(unittest.TestCase):
    def test_dispatch_recognises_d2c_without_changing_others(self):
        self.assertEqual(detect_protocol(BATTERY_AC_LOST), "D2C")
        self.assertEqual(detect_protocol("D2E,x"), "D2E")
        self.assertEqual(detect_protocol("D2T2,x"), "D2T2")
        with self.assertRaises(D2ProtocolError):
            detect_protocol("D2CX,x")

    def test_topic_is_components_events(self):
        message = parse_d2c(BATTERY_AC_LOST)
        self.assertEqual(
            d2c_backend_topic(message),
            "djua/test/DJUA-KIN-000001/components/events",
        )
        self.assertEqual(
            d2c_backend_topic(message, "djua/prod/"),
            "djua/prod/DJUA-KIN-000001/components/events",
        )

    def test_normalized_payload_is_exact(self):
        message = parse_d2c(BATTERY_AC_LOST)
        status = verify_d2c_security(message, mode="production", key=KEY,
                                     sender="+243810000001",
                                     allowed_senders=("+243810000001",))
        payload = normalize_d2c_to_backend(
            message,
            gateway_received_at="2025-12-09T12:00:07+00:00",
            auth_status=status,
        )
        absent = {"present": False, "changed": True}
        ok = {"present": True, "changed": False}
        self.assertEqual(payload, {
            "protocol": "D2C",
            "message_id": "D2:DJUA-KIN-000001:9IX",
            "sequence": 12345,
            "kit_id": "DJUA-KIN-000001",
            "uptime_ms": 3600000,
            "gateway_received_at": "2025-12-09T12:00:07+00:00",
            "timestamp": "2025-12-09T13:00:00+01:00",
            "timezone": "GMT+1",
            "boot": False,
            "components": {
                "battery": {**absent, "fault_code": 8, "fault": "RANGE"},
                "solar": {**ok, "fault_code": 0, "fault": "NONE"},
                "ac": {**absent, "fault_code": 0, "fault": "NONE"},
                "dc_loads": {**ok, "fault_code": 0, "fault": "NONE"},
                "gps": {**ok, "fault_code": 0, "fault": "NONE"},
                "rtc": ok,
                "gsm": ok,
            },
            "gsm_signal": {"csq": 18},
            "validity": {"rtc": True},
            "auth_status": "VERIFIED",
        })

    def test_boot_frame_and_unknown_signal(self):
        payload = normalize_d2c_to_backend(
            parse_d2c(BOOT),
            gateway_received_at="x",
            auth_status=D2AuthStatus.VERIFIED,
        )
        self.assertTrue(payload["boot"])
        self.assertIsNone(payload["gsm_signal"]["csq"])
        self.assertFalse(payload["components"]["gps"]["present"])
        self.assertEqual(payload["components"]["gps"]["fault"], "TIMEOUT")
        self.assertFalse(
            any(entry["changed"] for entry in payload["components"].values())
        )

    def test_invalid_rtc_has_no_timestamp(self):
        payload = normalize_d2c_to_backend(
            parse_d2c(RTC_INVALID),
            gateway_received_at="x",
            auth_status=D2AuthStatus.VERIFIED,
        )
        self.assertNotIn("timestamp", payload)
        self.assertFalse(payload["validity"]["rtc"])
        self.assertTrue(payload["components"]["gsm"]["changed"])
        self.assertFalse(payload["components"]["rtc"]["present"])

    def test_production_rejects_unsigned_and_unbound_sender(self):
        unsigned = parse_d2c(BATTERY_AC_LOST.rsplit(",", 1)[0] + ",-")
        with self.assertRaises(D2ProtocolError) as raised:
            verify_d2c_security(unsigned, mode="production", key=KEY)
        self.assertEqual(raised.exception.code, "AUTH_REQUIRED")

        message = parse_d2c(BATTERY_AC_LOST)
        with self.assertRaises(D2ProtocolError) as raised:
            verify_d2c_security(message, mode="production", key=KEY,
                                sender="+243899999999",
                                allowed_senders=("+243810000001",))
        self.assertEqual(raised.exception.code, "SENDER_DEVICE_MISMATCH")
        with self.assertRaises(D2ProtocolError) as raised:
            verify_d2c_security(message, mode="production", key=KEY,
                                sender="+243810000001", allowed_senders=())
        self.assertEqual(raised.exception.code, "SENDER_BINDING_REQUIRED")

    def test_wrong_key_is_auth_invalid(self):
        with self.assertRaises(D2ProtocolError) as raised:
            verify_d2c_security(parse_d2c(BATTERY_AC_LOST),
                                mode="development", key=bytes(32))
        self.assertEqual(raised.exception.code, "AUTH_INVALID")


if __name__ == "__main__":
    unittest.main()
