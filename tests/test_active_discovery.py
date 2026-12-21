"""Focused LocalTuya discovery tests; no Home Assistant runtime required.

The packet codec is mocked: these tests cover discovery orchestration and
payload construction, not the actual Tuya wire encryption.
"""

import asyncio
from dataclasses import dataclass
import importlib.util
import json
from pathlib import Path
import socket
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


def load_discovery():
    """Load discovery.py in an isolated package without importing HA."""
    name = "_localtuya_discovery_test"
    modules = {}
    for package in (name, name + ".core", name + ".core.pytuya"):
        modules[package] = ModuleType(package)
        modules[package].__path__ = []
    for package in ("homeassistant", "homeassistant.components"):
        modules[package] = ModuleType(package)
        modules[package].__path__ = []
    ha_network = ModuleType("homeassistant.components.network")
    ha_network.async_get_adapters = AsyncMock()
    modules[ha_network.__name__] = ha_network
    modules["homeassistant.components"].network = ha_network
    parser = ModuleType(name + ".core.pytuya.parser")
    parser.pack_message = Mock(return_value=b"request")
    parser.unpack_message = Mock()
    const = ModuleType(name + ".core.pytuya.const")

    @dataclass
    class TuyaMessage:
        seqno: int
        cmd: int
        retcode: int | None
        payload: bytes
        crc: int
        crc_good: bool
        prefix: int
        iv: bytes

    const.TuyaMessage = TuyaMessage
    modules[parser.__name__] = parser
    modules[const.__name__] = const
    path = (
        Path(__file__).resolve().parents[1] / "custom_components/localtuya/discovery.py"
    )
    spec = importlib.util.spec_from_file_location(name + ".discovery", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


discovery = load_discovery()


def adapter(*addresses, enabled=True):
    return {
        "enabled": enabled,
        "ipv4": [{"address": ip, "network_prefix": prefix} for ip, prefix in addresses],
    }


class DiscoveryTests(unittest.TestCase):
    def test_ipv4_broadcast_targets(self):
        adapters = [
            adapter(("192.168.50.12", 24), ("10.10.4.7", 23)),
            adapter(("192.168.50.12", 24), ("127.0.0.1", 8)),
            adapter(("0.0.0.0", 0), ("10.0.0.2", 31), ("10.0.0.3", 32)),
            adapter(("not-an-ip", 24)),
            adapter(("172.30.32.1", 23), enabled=False),
            adapter(("172.16.4.63", 26), ("224.0.0.1", 24)),
        ]
        self.assertEqual(
            discovery._broadcast_targets(adapters),
            [("10.10.4.7", "10.10.5.255"), ("192.168.50.12", "192.168.50.255")],
        )

    def test_packet_fields(self):
        self.assertEqual(discovery._discovery_packet("10.1.2.3"), b"request")
        args, kwargs = discovery.parser.pack_message.call_args
        message = args[0]
        self.assertEqual(message.cmd, 0x25)
        self.assertEqual(message.prefix, 0x6699)
        self.assertIsNone(message.retcode)
        self.assertEqual(json.loads(message.payload), {"from": "app", "ip": "10.1.2.3"})
        self.assertEqual(len(message.iv), 12)
        self.assertEqual(kwargs["hmac_key"], discovery.UDP_KEY)
        discovery._discovery_packet("10.1.2.3")
        second_message = discovery.parser.pack_message.call_args.args[0]
        self.assertNotEqual(message.iv, second_message.iv)

    def test_invalid_packets_and_ip_update(self):
        callback = Mock()
        client = discovery.TuyaDiscovery(callback, hass=object())
        for data in (
            {"from": "app", "ip": "10.1.2.3"},
            {"gwId": "bad", "ip": "invalid"},
            {"gwId": "bad", "ip": "2001:db8::1"},
            ["bad"],
        ):
            client.device_found(data)
        self.assertFalse(client.devices)
        callback.assert_not_called()
        client.device_found({"gwId": "test", "ip": "10.1.2.3"})
        client.device_found({"gwId": "test", "ip": "10.1.2.4"})
        self.assertEqual(client.devices["test"]["ip"], "10.1.2.4")

    def test_empty_decrypted_payload(self):
        discovery.parser.unpack_message.return_value = SimpleNamespace(payload=b"")
        self.assertEqual(discovery.decrypt_udp(discovery.PREFIX_6699_BIN), "")


class AsyncDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_enabled_ha_adapters(self):
        hass = object()
        adapters = [
            adapter(("192.168.50.12", 24)),
            adapter(("172.30.32.1", 23), enabled=False),
            adapter(("172.30.233.1", 24), enabled=False),
        ]
        with patch.object(
            discovery.network,
            "async_get_adapters",
            new=AsyncMock(return_value=adapters),
        ) as get:
            targets = await discovery._get_broadcast_targets(hass)
            get.assert_awaited_once_with(hass)
        self.assertEqual(targets, [("192.168.50.12", "192.168.50.255")])

    async def test_adapter_failure_preserves_passive_state(self):
        client = discovery.TuyaDiscovery(hass=object())
        with (
            patch.object(
                discovery.network,
                "async_get_adapters",
                new=AsyncMock(side_effect=OSError("network unavailable")),
            ),
            self.assertLogs(discovery._LOGGER, level="WARNING"),
            patch.object(discovery, "_discovery_packet") as packet,
        ):
            await client._active_discovery()
        packet.assert_not_called()

    async def test_shared_unicast_receiver(self):
        receiver = discovery._ActiveReceiver()
        first = discovery.TuyaDiscovery(hass=object())
        second = discovery.TuyaDiscovery(hass=object())
        with patch.object(discovery, "DISCOVERY_PORT", 0):
            await asyncio.gather(receiver.attach(first), receiver.attach(second))
        try:
            transport = receiver.transport
            port = transport.get_extra_info("sockname")[1]
            payload = json.dumps({"gwId": "test", "ip": "10.1.2.3"}).encode()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(payload, ("127.0.0.1", port))
                for _ in range(100):
                    if "test" in first.devices and "test" in second.devices:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(first.devices, second.devices)
            self.assertIn("test", first.devices)
            receiver.detach(first)
            self.assertIs(receiver.transport, transport)
            self.assertFalse(transport.is_closing())
        finally:
            receiver.detach(first)
            receiver.detach(second)
        self.assertIsNone(receiver.transport)
        self.assertTrue(transport.is_closing())

    async def test_active_request_udp_transmission(self):
        loop = asyncio.get_running_loop()
        client = discovery.TuyaDiscovery(hass=object())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.setblocking(False)
            port = sock.getsockname()[1]
            with (
                patch.object(discovery, "DISCOVERY_PORT", port),
                patch.object(discovery, "PROBE_COUNT", 1),
                patch.object(
                    discovery,
                    "_get_broadcast_targets",
                    return_value=[("127.0.0.1", "127.0.0.1")],
                ),
            ):
                await client._active_discovery()
                packet, address = await asyncio.wait_for(
                    loop.sock_recvfrom(sock, 1024), 2
                )
            self.assertEqual(packet, b"request")
            self.assertEqual(address[0], "127.0.0.1")

    async def test_unavailable_active_port_preserves_passive_discovery(self):
        client = discovery.TuyaDiscovery(hass=object())
        fake_receiver = SimpleNamespace(attach=AsyncMock(side_effect=OSError("busy")))
        first = Mock()
        second = Mock()
        loop = asyncio.get_running_loop()
        with (
            patch.object(
                loop,
                "create_datagram_endpoint",
                new=AsyncMock(side_effect=[(first, client), (second, client)]),
            ),
            patch.object(discovery, "_receiver_for_loop", return_value=fake_receiver),
            self.assertLogs(discovery._LOGGER, level="WARNING"),
        ):
            await client.start()
        self.assertEqual(len(client._listeners), 2)
        self.assertIsNone(client._probe_task)
        client.close()
        first.close.assert_called_once()
        second.close.assert_called_once()

    async def test_close_cancels_probe(self):
        client = discovery.TuyaDiscovery(hass=object())
        task = asyncio.create_task(asyncio.sleep(60))
        client._probe_task = task
        client.close()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(client._probe_task)


if __name__ == "__main__":
    unittest.main()
