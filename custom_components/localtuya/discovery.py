"""Discovery module for Tuya devices.

based on tuya-convert.py from tuya-convert:
    https://github.com/ct-Open-Source/tuya-convert/blob/master/scripts/tuya-discovery.py

Maintained by @xZetsubou
"""

import os
import asyncio
import json
import logging
import socket
from hashlib import md5
from ipaddress import IPv4Address, IPv4Interface
from weakref import WeakKeyDictionary
from socket import inet_aton

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from homeassistant.components import network

from .core.pytuya import parser
from .core.pytuya.const import TuyaMessage

_LOGGER = logging.getLogger(__name__)

UDP_KEY = md5(b"yGAdlopoPVldABfn").digest()

PREFIX_55AA_BIN = b"\x00\x00U\xaa"
PREFIX_6699_BIN = b"\x00\x00\x66\x99"
UDP_COMMAND = b"\x00\x00\x00\x00"

DEFAULT_TIMEOUT = 15.0
DISCOVERY_PORT = 7000
REQ_DEVINFO = 0x25
PROBE_COUNT = 3
PROBE_INTERVAL = 5.0

# One unicast receiver per event loop, shared by persistent and temporary scans.
_active_receivers = WeakKeyDictionary()


def decrypt(msg, key):
    def _unpad(data):
        return data[: -ord(data[len(data) - 1 :])]

    cipher = Cipher(algorithms.AES(key), modes.ECB(), default_backend())
    decryptor = cipher.decryptor()
    return _unpad(decryptor.update(msg) + decryptor.finalize()).decode()


def decrypt_udp(message):
    """Decrypt encrypted UDP broadcasts."""
    if message[:4] == PREFIX_55AA_BIN:
        payload = message[20:-8]
        if message[8:12] == UDP_COMMAND:
            return payload
        return decrypt(payload, UDP_KEY)
    if message[:4] == PREFIX_6699_BIN:
        unpacked = parser.unpack_message(message, hmac_key=UDP_KEY, no_retcode=None)
        payload = unpacked.payload.decode()
        # app sometimes has extra bytes at the end
        return payload.rstrip("\x00")
    return decrypt(message, UDP_KEY)


def _broadcast_targets(adapters):
    """Return distinct IPv4 source/broadcast pairs for usable subnets."""
    targets = set()
    for adapter in adapters:
        if not adapter["enabled"]:
            continue
        for address in adapter["ipv4"]:
            try:
                interface = IPv4Interface(
                    f"{address['address']}/{address['network_prefix']}"
                )
            except ValueError:
                continue
            ip = interface.ip
            if (
                ip.is_loopback
                or ip.is_unspecified
                or ip.is_multicast
                or ip == interface.network.broadcast_address
                or interface.network.prefixlen >= 31
            ):
                continue
            targets.add((str(ip), str(interface.network.broadcast_address)))
    return sorted(targets)


async def _get_broadcast_targets(hass):
    """Use the user's enabled Home Assistant network adapters."""
    return _broadcast_targets(await network.async_get_adapters(hass))


def _discovery_packet(source):
    """Encode a v3.5 discovery request using the existing Tuya packet codec."""
    payload = json.dumps({"from": "app", "ip": source}).encode()
    message = TuyaMessage(
        seqno=0,
        cmd=REQ_DEVINFO,
        retcode=None,
        payload=payload,
        crc=0,
        crc_good=True,
        prefix=0x6699,
        iv=os.urandom(12),
    )
    return parser.pack_message(message, hmac_key=UDP_KEY)


class _ActiveReceiver(asyncio.DatagramProtocol):
    """Distribute unicast discovery replies to all active discovery sessions."""

    def __init__(self):
        self.clients = set()
        self.transport = None
        self.lock = asyncio.Lock()

    async def attach(self, client):
        """Start the shared socket, or join the already running receiver."""
        async with self.lock:
            if self.transport is None:
                # Let any previously closed transport release its socket.
                await asyncio.sleep(0)
                loop = asyncio.get_running_loop()
                self.transport, _ = await loop.create_datagram_endpoint(
                    lambda: self,
                    local_addr=("0.0.0.0", DISCOVERY_PORT),
                    family=socket.AF_INET,
                )
            self.clients.add(client)

    def detach(self, client):
        """Release the socket when the last discovery session closes."""
        self.clients.discard(client)
        if not self.clients and self.transport is not None:
            self.transport.close()
            self.transport = None

    def datagram_received(self, data, addr):
        """Fan out each response rather than load-balancing unicast packets."""
        for client in tuple(self.clients):
            client.datagram_received(data, addr)


def _receiver_for_loop(loop):
    receiver = _active_receivers.get(loop)
    if receiver is None:
        receiver = _ActiveReceiver()
        _active_receivers[loop] = receiver
    return receiver


class TuyaDiscovery(asyncio.DatagramProtocol):
    """Datagram handler listening for Tuya broadcast messages."""

    def __init__(self, callback=None, *, hass=None):
        """Initialize a new BaseDiscovery."""
        self.devices = {}
        self._listeners = []
        self._callback = callback
        self._hass = hass
        self._active_receiver = None
        self._probe_task = None

    async def start(self):
        """Start discovery by listening to broadcasts."""
        loop = asyncio.get_running_loop()
        op_reuse_port = {"reuse_port": True} if os.name != "nt" else {}
        listener = loop.create_datagram_endpoint(
            lambda: self, local_addr=("0.0.0.0", 6666), **op_reuse_port
        )
        encrypted_listener = loop.create_datagram_endpoint(
            lambda: self, local_addr=("0.0.0.0", 6667), **op_reuse_port
        )
        self._listeners = await asyncio.gather(listener, encrypted_listener)
        _LOGGER.debug("Listening to broadcasts on UDP ports 6666, 6667")
        # Preserve passive discovery when no HA context is supplied.
        if self._hass is None:
            return

        receiver = _receiver_for_loop(loop)
        try:
            await receiver.attach(self)
        except OSError as ex:
            # Existing passive discovery remains usable if UDP 7000 is occupied.
            _LOGGER.warning("Cannot listen for Tuya discovery on UDP 7000: %s", ex)
        else:
            self._active_receiver = receiver
            self._probe_task = asyncio.create_task(self._active_discovery())
            _LOGGER.debug("Listening for active discovery replies on UDP 7000")

    async def _active_discovery(self):
        """Send bounded, encrypted discovery requests on each IPv4 subnet."""
        loop = asyncio.get_running_loop()
        try:
            targets = await _get_broadcast_targets(self._hass)
        except Exception as ex:  # preserve passive discovery
            _LOGGER.warning("Cannot enumerate interfaces for active discovery: %s", ex)
            return

        if not targets:
            _LOGGER.debug("No usable IPv4 interfaces for active discovery")
            return

        for attempt in range(PROBE_COUNT):
            for source, broadcast in targets:
                try:
                    packet = _discovery_packet(source)
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        sock.bind((source, 0))
                        sock.setblocking(False)
                        await loop.sock_sendto(
                            sock, packet, (broadcast, DISCOVERY_PORT)
                        )
                    _LOGGER.debug(
                        "Sent active discovery request %s/%s from %s to %s:%s",
                        attempt + 1,
                        PROBE_COUNT,
                        source,
                        broadcast,
                        DISCOVERY_PORT,
                    )
                except (OSError, ValueError, TypeError) as ex:
                    _LOGGER.debug("Active discovery failed on %s: %s", source, ex)
            if attempt + 1 < PROBE_COUNT:
                await asyncio.sleep(PROBE_INTERVAL)

    def close(self):
        """Stop discovery."""
        if self._probe_task is not None:
            self._probe_task.cancel()
            self._probe_task = None
        if self._active_receiver is not None:
            self._active_receiver.detach(self)
            self._active_receiver = None
        self._callback = None
        for transport, _ in self._listeners:
            transport.close()

    def datagram_received(self, data, addr):
        """Handle received broadcast message."""
        try:
            try:
                data = decrypt_udp(data)
            except Exception as ex:  # pylint: disable=broad-except
                data = data.decode()
            decoded = json.loads(data)
            self.device_found(decoded)
        except (json.JSONDecodeError, Exception) as ex:
            # _LOGGER.debug("Bordcast from app from ip: %s", addr[0])
            _LOGGER.debug(
                "Failed to decode broadcast from %r: %r [%s]", addr[0], data, ex
            )

    def device_found(self, device):
        """Discover a new device."""
        if not isinstance(device, dict):
            return
        gwid, ip = device.get("gwId"), device.get("ip")
        if not isinstance(gwid, str) or not gwid or not isinstance(ip, str):
            return
        try:
            IPv4Address(ip)
        except ValueError:
            return
        # If device found but the ip changed.
        if gwid in self.devices and (self.devices[gwid].get("ip") != ip):
            self.devices.pop(gwid)

        if gwid not in self.devices:
            self.devices[gwid] = device
            # Sort devices by ip.
            sort_devices = sorted(
                self.devices.items(), key=lambda i: inet_aton(i[1].get("ip", "0"))
            )
            self.devices = dict(sort_devices)

            _LOGGER.debug("Discovered device: %s", device)
        if self._callback:
            self._callback(device)


async def discover(hass=None):
    """Discover and return devices on local network."""
    discovery = TuyaDiscovery(hass=hass)
    try:
        await discovery.start()
        await asyncio.sleep(DEFAULT_TIMEOUT)
    finally:
        discovery.close()
    return discovery.devices
