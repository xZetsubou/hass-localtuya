"""Offline regression tests. Run python3 tests/test_control_without_status.py."""

import asyncio
import json
import os
from pathlib import Path
import socket
import struct
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


def load_integration():
    """Load the real modules without starting Home Assistant or discovery."""
    def module(name, **attrs):
        mod = sys.modules[name] = ModuleType(name)
        vars(mod).update(attrs)
        if "." in name:
            parent, _, child = name.rpartition(".")
            setattr(sys.modules[parent], child, mod)
        return mod

    class RestoreEntity:
        entity_id = "cover.test"
        async_on_remove = Mock()
        async_added_to_hass = AsyncMock()
        async_get_last_state = AsyncMock(return_value=SimpleNamespace(
            state="closed", attributes={}
        ))

    class Flow:
        def __init_subclass__(cls, **kwargs):
            pass

        def async_show_form(self, **kwargs):
            return kwargs

        async_show_menu = async_create_entry = async_show_form

    def send(hass, signal, value):
        if signal in hass.handlers:
            hass.handlers[signal](value)

    def connect(hass, signal, handler):
        hass.handlers[signal] = handler
        return lambda: hass.handlers.pop(signal)

    module("homeassistant", exceptions=SimpleNamespace(HomeAssistantError=Exception))
    module("homeassistant.exceptions", HomeAssistantError=Exception)
    module("homeassistant.const", Platform=Mock(), EntityCategory=Mock(),
           __getattr__=lambda name: name.removeprefix("CONF_").lower())
    module("homeassistant.core", callback=lambda f: f, __getattr__=Mock())
    module("homeassistant.config_entries", ConfigEntry=dict, OptionsFlow=Flow, ConfigFlow=Flow)
    module("homeassistant.components")
    module("homeassistant.components.cover", CoverEntity=type("Cover", (), {}),
           ATTR_POSITION="position", __getattr__=Mock())
    module("homeassistant.helpers")
    module("homeassistant.helpers.dispatcher", async_dispatcher_connect=connect,
           async_dispatcher_send=send, dispatcher_send=send)
    module("homeassistant.helpers.restore_state", RestoreEntity=RestoreEntity)
    for name in ("event", "device_registry", "entity_platform", "entity_registry", "selector"):
        module("homeassistant.helpers." + name, __getattr__=Mock())
    module("homeassistant.helpers.config_validation", string=str, multi_select=dict)
    module("voluptuous", Schema=dict, Optional=lambda key, default=None: (key, tuple(default or []))
           if isinstance(default, list) else key, Required=lambda key, **kw: key, Any=Mock())
    root = Path(__file__).resolve().parents[1] / "custom_components" / "localtuya"
    module("integration", __path__=[str(root)])
    import integration.core
    module("integration.core.cloud_api", TUYA_ENDPOINTS={}, TuyaCloudApi=Mock())
    module("integration.core.helpers", __getattr__=Mock())
    module("integration.discovery", discover=Mock())
    from integration import coordinator, cover, config_flow
    from integration.core import pytuya
    return coordinator, cover, config_flow, pytuya


# Keep cipher classes loaded when the temporary HA modules are removed.
import cryptography.hazmat.primitives.ciphers

with patch.dict(sys.modules):
    coordinator, cover, flow, protocol = load_integration()

FIELD = "control_without_status"
# Exact error payload sent by the motor.
QUERY_ERROR = b"data unvalid"  # codespell:ignore


class MotorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # tests.init replaces both functions globally. The motor needs real I/O.
        self.enterContext(patch.object(asyncio, "create_task", asyncio.tasks.create_task))
        self.enterContext(
            patch.object(asyncio, "get_running_loop", asyncio.events.get_running_loop)
        )

    async def asyncSetUp(self):
        self.commands = []
        self.controls = []
        self.reply = QUERY_ERROR
        self.heartbeat = True
        self.connections = 0
        key = os.urandom(8).hex()
        self.cipher = protocol.AESCipher(key.encode())
        loopback = socket.inet_ntoa(struct.pack("!I", socket.INADDR_LOOPBACK))
        server = await asyncio.start_server(self.motor, loopback, 0)
        self.addCleanup(server.close)
        host, port = server.sockets[0].getsockname()
        self.enterContext(patch.object(coordinator, "pytuya_connect",
                                       lambda *args: protocol.connect(*args, port=port)))
        self.enterContext(patch.object(protocol, "HEARTBEAT_INTERVAL", 0.15))
        self.enterContext(patch.object(protocol.MessageDispatcher.wait_for, "__defaults__", (0.12,)))
        self.config = dict(device_id="test", host=host, protocol_version="3.3",
                           local_key=key, product_key="motor", manual_dps_strings="0",
                           friendly_name="Test", entities=[dict(
                               id="1", positioning_mode="position", current_position_dp="3",
                               set_position_dp="2", restore_on_reconnect=True,
                           )])
        self.entry = SimpleNamespace(entry_id="test", data={FIELD: ["motor"]})
        self.hass = SimpleNamespace(data={"localtuya": {"test": None}}, handlers={},
                                    bus=Mock(async_listeners=lambda: []))

    async def motor(self, reader, writer):
        self.connections += 1

        def reply(cmd, body=b"", code=0, sequence=None):
            data = struct.pack(">I", code)
            if body:
                data += self.cipher.encrypt(body, False)
            msg = protocol.parser.TuyaMessage(
                seq if sequence is None else sequence, cmd, code, data, 0
            )
            writer.write(protocol.parser.pack_message(msg))

        try:
            while True:
                header = await reader.readexactly(16)
                _, seq, cmd, length = struct.unpack(">4I", header)
                packet = header + await reader.readexactly(length)
                self.commands.append(cmd)
                if cmd == 10:
                    if hasattr(self, "push_sequence"):
                        reply(8, b'{"dps":{"1":"open","3":30}}', sequence=self.push_sequence)
                    reply(cmd, self.reply, int(self.reply == QUERY_ERROR))
                elif cmd == 13 and getattr(self, "reject_retry", False):
                    reply(cmd, QUERY_ERROR, 1)
                elif cmd == 9 and self.heartbeat:
                    reply(cmd)
                elif cmd == 7:
                    message = protocol.parser.unpack_message(packet, no_retcode=True)
                    data = json.loads(self.cipher.decrypt(message.payload[15:], False))
                    self.controls.append(data["dps"])
                    reply(cmd)
                    if data["dps"].get("1") == "open":
                        reply(8, b'{"dps":{"1":"open","3":40}}')
                        self.reply = b'{"dps":{"1":"stop","3":100}}'
                        reply(8, self.reply)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def connect(self, pending=False):
        self.device = coordinator.TuyaDevice(self.hass, self.entry, self.config)
        self.addAsyncCleanup(self.device.close)
        dp_id = self.config["entities"][0]["id"]
        self.cover = cover.LocalTuyaCover(self.device, self.config, dp_id)
        self.device.add_entities([self.cover])
        self.writes = []
        self.cover.schedule_update_ha_state = lambda: self.writes.append(
            (self.cover.available, self.cover.current_cover_position)
        )
        await self.cover.async_added_to_hass()
        self.cover._last_state = "close"
        if pending:
            self.device._pending_status["2"] = 90
        await self.device.async_connect()

    async def wait_until(self, condition):
        async with asyncio.timeout(3):
            while not condition():
                await asyncio.sleep(0.01)

    async def test_open_after_silent_query(self):
        with self.assertLogs(coordinator.__name__, "WARNING") as warnings:
            await self.connect(pending=True)
        self.assertEqual(self.commands, [10, 13])
        self.assertEqual(self.writes, [(True, None)])
        self.assertIn("Allowing control", str(warnings.output))
        self.assertIsNone(self.cover.is_closed)
        self.assertEqual(self.cover._status, {})
        await self.wait_until(lambda: 9 in self.commands)
        self.assertEqual(self.controls, [])
        await self.cover.async_open_cover()
        await self.wait_until(lambda: (True, 100) in self.writes)
        self.assertIn((True, 40), self.writes)
        self.assertEqual(self.controls, [{"1": "open"}])
        self.assertTrue(self.device.connected)

    async def test_both_queries_rejected(self):
        self.reject_retry = True
        await self.connect(pending=True)
        self.assertEqual(self.commands[:2], [10, 13])
        self.assertTrue(self.device.control_without_status)
        self.assertEqual(self.controls, [])
        await self.cover.async_open_cover()
        await self.wait_until(lambda: (True, 100) in self.writes)
        self.assertEqual(self.controls, [{"1": "open"}])
        self.assertFalse(self.device.control_without_status)

    async def test_null_is_not_a_query_rejection(self):
        self.reply = b"null"
        with self.assertLogs(coordinator.__name__, "ERROR"):
            await self.connect()
        self.assertFalse(self.device.control_without_status)
        self.assertFalse(self.controls)

    async def test_controls_without_position(self):
        await self.connect()
        await self.cover.async_stop_cover()
        before = len(self.writes)
        await self.cover.async_set_cover_position(position=65)
        self.assertGreater(len(self.writes), before)
        await self.cover.async_close_cover()
        self.assertEqual(self.controls, [{"1": "stop"}, {"2": 65}, {"1": "close"}])
        self.assertTrue(self.device.connected)
        self.assertIsNone(self.cover.current_cover_position)

    async def test_unselected_retries(self):
        self.entry.data.clear()
        await self.connect()
        await self.wait_until(lambda: self.connections >= 2)
        self.assertEqual(self.commands[:2], [10, 13])
        self.assertEqual(self.writes, [])

    async def test_press_during_handshake_sent_once(self):
        connecting = asyncio.create_task(self.connect())
        await self.wait_until(lambda: 13 in self.commands)
        await self.cover.async_open_cover()
        await connecting
        await self.wait_until(lambda: self.commands.count(9) >= 2)
        self.assertEqual(self.controls, [{"1": "open"}])

    async def test_excluded_devices(self):
        for config, fake in ((dict(self.config, node_id="child"), False),
                             (dict(self.config, device_sleep_time=60), False),
                             (self.config, True)):
            device = coordinator.TuyaDevice(self.hass, self.entry, config, fake)
            self.assertFalse(device.allow_control_without_status)

    async def test_partial_inverted_and_timed_position(self):
        self.config["entities"][0]["position_inverted"] = True
        await self.connect()
        self.device.status_updated({"1": "stop"})
        self.assertIsNone(self.cover.current_cover_position)
        self.cover._config["positioning_mode"] = "timed"
        with self.assertRaisesRegex(cover.HomeAssistantError, "unknown"):
            await self.cover.async_set_cover_position(position=30)
        self.assertEqual(self.controls, [])
        self.device.status_updated({"3": 21})
        self.assertEqual(self.cover.current_cover_position, 79)

    async def test_healthy_selected_restores_without_stale_command(self):
        self.reply = b'{"dps":{"1":"stop","3":23}}'
        await self.connect(pending=True)
        self.assertEqual(self.writes, [(True, 23)])
        self.assertEqual(self.controls, [{"1": "stop"}])

    async def test_empty_status(self):
        self.reply = b'{"dps":{}}'
        await self.connect(pending=True)
        self.assertEqual(self.commands, [10])
        self.assertEqual(self.writes, [(True, None)])

    async def check_push_before_empty_query(self, sequence):
        self.push_sequence = sequence
        self.reply = b'{"dps":{}}'
        await self.connect()
        self.assertEqual(self.controls, [])
        self.assertTrue(self.device.control_without_status)
        self.assertEqual(self.cover.current_cover_position, 30)

    async def test_push_before_empty_query_does_not_restore(self):
        await self.check_push_before_empty_query(0)

    async def test_push_matching_query_sequence_does_not_restore(self):
        await self.check_push_before_empty_query(None)

    async def test_late_command_format(self):
        self.config["entities"][0]["commands_set"] = "fz_zz_stop"
        await self.connect()
        self.device.status_updated({"3": 25})
        self.device.status_updated({"1": "STOP"})
        await self.cover.async_open_cover()
        self.assertEqual(self.controls, [{"1": "FZ"}])

    async def test_first_stop_keeps_stored_timed_position(self):
        self.config["entities"][0].update(positioning_mode="timed", span_time=25)
        await self.connect()
        self.cover.status_restored(SimpleNamespace(attributes={"current_position": 30}))
        self.cover._timer_start -= 20
        self.device.status_updated({"1": "stop"})
        self.assertEqual(self.cover.current_cover_position, 30)

    async def test_timed_position_needs_full_reported_travel(self):
        entity = self.config["entities"][0]
        entity.update(positioning_mode="timed", span_time=25)
        del entity["current_position_dp"]
        await self.connect()
        self.device.status_updated({"1": "close"})
        self.cover._timer_start -= 5
        self.device.status_updated({"1": "stop"})
        self.assertIsNone(self.cover.current_cover_position)
        self.device.status_updated({"1": "open"})
        self.cover._timer_start -= 26
        self.device.status_updated({"1": "stop"})
        self.assertEqual(self.cover.current_cover_position, 100)

    async def test_missing_position_without_opt_in(self):
        self.entry.data.clear()
        self.reply = b'{"dps":{"1":"stop"}}'
        await self.connect()
        self.assertIsNone(self.cover.current_cover_position)
        self.assertIsNot(self.cover.is_closed, True)

    async def test_healthy_partial_status(self):
        self.reply = b'{"dps":{"1":"stop"}}'
        self.config["entities"][0]["position_inverted"] = True
        await self.connect()
        self.assertIsNone(self.cover.current_cover_position)
        self.device.status_updated({"3": 20})
        self.assertEqual(self.cover.current_cover_position, 80)

    async def test_uppercase_before_first_status(self):
        self.config["entities"][0].update(id="102", commands_set="fz_zz_stop",
                                          current_position_dp="101")
        self.config["dps_strings"] = ["102 ( code: control , value: STOP )"]
        await self.connect()
        await self.cover.async_open_cover()
        await self.cover.async_stop_cover()
        await self.cover.async_close_cover()
        self.assertEqual(self.controls, [{"102": "FZ"}, {"102": "STOP"}, {"102": "ZZ"}])

    async def test_explicit_uppercase_without_history(self):
        self.config["entities"][0]["commands_set"] = "ZZ_FZ_STOP"
        await self.connect()
        await self.cover.async_open_cover()
        self.assertEqual(self.controls, [{"1": "ZZ"}])

    async def test_saved_format_does_not_restore_movement(self):
        self.config["entities"][0]["commands_set"] = "fz_zz_stop"
        stored = SimpleNamespace(attributes={"raw_state": "FZ"})
        with patch.object(cover.LocalTuyaCover, "async_get_last_state",
                          AsyncMock(return_value=stored)):
            await self.connect()
        self.assertEqual(self.controls, [])
        await self.cover.async_open_cover()
        self.assertEqual(self.controls, [{"1": "FZ"}])

    async def test_boolean_before_first_status(self):
        self.config["dps_strings"] = ["1 ( value: False )"]
        await self.connect()
        await self.cover.async_open_cover()
        self.assertIs(self.controls[0]["1"], True)

    async def test_malformed_reply_does_not_enable_control(self):
        self.reply = b"not json"
        with self.assertLogs(coordinator.__name__, "ERROR"):
            await self.connect()
        self.assertFalse(self.device.control_without_status)
        self.assertFalse(self.writes)
        self.assertFalse(self.controls)

    async def test_disconnect_clears_fallback(self):
        await self.connect()
        self.assertTrue(self.device.control_without_status)
        await self.device.close()
        self.assertFalse(self.device.control_without_status)

    async def test_decode_error_aborts(self):
        error = AsyncMock(side_effect=coordinator.DecodeError("bad key"))
        with patch.object(protocol.TuyaProtocol, "status", error), \
                self.assertLogs(coordinator.__name__, "ERROR") as errors:
            await self.connect()
        self.assertIn("DecodeError", str(errors.output))
        self.assertFalse(self.writes)
        self.assertFalse(self.controls)

    async def test_heartbeat_timeout_reconnects_without_replay(self):
        self.heartbeat = False
        with self.assertLogs(coordinator.__name__, "WARNING") as warnings:
            await self.connect()
            await self.cover.async_stop_cover()
            await self.wait_until(lambda: self.connections > 1)
            self.heartbeat = True
            await self.wait_until(lambda: len(self.writes) > 1 and not self.device.is_connecting)
        self.assertEqual(str(warnings.output).count("Allowing control"), 2)
        await self.wait_until(lambda: self.commands.count(9) >= 3)
        self.assertTrue(self.device.connected)
        self.assertEqual(self.controls, [{"1": "stop"}])


class OptionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_select_and_clear(self):
        devices = [
            {"product_key": "a", "model": "Curtain"},
            {"product_key": "a", "model": ""},
            {"product_key": "b", "model": "Curtain"},
            {"product_key": "a", "device_sleep_time": 60},
            {"product_key": "d", "node_id": "child"},
            {"product_key": "c"}, {"model": "Unknown"},
        ]
        entry = SimpleNamespace(entry_id="test", title="Test",
                                data={"devices": dict(enumerate(devices)), FIELD: ["a", "gone"]})
        options = flow.LocalTuyaOptionsFlowHandler(entry)
        options.config_entry = entry
        options.hass = Mock()
        update = options.hass.config_entries.async_update_entry
        self.assertIn(FIELD, (await options.async_step_init())["menu_options"])
        step = options.async_step_control_without_status
        schema = (await step())["data_schema"]
        self.assertEqual(schema[(FIELD, ("a",))], {
            "a": "Curtain [a] (2 devices)", "b": "Curtain [b] (1 device)", "c": "c (1 device)"
        })
        for selection in ({FIELD: ["b"]}, {FIELD: []}, {}):
            await step(selection)
            self.assertEqual(update.call_args.kwargs["data"][FIELD], selection.get(FIELD, []))


    async def test_no_eligible_products(self):
        entry = SimpleNamespace(entry_id="test", data={"devices": {"a": {"node_id": "child", "product_key": "b"}}})
        options = flow.LocalTuyaOptionsFlowHandler(entry)
        options.config_entry = entry
        self.assertNotIn(FIELD, (await options.async_step_init())["menu_options"])


if __name__ == "__main__":
    unittest.main()
