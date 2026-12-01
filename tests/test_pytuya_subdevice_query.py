"""Protocol tests: a 3.3 gateway cannot reach one of its sub-devices."""

import asyncio
import json
import struct

import pytest

from custom_components.localtuya.core import pytuya
from custom_components.localtuya.core.pytuya import parser
from custom_components.localtuya.core.pytuya.cipher import AESCipher
from custom_components.localtuya.core.pytuya.const import CMDType, TuyaMessage

LOCAL_KEY = "0123456789abcdef"
GATEWAY_ID = "gateway"
VERSION_HEADER = b"3.3" + b"\0" * 12
DATA_UNVALID = "json obj data unvalid"  # codespell:ignore


@pytest.fixture(autouse=True)
def real_running_loop(monkeypatch):
    """tests/__init__.py init() replaces asyncio.get_running_loop for the rest of the
    session; the protocol and the fake gateway need the real one."""
    monkeypatch.setattr(asyncio, "get_running_loop", asyncio.events.get_running_loop)


class FakeGateway(asyncio.Transport):
    """Answers like a 3.3 gateway: state for the node ids in `states`, DATA_UNVALID
    for any other one, and an empty ACK for a type_0d (CONTROL_NEW) query unless
    `answers_type_0d` is set."""

    def __init__(self, protocol, states, answers_type_0a=True, answers_type_0d=False):
        super().__init__()
        self._protocol = protocol
        self._cipher = AESCipher(LOCAL_KEY.encode("latin1"))
        self.states = states
        self.answers_type_0a = answers_type_0a
        self.answers_type_0d = answers_type_0d
        self.requests = []

    def is_closing(self):
        return False

    def write(self, data):
        request = parser.unpack_message(data, no_retcode=True)
        body = request.payload
        if body.startswith(VERSION_HEADER):
            body = body[len(VERSION_HEADER) :]
        cid = json.loads(self._cipher.decrypt(body, False)).get("cid") or None
        self.requests.append((request.cmd, cid))
        answer = None
        if request.cmd == CMDType.DP_QUERY:
            if cid in self.states and self.answers_type_0a:
                answer = self._state(cid)
            else:
                answer = DATA_UNVALID
        elif request.cmd == CMDType.CONTROL_NEW and self.answers_type_0d:
            answer = self._state(cid) if cid in self.states else None
        payload = struct.pack(">I", 0)
        if answer is not None:
            payload += self._cipher.encrypt(answer.encode(), False)
        reply = parser.pack_message(
            TuyaMessage(request.seqno, request.cmd, 0, payload, 0)
        )
        asyncio.get_running_loop().call_soon(self._protocol.data_received, reply)

    def _state(self, cid):
        answer = {"devId": GATEWAY_ID, "dps": self.states[cid]}
        if cid:
            answer["cid"] = cid
        return json.dumps(answer)


class GatewayListener(pytuya.EmptyListener):
    def __init__(self):
        self.sub_devices = {}


def connect(states, **options):
    listener = GatewayListener()
    protocol = pytuya.TuyaProtocol(GATEWAY_ID, LOCAL_KEY, 3.3, False, listener)
    protocol.transport = FakeGateway(protocol, states, **options)
    return protocol, listener


async def test_unreachable_subdevice_does_not_break_the_next_ones():
    protocol, _listener = connect({"before": {"1": True}, "after": {"1": False}})

    assert await protocol.status(cid="before") == {"1": True}
    assert await protocol.status(cid="unreachable") == {}
    assert protocol.dev_type == "type_0a"
    assert await protocol.status(cid="after") == {"1": False}
    assert protocol.transport.requests[-1] == (CMDType.DP_QUERY, "after")


async def test_unreachable_subdevice_gets_its_state_when_it_answers_again():
    protocol, _listener = connect({"before": {"1": True}})

    assert await protocol.status(cid="unreachable") == {}
    protocol.transport.states["unreachable"] = {"1": True}
    assert await protocol.status(cid="unreachable") == {"1": True}


async def test_device_without_subdevices_still_switches_to_type_0d():
    protocol, _listener = connect(
        {None: {"1": True}}, answers_type_0a=False, answers_type_0d=True
    )

    assert await protocol.status() == {"1": True}
    assert protocol.dev_type == "type_0d"


async def test_gateway_that_needs_type_0d_keeps_it():
    protocol, _listener = connect(
        {"a": {"1": True}, "b": {"1": False}},
        answers_type_0a=False,
        answers_type_0d=True,
    )

    assert await protocol.status(cid="a") == {"1": True}
    assert protocol.dev_type == "type_0d"
    assert await protocol.status(cid="b") == {"1": False}
