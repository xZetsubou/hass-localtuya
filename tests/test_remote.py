"""Test for localtuya."""

from unittest.mock import patch

from homeassistant.helpers.restore_state import RestoreEntity

from . import *
from custom_components.localtuya.remote import (
    LocalTuyaRemote,
    DOMAIN as PLATFORM_DOMAIN,
)

STATE_ON = "activated"
CONFIG = {
    DEVICE_NAME: {
        **DEVICE_CONFIG,
        "entities": [
            {
                "entity_category": "None",
                "friendly_name": f"{PLATFORM_DOMAIN} 1",
                "icon": "",
                "id": "1",
                "platform": PLATFORM_DOMAIN,
                "restore_on_reconnect": False,
            }
        ],
    }
}

DPS_STATUS = {
    "201": "",
    "202": "",
}


async def test_lock():
    device = await init(CONFIG, PLATFORM_DOMAIN, LocalTuyaRemote)
    entities: list[LocalTuyaRemote] = get_entites(device)

    assert len(entities) > 0
    entity_1, *_ = entities
    assert type(entity_1) is LocalTuyaRemote

    # device.status_updated(DPS_STATUS)


async def test_available_again_after_reconnect_without_dps():
    """A remote with no datapoints writes its state again when reconnected."""
    device = await init(CONFIG, PLATFORM_DOMAIN, LocalTuyaRemote)
    entity_1, *_ = get_entites(device)

    handlers = []
    with (
        patch.object(RestoreEntity, "async_added_to_hass", AsyncMock()),
        patch.object(entity_1, "async_get_last_state", AsyncMock(return_value=None)),
        patch.object(entity, "async_dispatcher_send"),
        patch.object(
            entity,
            "async_dispatcher_connect",
            lambda hass, signal, target: handlers.append(target),
        ),
    ):
        await entity_1.async_added_to_hass()
    update_handler, *_ = handlers

    entity_1.schedule_update_ha_state = Mock()
    device._interface = None
    update_handler(None)
    assert not entity_1.available
    entity_1.schedule_update_ha_state.reset_mock()

    device._interface = Mock(is_connected=True)
    update_handler({})
    assert entity_1.available
    entity_1.schedule_update_ha_state.assert_called_once()
