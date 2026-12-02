"""Tests for the pytuya payload decoding."""

import json

import pytest

from custom_components.localtuya.core.pytuya import EmptyListener, TuyaProtocol
from custom_components.localtuya.core.pytuya.cipher import AESCipher

DEVICE_ID = "767823809c9c1f458745"
LOCAL_KEY = "wV[NcWGUSFF`dSgO"

# Status of a fan whose serial number DP (109) was never programmed, the device
# reports it as raw 0xFF bytes which are not valid UTF-8.
STATUS_INVALID_UTF8 = (
    b'{"devId":"767823809c9c1f458745","dps":{"1":true,"2":"Normal","3":2,'
    b'"15":false,"109":"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff",'
    b'"110":"","113":false}}'
)


def _protocol(version: float) -> TuyaProtocol:
    return TuyaProtocol(DEVICE_ID, LOCAL_KEY, version, False, EmptyListener())


def _encrypt(payload: bytes, key: str = LOCAL_KEY) -> bytes:
    return AESCipher(key.encode("latin1")).encrypt(payload, use_base64=False)


def test_payload_to_text_valid_utf8():
    """Valid payloads are decoded unchanged."""
    payload = '{"dps":{"1":true,"20":"café"}}'
    assert TuyaProtocol._payload_to_text(payload.encode()) == payload


def test_payload_to_text_replaces_invalid_bytes_in_json():
    """Invalid bytes in a JSON payload are replaced instead of raising."""
    text = TuyaProtocol._payload_to_text(STATUS_INVALID_UTF8)
    dps = json.loads(text)["dps"]

    assert dps["3"] == 2
    assert dps["109"] == "�" * 12


def test_payload_to_text_raises_on_garbage():
    """Non JSON garbage, e.g. from a wrong local key, still raises."""
    with pytest.raises(UnicodeDecodeError):
        TuyaProtocol._payload_to_text(b"\x8c\xbd\xe6\x9a\xff\xfe{")


async def test_decode_payload_v33_with_invalid_utf8_string_dp():
    """A 3.3 status with a non UTF-8 string DP must still return its DPs."""
    protocol = _protocol(3.3)

    decoded = protocol._decode_payload(_encrypt(STATUS_INVALID_UTF8))

    assert "Error" not in decoded
    assert decoded["dps"]["1"] is True
    assert decoded["dps"]["2"] == "Normal"
    assert decoded["dps"]["3"] == 2
    assert decoded["dps"]["109"] == "�" * 12
    assert protocol.dispatched_dps == decoded["dps"]


async def test_decode_payload_v33_valid_payload():
    """A regular 3.3 status is decoded as before."""
    protocol = _protocol(3.3)
    status = b'{"devId":"767823809c9c1f458745","dps":{"1":false,"3":5}}'

    decoded = protocol._decode_payload(_encrypt(status))

    assert decoded["dps"] == {"1": False, "3": 5}


async def test_decode_payload_v33_wrong_local_key():
    """A payload encrypted with another key is still reported as an error."""
    protocol = _protocol(3.3)
    status = b'{"devId":"767823809c9c1f458745","dps":{"1":false,"3":5}}'

    decoded = protocol._decode_payload(_encrypt(status, "0123456789abcdef"))

    assert "Error" in decoded
    assert "dps" not in decoded
