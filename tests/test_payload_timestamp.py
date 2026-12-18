"""Tests for the timestamp ("t") field in generated command payloads."""

import asyncio
import json
import time

import pytest

from custom_components.localtuya.core.pytuya import TuyaProtocol
from custom_components.localtuya.core.pytuya.const import CMDType

DEVICE_ID = "767823809c9c1f458745"
LOCAL_KEY = "wV[NcWGUSFF`dSgO"

# tests/__init__.init() replaces these asyncio functions for the platform tests;
# keep the real ones so these tests get a working event loop whatever the order.
REAL_GET_RUNNING_LOOP = asyncio.get_running_loop


@pytest.fixture(autouse=True)
def real_asyncio(monkeypatch):
    monkeypatch.setattr(asyncio, "get_running_loop", REAL_GET_RUNNING_LOOP)


class Listener:
    sub_devices = {}

    def status_updated(self, status):
        pass

    def disconnected(self, exc=""):
        pass


def payload_for(version, command, dps):
    listener = Listener()
    protocol = TuyaProtocol(DEVICE_ID, LOCAL_KEY, version, False, listener)
    msg = protocol._generate_payload(command, dps)
    return msg.cmd, json.loads(msg.payload)


@pytest.mark.parametrize("version", [3.4, 3.5])
async def test_v34_v35_control_has_integer_timestamp(version):
    before = int(time.time())
    cmd, payload = payload_for(version, CMDType.CONTROL, {"1": False})
    after = int(time.time())

    assert cmd == CMDType.CONTROL_NEW
    assert payload["protocol"] == 5
    assert isinstance(payload["t"], int)
    assert before <= payload["t"] <= after
    assert payload["data"]["dps"] == {"1": False}
    # The protocol 5 control format has no uid; the timestamp must not land there.
    assert "uid" not in payload


async def test_v33_control_has_string_timestamp_and_device_uid():
    before = int(time.time())
    _, payload = payload_for(3.3, CMDType.CONTROL, {"1": True})
    after = int(time.time())

    assert isinstance(payload["t"], str)
    assert before <= int(payload["t"]) <= after
    assert payload["uid"] == DEVICE_ID
    assert payload["devId"] == DEVICE_ID
    assert payload["dps"] == {"1": True}
