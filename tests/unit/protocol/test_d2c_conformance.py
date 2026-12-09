import json
import unittest
from pathlib import Path

from djua_sms_gateway.protocol.d2 import (
    D2AuthStatus,
    D2ProtocolError,
    gsm7_septet_count,
)
from djua_sms_gateway.protocol.d2c import parse_d2c, verify_d2c_security


VECTORS_PATH = (
    Path(__file__).resolve().parents[2]
    / "vectors"
    / "d2c_conformance.json"
)


def decoded(message):
    return {
        "device": message.device_id,
        "sequence": message.sequence,
        "rtc": message.rtc_epoch_s,
        "uptime": message.uptime_ms,
        "changed": message.changed,
        "state": message.state,
        "faults": message.faults,
        "csq": message.csq,
        "flags": message.flags,
    }


class D2CConformanceVectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
        cls.test_key = bytes.fromhex(cls.document["test_key_hex"])

    def test_valid_vectors_are_exact(self):
        for vector in self.document["valid"]:
            with self.subTest(vector["name"]):
                message = parse_d2c(vector["wire"])
                self.assertEqual(decoded(message), vector["frame"])
                self.assertEqual(gsm7_septet_count(vector["wire"]), vector["septets"])
                self.assertLessEqual(vector["septets"], 160)
                if vector["signed"]:
                    status = verify_d2c_security(
                        message, mode="development", key=self.test_key
                    )
                    self.assertEqual(status, D2AuthStatus.VERIFIED)
                else:
                    status = verify_d2c_security(
                        message, mode="development", key=self.test_key
                    )
                    self.assertEqual(status, D2AuthStatus.NOT_VERIFIED)
                    with self.assertRaises(D2ProtocolError) as raised:
                        verify_d2c_security(
                            message, mode="production", key=self.test_key
                        )
                    self.assertEqual(raised.exception.code, "AUTH_REQUIRED")

    def test_invalid_vectors_fail_for_declared_reason(self):
        for vector in self.document["invalid"]:
            with self.subTest(vector["name"]):
                with self.assertRaises(D2ProtocolError) as raised:
                    message = parse_d2c(vector["wire"])
                    verify_d2c_security(
                        message, mode="development", key=self.test_key
                    )
                self.assertEqual(
                    raised.exception.code,
                    vector["gateway_error"],
                )

    def test_firmware_copy_is_identical_when_available(self):
        firmware = (
            Path(__file__).resolve().parents[4]
            / "iot_box"
            / "tests"
            / "d2c"
            / "d2c_conformance.json"
        )
        if not firmware.exists():
            self.skipTest("depot firmware iot_box absent de cette machine")
        self.assertEqual(
            json.loads(firmware.read_text(encoding="utf-8")),
            self.document,
        )


if __name__ == "__main__":
    unittest.main()
