"""Tests for the TinyTuya devices.json import parser.

The parser module has no Home Assistant dependencies, so it is loaded
directly from its file path to keep these tests runnable without a full
Home Assistant test environment. All keys below are fake.
"""

import importlib.util
import json
import pathlib

import pytest

_MODULE_PATH = (
    pathlib.Path(__file__).parent.parent
    / "custom_components"
    / "localtuya"
    / "core"
    / "devices_json.py"
)
_spec = importlib.util.spec_from_file_location("devices_json", _MODULE_PATH)
devices_json = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(devices_json)

DevicesJsonError = devices_json.DevicesJsonError
parse_devices_json = devices_json.parse_devices_json
infer_gateways = devices_json.infer_gateways
build_import_payload = devices_json.build_import_payload
merge_cloud_data = devices_json.merge_cloud_data

GATEWAY = {
    "name": "1F Gateway",
    "id": "bfgateway00000000001",
    "key": "gatewaykey000001",
    "category": "wg2",
    "product_name": "Multi-mode Gateway",
    "product_id": "prod-gateway",
    "sub": False,
}
SUB_SWITCH = {
    "name": "Living room scene switch",
    "id": "bfsubswitch000000001",
    "key": "gatewaykey000001",
    "category": "wxkg",
    "product_name": "Zigbee scene switch",
    "product_id": "prod-switch",
    "sub": True,
    "node_id": "a4c1380000000001",
}
ORPHAN_SUB = {
    "name": "Bedroom scene switch",
    "id": "bfsubswitch000000002",
    "key": "othergatewaykey1",
    "category": "wxkg",
    "sub": True,
    "node_id": "a4c1380000000002",
}
WIFI_PLUG = {
    "name": "WiFi plug",
    "id": "bfwifiplug0000000001",
    "key": "plugkey000000001",
    "category": "cz",
    "sub": False,
}


def _dump(entries):
    return json.dumps(entries)


def test_parse_tinytuya_format():
    devices, skipped = parse_devices_json(_dump([GATEWAY, SUB_SWITCH, WIFI_PLUG]))

    assert skipped == 0
    assert [device["id"] for device in devices] == [
        GATEWAY["id"],
        SUB_SWITCH["id"],
        WIFI_PLUG["id"],
    ]
    sub = devices[1]
    assert sub["name"] == "Living room scene switch"
    assert sub["local_key"] == "gatewaykey000001"
    assert sub["node_id"] == "a4c1380000000001"
    assert sub["sub"] is True
    assert sub["category"] == "wxkg"
    assert devices[0]["sub"] is False
    assert devices[0]["node_id"] is None


def test_parse_tolerates_wrappers_and_extra_fields():
    entry = dict(WIFI_PLUG, mac="aa:bb:cc:dd:ee:ff", icon="http://example.invalid")
    devices, skipped = parse_devices_json(_dump({"devices": [entry]}))

    assert skipped == 0
    assert devices[0]["id"] == WIFI_PLUG["id"]


def test_parse_skips_unusable_and_duplicate_entries():
    devices, skipped = parse_devices_json(
        _dump(
            [
                WIFI_PLUG,
                dict(WIFI_PLUG),  # duplicate id
                {"name": "missing key", "id": "bfnokey0000000000001"},
                {"name": "missing id", "key": "somekey000000001"},
                "not a dict",
            ]
        )
    )

    assert [device["id"] for device in devices] == [WIFI_PLUG["id"]]
    assert skipped == 4


def test_parse_rejects_invalid_json_without_leaking_keys():
    with pytest.raises(DevicesJsonError) as err:
        parse_devices_json('[{"id": "x", "key": "supersecretkey01",}]')

    assert "not valid JSON" in str(err.value)
    assert "supersecretkey01" not in str(err.value)


def test_parse_rejects_empty_and_deviceless_content():
    with pytest.raises(DevicesJsonError):
        parse_devices_json("   ")
    with pytest.raises(DevicesJsonError):
        parse_devices_json("[]")
    with pytest.raises(DevicesJsonError):
        parse_devices_json('[{"name": "no id or key"}]')


def test_infer_gateways_by_shared_local_key():
    devices, _ = parse_devices_json(_dump([GATEWAY, SUB_SWITCH, ORPHAN_SUB]))
    inferred = infer_gateways(devices)

    assert inferred[SUB_SWITCH["id"]] == GATEWAY["id"]
    # Gateway not present in the file: cannot infer.
    assert inferred[ORPHAN_SUB["id"]] is None
    # Non-sub devices are not in the mapping.
    assert GATEWAY["id"] not in inferred


def test_infer_gateways_ambiguous_key_is_unknown():
    other_gateway = dict(GATEWAY, id="bfgateway00000000002", name="Other gateway")
    devices, _ = parse_devices_json(_dump([GATEWAY, other_gateway, SUB_SWITCH]))

    assert infer_gateways(devices)[SUB_SWITCH["id"]] is None


def test_build_import_payload():
    devices, _ = parse_devices_json(_dump([GATEWAY, SUB_SWITCH, WIFI_PLUG]))
    discovered, cloud_data = build_import_payload(
        devices,
        selected_ids=[SUB_SWITCH["id"], WIFI_PLUG["id"]],
        host_ips={SUB_SWITCH["id"]: "192.0.2.10", WIFI_PLUG["id"]: "192.0.2.20"},
        gateway_assignments={SUB_SWITCH["id"]: GATEWAY["id"]},
        protocol_version="3.4",
    )

    assert discovered[SUB_SWITCH["id"]] == {
        "ip": "192.0.2.10",
        "gwId": SUB_SWITCH["id"],
        "version": "3.4",
        "productKey": "prod-switch",
        "gateway_id": GATEWAY["id"],
    }
    assert "gateway_id" not in discovered[WIFI_PLUG["id"]]
    assert cloud_data[SUB_SWITCH["id"]]["local_key"] == "gatewaykey000001"
    assert cloud_data[SUB_SWITCH["id"]]["node_id"] == "a4c1380000000001"
    assert cloud_data[SUB_SWITCH["id"]]["category"] == "wxkg"


def test_merge_cloud_data_prefers_existing_cloud():
    imported = {
        "dev1": {"name": "Imported name", "local_key": "importedkey00001",
                 "category": "wxkg", "node_id": "node1"},
        "dev2": {"name": "Only imported", "local_key": "importedkey00002",
                 "category": "cz", "node_id": None},
    }
    existing = {
        "dev1": {"name": "Cloud name", "category": "wxkg",
                 "dps_data": {"1": {"code": "switch_1"}}, "local_key": ""},
    }

    merged = merge_cloud_data(imported, existing)

    assert merged["dev1"]["name"] == "Cloud name"
    assert merged["dev1"]["dps_data"] == {"1": {"code": "switch_1"}}
    # Empty cloud values do not overwrite imported ones.
    assert merged["dev1"]["local_key"] == "importedkey00001"
    assert merged["dev1"]["node_id"] == "node1"
    assert merged["dev2"] == imported["dev2"]
