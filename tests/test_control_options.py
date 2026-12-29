"""Exercise the options schema with Home Assistant's real validators."""

from types import SimpleNamespace

import pytest
import voluptuous as vol

from custom_components.localtuya.config_flow import LocalTuyaOptionsFlowHandler
from custom_components.localtuya.const import CONF_CONTROL_WITHOUT_STATUS as FIELD


async def test_control_product_validation():
    devices = {
        "motor": {"product_key": "curtain"},
        "child": {"product_key": "remote", "node_id": "1"},
        "sleeping": {"product_key": "sensor", "device_sleep_time": 60},
    }
    flow = SimpleNamespace(
        config_entry=SimpleNamespace(data={"devices": devices, FIELD: ["curtain"]}),
        async_show_form=lambda **form: form,
    )
    form = await LocalTuyaOptionsFlowHandler.async_step_control_without_status(flow)
    validate = form["data_schema"]
    assert validate({}) == {FIELD: ["curtain"]}
    assert validate({FIELD: []}) == {FIELD: []}
    for key in ("sensor", "remote"):
        with pytest.raises(vol.Invalid):
            validate({FIELD: [key]})
