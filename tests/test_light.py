"""Test for localtuya."""

from . import *
from custom_components.localtuya.light import (
    LocalTuyaLight,
    DOMAIN as PLATFORM_DOMAIN,
    ColorMode,
)

CONFIG = {
    DEVICE_NAME: {
        **DEVICE_CONFIG,
        "entities": [
            {
                "id": "20",
                "color_mode": "21",
                "brightness": "22",
                "color_temp": "23",
                "color": "24",
                "scene": "25",
                "brightness_lower": 0,
                "brightness_upper": 1000,
                "color_temp_min_kelvin": 2700,
                "color_temp_max_kelvin": 6500,
                "color_temp_reverse": False,
                "music_mode": True,
                "friendly_name": None,
                "icon": "",
                "entity_category": "None",
                "platform": "light",
            }
        ],
    }
}

DPS_STATUS = {
    "20": True,
    "21": "white",
    "22": 600,
    "23": 1000,
    "24": "000403e8000c",
    "25": "010e0d000084000003e800000000",
}
ENC_COLOR = "0319090087db1c"
BLE_COLOR = "0319090087db1c"


async def test_light():
    device = await init(CONFIG, PLATFORM_DOMAIN, LocalTuyaLight)
    entities: list[LocalTuyaLight] = get_entites(device)

    assert len(entities) > 0
    entity_1, *_ = entities
    assert type(entity_1) is LocalTuyaLight

    status = DPS_STATUS.copy()
    device.status_updated(status)

    assert entity_1.state == "on"
    assert entity_1.brightness is not None
    assert entity_1.is_white_mode
    assert entity_1.color_temp_kelvin is not None

    device.status_updated({"22": 1000})
    assert entity_1.brightness == 255
    device.status_updated({"22": 0})
    assert entity_1.brightness == 0

    device.status_updated({"21": "colour"})
    assert entity_1.hs_color is not None

    device.status_updated({"24": ENC_COLOR})
    sat, brightness = entity_1.hs_color
    assert sat < 360 and brightness <= 100

    device.status_updated({"21": "music"})
    assert entity_1.is_music_mode

    device.status_updated({"21": "scene"})
    assert entity_1.effect is not None
    assert entity_1.is_scene_mode

    # Bluetooth
    # device.status_updated({"21": "colour", "24": "AHhkZA==", "25": ""})


async def test_manual_color_light_effect_modes(monkeypatch):
    """Report the active effect separately from the stored manual HSV."""
    config = {
        DEVICE_NAME: {
            **DEVICE_CONFIG,
            "entities": [
                {
                    "id": "20",
                    "platform": "light",
                    "color": "24",
                    "color_mode": "51",
                    "color_mode_set": "1",
                    "music_mode": True,
                    "brightness_lower": 29,
                }
            ],
        }
    }
    device = await init(config, PLATFORM_DOMAIN, LocalTuyaLight)
    (projector,) = get_entites(device)
    set_dps = AsyncMock()
    monkeypatch.setattr(device, "set_dps", set_dps)

    device.status_updated({"20": True, "24": "007803e803e8", "51": "manual"})
    assert projector.supported_color_modes == {ColorMode.HS}
    assert projector.color_mode is ColorMode.HS
    assert projector.brightness == 255
    assert projector.effect is None
    assert projector.effect_list == ["Mode Scene", "Music"]

    await projector.async_turn_on(effect="Mode Scene")
    set_dps.assert_awaited_once_with({"51": "scene"})
    device.status_updated({"51": "scene"})
    assert projector.effect == "Mode Scene"
    assert projector.color_mode is ColorMode.ONOFF
    assert projector.brightness is None

    set_dps.reset_mock()
    await projector.async_turn_on(effect="Music", brightness=128)
    set_dps.assert_awaited_once_with({"51": "music"})
    device.status_updated({"51": "music"})
    assert projector.effect == "Music"
    assert projector.color_mode is ColorMode.ONOFF
    assert projector.brightness is None

    device.status_updated({"51": "scene"})
    set_dps.reset_mock()
    await projector.async_turn_on(brightness=128)
    set_dps.assert_awaited_once_with({"24": "007803e80204", "51": "manual"})
    device.status_updated({"24": "007803e80204", "51": "manual"})
    assert projector.color_mode is ColorMode.HS
    assert projector.brightness == 128
