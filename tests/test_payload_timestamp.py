"""Tests for the timestamp ("t") field in generated command payloads.

Every command whose payload template has a "t" key must be sent with the
current time in "t" (an int where the template says "int", as protocol 3.4/3.5
CONTROL_NEW does, otherwise a string), and "uid" must keep its own value.
"""

import asyncio
import json
import time

import pytest

from custom_components.localtuya.core.pytuya import TuyaProtocol, payload_dict
from custom_components.localtuya.core.pytuya.const import CMDType

from . import DEVICE_CONFIG

DEVICE_ID = DEVICE_CONFIG["device_id"]
LOCAL_KEY = DEVICE_CONFIG["local_key"]
VERSIONS = (3.1, 3.2, 3.3, 3.4, 3.5)

# Commands with a "t" in their payload template for at least one device type.
TIMESTAMPED_COMMANDS = sorted(
    {
        command
        for commands in payload_dict.values()
        for command, template in commands.items()
        if "t" in template.get("command", {})
    }
)

# tests/__init__.init() replaces this asyncio function for the platform tests;
# keep the real one so these tests get a working event loop whatever the order.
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


def template_for(dev_type, command):
    """The payload template _generate_payload() starts from for this device type."""
    own = payload_dict.get(dev_type, {}).get(command, {})
    if "command" in own:
        return own["command"]
    return payload_dict["type_0a"].get(command, {}).get("command", {})


def generate(version, command, data=None, node_id=None):
    """Return (sent command, decoded JSON payload, payload template used)."""
    protocol = TuyaProtocol(DEVICE_ID, LOCAL_KEY, version, False, Listener())
    template = template_for(protocol.dev_type, command)
    msg = protocol._generate_payload(command, data, nodeId=node_id)
    return msg.cmd, json.loads(msg.payload) if msg.payload else {}, template


@pytest.mark.parametrize("command", TIMESTAMPED_COMMANDS)
@pytest.mark.parametrize("version", VERSIONS)
async def test_timestamp_goes_in_t(version, command):
    _, payload, template = generate(version, command, {"1": True})
    if "t" not in template:
        pytest.skip(f"{command!r} has no timestamp on v{version}")

    now = int(time.time())
    if template["t"] == "int":
        assert isinstance(payload["t"], int)
    else:
        assert isinstance(payload["t"], str)
    assert abs(int(payload["t"]) - now) <= 2

    # "uid" keeps its own value, and isn't added where the template has none.
    if "uid" in template:
        assert payload["uid"] == DEVICE_ID
    else:
        assert "uid" not in payload


@pytest.mark.parametrize("version", (3.4, 3.5))
async def test_v34_v35_control_payload(version):
    """The protocol 5 control format: integer t, data.dps, no uid."""
    cmd, payload, _ = generate(version, CMDType.CONTROL, {"1": False})

    assert cmd == CMDType.CONTROL_NEW
    assert payload["protocol"] == 5
    assert isinstance(payload["t"], int)
    assert payload["data"]["dps"] == {"1": False}
    assert "uid" not in payload


async def test_v35_control_for_sub_device_keeps_cid():
    cmd, payload, _ = generate(3.5, CMDType.CONTROL, {"1": True}, node_id="a1b2c3")

    assert cmd == CMDType.CONTROL_NEW
    assert isinstance(payload["t"], int)
    assert payload["data"] == {"cid": "a1b2c3", "dps": {"1": True}}
