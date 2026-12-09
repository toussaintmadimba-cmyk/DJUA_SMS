"""Codec D2C : changement d'état des composants du kit (perte / retour).

D2C est un nouveau format filaire. Il ne modifie ni D2T, ni D2T2, ni D2E.
La forme exacte est :

    D2C,DEV,SEQ,RTC,UPTIME,CHG,STATE,FAULTS,CSQ,FLAGS,AUTH

Bits CHG/STATE (1 = présent) : 0 batterie, 1 solaire, 2 AC, 3 charges DC,
4 GPS, 5 RTC, 6 GSM. FAULTS : un quartet par slot (batterie, solaire, AC,
charges DC, GPS), codes MeasureFault du firmware. Voir docs/sms_protocol_d2c.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .d2 import (
    D2AuthStatus,
    D2ProtocolError,
    DEVICE_ID_RE,
    RTC_MAX_EPOCH_S,
    RTC_MIN_EPOCH_S,
    UINT32_MAX,
    _decode_optional_u36,
    _decode_u36,
    _validate_auth_shape,
    _validate_wire,
    derive_message_id,
    verify_d2_security,
)


D2C_FIELD_COUNT = 11
D2C_COMPONENT_MASK = 0x7F
D2C_DEFINED_FLAGS = 0x03
D2C_FLAG_RTC = 0x01
D2C_FLAG_BOOT = 0x02
D2C_FAULTS_MAX = 0xFFFFF
D2C_CSQ_UNKNOWN = 99
D2C_GPS_FAULTS = frozenset({0, 1, 9})

# Ordre des bits CHG/STATE ; les 5 premiers ont aussi un slot de défaut.
D2C_COMPONENTS = ("battery", "solar", "ac", "dc_loads", "gps", "rtc", "gsm")
D2C_FAULT_SLOTS = 5

# Codes MeasureFault du firmware (drivers/electrical.h), alignés sur le contrat D3.
D2C_FAULT_NAMES = (
    "NONE",
    "DISABLED",
    "CONFIGURATION",
    "ADDRESS_CONFLICT",
    "IO",
    "WRONG_DEVICE",
    "NOT_READY",
    "OVERFLOW",
    "RANGE",
    "TIMEOUT",
    "CRC",
    "PROTOCOL",
    "COUNTER_RESET",
)


@dataclass(frozen=True)
class D2CMessage:
    """Changement d'état des composants détecté par le boîtier."""
    protocol_version: str
    device_id: str
    sequence: int
    rtc_epoch_s: int | None
    uptime_ms: int
    changed: int
    state: int
    faults: int
    csq: int
    flags: int
    auth: str
    signed_part: str = field(repr=False)
    raw_message: str = field(repr=False)

    @property
    def rtc_valid(self) -> bool:
        """Horodatage RTC de détection valide (bit 0 de FLAGS)."""
        return bool(self.flags & D2C_FLAG_RTC)

    @property
    def boot(self) -> bool:
        """État initial après démarrage du boîtier (bit 1 de FLAGS)."""
        return bool(self.flags & D2C_FLAG_BOOT)

    def present(self, index: int) -> bool:
        return bool(self.state & (1 << index))

    def was_changed(self, index: int) -> bool:
        return bool(self.changed & (1 << index))

    def fault_code(self, slot: int) -> int:
        return (self.faults >> (4 * slot)) & 0x0F


def _validate_coherence(message: D2CMessage) -> None:
    if message.flags & ~D2C_DEFINED_FLAGS:
        raise D2ProtocolError(
            "INVALID_FLAGS",
            "reserved D2C flag bits must be zero",
            "flags",
        )
    if message.rtc_valid != (message.rtc_epoch_s is not None):
        raise D2ProtocolError(
            "FLAG_VALUE_MISMATCH",
            "rtc must be '-' exactly when the RTC flag is clear",
            "rtc",
        )
    if message.boot != (message.changed == 0):
        raise D2ProtocolError(
            "FLAG_DEPENDENCY",
            "boot frame requires CHG=0 and a change frame requires CHG!=0",
            "changed",
        )
    if message.csq > 31 and message.csq != D2C_CSQ_UNKNOWN:
        raise D2ProtocolError(
            "OUT_OF_RANGE",
            "csq must be 0..31 or 99",
            "csq",
        )
    for slot in range(D2C_FAULT_SLOTS):
        name = D2C_COMPONENTS[slot]
        fault = message.fault_code(slot)
        if fault >= len(D2C_FAULT_NAMES):
            raise D2ProtocolError(
                "OUT_OF_RANGE",
                f"fault code {fault} is reserved",
                f"faults.{name}",
            )
        if slot == 4 and fault not in D2C_GPS_FAULTS:
            raise D2ProtocolError(
                "OUT_OF_RANGE",
                "gps fault must be 0, 1 or 9",
                "faults.gps",
            )
        if message.present(slot) and fault:
            raise D2ProtocolError(
                "FLAG_VALUE_MISMATCH",
                "a present component must not carry a fault",
                f"faults.{name}",
            )


def parse_d2c(raw_message: str) -> D2CMessage:
    """Analyse et valide strictement un SMS D2C brut."""
    _validate_wire(raw_message)
    fields = raw_message.split(",")

    if len(fields) != D2C_FIELD_COUNT:
        raise D2ProtocolError(
            "FIELD_COUNT",
            f"D2C requires {D2C_FIELD_COUNT} fields, got {len(fields)}",
        )

    (
        protocol,
        device_id,
        sequence_raw,
        rtc_raw,
        uptime_raw,
        changed_raw,
        state_raw,
        faults_raw,
        csq_raw,
        flags_raw,
        auth,
    ) = fields
    if protocol != "D2C":
        raise D2ProtocolError(
            "UNSUPPORTED_PROTOCOL",
            "expected D2C",
            "protocol",
        )
    if DEVICE_ID_RE.fullmatch(device_id) is None:
        raise D2ProtocolError(
            "INVALID_DEVICE_ID",
            "expected [A-Z0-9-]{1,32}",
            "device_id",
        )
    _validate_auth_shape(auth)

    message = D2CMessage(
        protocol_version="D2C",
        device_id=device_id,
        sequence=_decode_u36(
            sequence_raw,
            "sequence",
            minimum=1,
            maximum=UINT32_MAX,
        ),
        rtc_epoch_s=_decode_optional_u36(
            rtc_raw,
            "rtc",
            minimum=RTC_MIN_EPOCH_S,
            maximum=RTC_MAX_EPOCH_S,
        ),
        uptime_ms=_decode_u36(uptime_raw, "uptime_ms", maximum=UINT32_MAX),
        changed=_decode_u36(
            changed_raw,
            "changed",
            maximum=D2C_COMPONENT_MASK,
            fixed_width=2,
        ),
        state=_decode_u36(
            state_raw,
            "state",
            maximum=D2C_COMPONENT_MASK,
            fixed_width=2,
        ),
        faults=_decode_u36(faults_raw, "faults", maximum=D2C_FAULTS_MAX),
        csq=_decode_u36(csq_raw, "csq", maximum=D2C_CSQ_UNKNOWN),
        flags=_decode_u36(flags_raw, "flags", maximum=0xFF, fixed_width=2),
        auth=auth,
        signed_part=",".join(fields[:-1]),
        raw_message=raw_message,
    )
    _validate_coherence(message)
    return message


def verify_d2c_security(
    message: D2CMessage,
    *,
    mode: str,
    key: bytes | None,
    sender: str | None = None,
    allowed_senders: Iterable[str] | None = None,
) -> D2AuthStatus:
    """Vérifie HMAC et liaison expéditeur exactement comme pour D2T/D2T2/D2E."""
    return verify_d2_security(
        message,  # type: ignore[arg-type]
        mode=mode,
        key=key,
        sender=sender,
        allowed_senders=allowed_senders,
    )


def _formatted_timestamp(epoch_s: int) -> str:
    """Formate un epoch UTC en ISO 8601 heure locale GMT+1 (convention D2)."""
    local = datetime.fromtimestamp(
        epoch_s,
        timezone.utc,
    ).astimezone(timezone(timedelta(hours=1)))
    return local.isoformat(timespec="seconds")


def d2c_backend_topic(
    message: D2CMessage,
    prefix: str = "djua/test",
) -> str:
    """Topic MQTT des changements d'état des composants."""
    return f"{prefix.rstrip('/')}/{message.device_id}/components/events"


def normalize_d2c_to_backend(
    message: D2CMessage,
    *,
    gateway_received_at: str,
    auth_status: D2AuthStatus,
) -> dict[str, object]:
    """Produit le JSON backend D2C, uniquement à partir des champs transmis."""
    components: dict[str, dict[str, object]] = {}
    for index, name in enumerate(D2C_COMPONENTS):
        entry: dict[str, object] = {
            "present": message.present(index),
            "changed": message.was_changed(index),
        }
        if index < D2C_FAULT_SLOTS:
            code = message.fault_code(index)
            entry["fault_code"] = code
            entry["fault"] = D2C_FAULT_NAMES[code]
        components[name] = entry

    payload: dict[str, object] = {
        "protocol": "D2C",
        "message_id": derive_message_id(message),  # type: ignore[arg-type]
        "sequence": message.sequence,
        "kit_id": message.device_id,
        "uptime_ms": message.uptime_ms,
        "gateway_received_at": gateway_received_at,
        "boot": message.boot,
        "components": components,
        "gsm_signal": {
            "csq": None if message.csq == D2C_CSQ_UNKNOWN else message.csq,
        },
        "validity": {
            "rtc": message.rtc_valid,
        },
        "auth_status": auth_status.value,
    }
    if message.rtc_valid:
        # Heure de DÉTECTION côté boîtier, pas l'heure de réception.
        payload["timestamp"] = _formatted_timestamp(
            message.rtc_epoch_s  # type: ignore[arg-type]
        )
        payload["timezone"] = "GMT+1"
    return payload
