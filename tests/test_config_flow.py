"""Config flow tests for Wahoo WFTNP."""

from __future__ import annotations

from ipaddress import ip_address
from unittest.mock import patch

import pytest

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wahoo_wftnp.const import (
    CONF_HOST,
    CONF_HOSTNAME,
    CONF_NAME,
    CONF_PORT,
    DOMAIN,
)

pytestmark = pytest.mark.asyncio

SERVICE_NAME = "KICKR CORE 4337._wahoo-fitness-tnp._tcp.local."
HOSTNAME = "KICKR-CORE-4337.local."
IP = "192.168.1.10"


def _discovery(ip: str = IP) -> ZeroconfServiceInfo:
    return ZeroconfServiceInfo(
        ip_address=ip_address(ip),
        ip_addresses=[ip_address(ip)],
        hostname=HOSTNAME,
        name=SERVICE_NAME,
        port=36866,
        type="_wahoo-fitness-tnp._tcp.local.",
        properties={},
    )


@pytest.fixture(autouse=True)
def _no_setup():
    with patch("custom_components.wahoo_wftnp.async_setup_entry", return_value=True):
        yield


async def _start_zeroconf(hass: HomeAssistant, ip: str = IP):
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_discovery(ip),
    )


async def test_zeroconf_asks_for_confirmation_and_name(hass: HomeAssistant) -> None:
    result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Büro Trainer"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Büro Trainer"
    assert result["result"].unique_id == SERVICE_NAME
    assert result["data"] == {
        "sensor_connection": "tcp",
        "control_connection": "tcp",
        CONF_NAME: "Büro Trainer",
        CONF_HOST: IP,
        CONF_HOSTNAME: HOSTNAME,
        CONF_PORT: 36866,
    }


async def test_zeroconf_default_name_strips_service_type(hass: HomeAssistant) -> None:
    result = await _start_zeroconf(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["title"] == "KICKR CORE 4337"


@pytest.mark.parametrize("legacy_host", [IP, "kickr-core-4337.local"])
async def test_zeroconf_adopts_legacy_host_based_entry(
    hass: HomeAssistant, legacy_host: str
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=legacy_host,
        data={CONF_NAME: "Trainer", CONF_HOST: legacy_host, CONF_PORT: 36866},
    )
    entry.add_to_hass(hass)

    result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id == SERVICE_NAME
    assert entry.data[CONF_HOST] == IP
    assert entry.data[CONF_HOSTNAME] == HOSTNAME


async def test_zeroconf_updates_host_of_configured_entry(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SERVICE_NAME,
        data={CONF_NAME: "Trainer", CONF_HOST: IP, CONF_PORT: 36866},
    )
    entry.add_to_hass(hass)

    result = await _start_zeroconf(hass, ip="192.168.1.20")

    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_HOST] == "192.168.1.20"
    assert entry.data[CONF_HOSTNAME] == HOSTNAME


async def test_manual_setup_aborts_when_host_already_configured(
    hass: HomeAssistant,
) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=SERVICE_NAME,
        data={CONF_NAME: "Trainer", CONF_HOST: "KICKR-CORE-4337.local", CONF_PORT: 1},
    ).add_to_hass(hass)

    with patch(
        "custom_components.wahoo_wftnp.config_flow.WFTNPClient.discover",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"sensor_connection": "tcp", "control_connection": "tcp"}
        )
    assert result["step_id"] == "manual"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "kickr-core-4337.local", CONF_PORT: 36866}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    "unique_id",
    [None, "192.168.1.99", "KICKR CORE 9999._wahoo-fitness-tnp._tcp.local."],
)
async def test_zeroconf_does_not_replace_non_legacy_identity(
    hass: HomeAssistant, unique_id: str | None
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        data={CONF_NAME: "Other trainer", CONF_HOST: IP, CONF_PORT: 36866},
    )
    entry.add_to_hass(hass)

    result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.FORM
    assert entry.unique_id == unique_id


async def test_zeroconf_does_not_adopt_ignored_entry(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id=IP,
        data={CONF_HOST: IP},
    )
    entry.add_to_hass(hass)

    result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.FORM
    assert entry.unique_id == IP


async def test_zeroconf_preserves_legacy_entry_when_stable_identity_exists(
    hass: HomeAssistant,
) -> None:
    current = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SERVICE_NAME,
        data={CONF_NAME: "Trainer", CONF_HOST: IP, CONF_PORT: 36866},
    )
    current.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOSTNAME,
        data={CONF_NAME: "Legacy trainer", CONF_HOST: HOSTNAME, CONF_PORT: 36866},
    )
    legacy.add_to_hass(hass)

    result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert current.unique_id == SERVICE_NAME
    assert legacy.unique_id == HOSTNAME


async def test_zeroconf_aborts_ambiguous_legacy_matches(hass: HomeAssistant) -> None:
    entries = []
    for host in (IP, HOSTNAME):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=host,
            data={CONF_NAME: "Trainer", CONF_HOST: host, CONF_PORT: 36866},
        )
        entry.add_to_hass(hass)
        entries.append(entry)

    result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert [entry.unique_id for entry in entries] == [IP, HOSTNAME]
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


async def test_legacy_migration_updates_endpoint_and_reloads_loaded_entry(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOSTNAME,
        data={CONF_NAME: "My trainer", CONF_HOST: HOSTNAME, CONF_PORT: 1},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload_entry:
        result = await _start_zeroconf(hass)

    assert result["type"] is FlowResultType.ABORT
    assert entry.unique_id == SERVICE_NAME
    assert entry.data == {
        CONF_NAME: "My trainer",
        CONF_HOST: IP,
        CONF_HOSTNAME: HOSTNAME,
        CONF_PORT: 36866,
    }
    reload_entry.assert_called_once_with(entry.entry_id)


@pytest.mark.parametrize("manual_host", ["192.168.1.20", "kickr-core-4337.local"])
async def test_manual_setup_aborts_after_legacy_entry_is_rediscovered(
    hass: HomeAssistant, manual_host: str
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOSTNAME,
        data={CONF_NAME: "Trainer", CONF_HOST: HOSTNAME, CONF_PORT: 36866},
    )
    entry.add_to_hass(hass)
    await _start_zeroconf(hass)
    await _start_zeroconf(hass, ip="192.168.1.20")
    assert entry.data[CONF_HOST] == "192.168.1.20"

    with patch(
        "custom_components.wahoo_wftnp.config_flow.WFTNPClient.discover",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"sensor_connection": "tcp", "control_connection": "tcp"}
        )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: manual_host, CONF_PORT: 36866}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.parametrize("manual_host", [IP, "kickr-core-4337.local"])
async def test_zeroconf_confirmation_rechecks_for_manual_entry(
    hass: HomeAssistant, manual_host: str
) -> None:
    discovery = await _start_zeroconf(hass)
    assert discovery["type"] is FlowResultType.FORM

    with patch(
        "custom_components.wahoo_wftnp.config_flow.WFTNPClient.discover",
        return_value={},
    ):
        manual = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        manual = await hass.config_entries.flow.async_configure(
            manual["flow_id"], {"sensor_connection": "tcp", "control_connection": "tcp"}
        )
    manual = await hass.config_entries.flow.async_configure(
        manual["flow_id"], {CONF_HOST: manual_host, CONF_PORT: 36866}
    )
    assert manual["type"] is FlowResultType.CREATE_ENTRY
    entry = manual["result"]

    result = await hass.config_entries.flow.async_configure(discovery["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.unique_id == SERVICE_NAME
    assert entry.data[CONF_HOST] == IP
    assert entry.data[CONF_HOSTNAME] == HOSTNAME


async def test_user_chooses_bluetooth_or_tcp(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert {str(key) for key in result["data_schema"].schema} == {
        "sensor_connection",
        "control_connection",
    }


def _bluetooth_discovery(address="AA:BB:CC:DD:EE:FF", name="KICKR CORE"):
    from types import SimpleNamespace

    return SimpleNamespace(
        address=address,
        name=name,
        service_uuids=["00001826-0000-1000-8000-00805f9b34fb"],
    )


async def test_bluetooth_discovery_confirms_and_creates_address_only_entry(hass):
    info = _bluetooth_discovery()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=info
    )
    assert result["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "My trainer"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "address": info.address,
        CONF_NAME: "My trainer",
        "sensor_connection": "bluetooth",
        "control_connection": "bluetooth",
    }
    assert result["result"].unique_id == info.address


async def test_bluetooth_discovery_aborts_already_configured_address(hass):
    info = _bluetooth_discovery()
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=info.address,
        data={"address": info.address, CONF_NAME: info.name},
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=info
    )
    assert result["reason"] == "already_configured"


async def test_manual_bluetooth_selection_uses_home_assistant_discovery(hass):
    info = _bluetooth_discovery()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "homeassistant.components.bluetooth.async_discovered_service_info",
        return_value=[info],
    ) as discovered:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"sensor_connection": "bluetooth", "control_connection": "bluetooth"},
        )
    discovered.assert_called_once_with(hass, connectable=True)
    assert result["step_id"] == "bluetooth_select"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"address": info.address}
    )
    assert result["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["data"] == {
        "address": info.address,
        CONF_NAME: info.name,
        "sensor_connection": "bluetooth",
        "control_connection": "bluetooth",
    }


async def test_manual_bluetooth_selection_reports_no_available_devices(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "homeassistant.components.bluetooth.async_discovered_service_info",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"sensor_connection": "bluetooth", "control_connection": "bluetooth"},
        )
    assert result["reason"] == "no_bluetooth_devices"


async def test_bluetooth_sensors_with_tcp_control_collects_both_endpoints(hass):
    info = _bluetooth_discovery()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=info
    )
    with patch(
        "custom_components.wahoo_wftnp.config_flow.WFTNPClient.discover",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_NAME: "My trainer", "control_connection": "tcp"}
        )
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "trainer.local", CONF_PORT: 36866}
    )
    assert result["data"] == {
        "address": info.address,
        CONF_NAME: "My trainer",
        CONF_HOST: "trainer.local",
        CONF_PORT: 36866,
        "sensor_connection": "bluetooth",
        "control_connection": "tcp",
    }
    assert result["result"].unique_id == info.address


async def test_tcp_sensors_with_bluetooth_control_keeps_sensor_identity_and_name(hass):
    info = _bluetooth_discovery()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.wahoo_wftnp.config_flow.WFTNPClient.discover",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"sensor_connection": "tcp", "control_connection": "bluetooth"},
        )
    with patch(
        "homeassistant.components.bluetooth.async_discovered_service_info",
        return_value=[info],
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_NAME: "My trainer", CONF_HOST: "trainer.local", CONF_PORT: 36866},
        )
    assert result["step_id"] == "bluetooth_select"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"address": info.address}
    )
    assert result["data"] == {
        "address": info.address,
        CONF_NAME: "My trainer",
        CONF_HOST: "trainer.local",
        CONF_PORT: 36866,
        "sensor_connection": "tcp",
        "control_connection": "bluetooth",
    }
    assert result["result"].unique_id == "trainer.local"


async def test_bluetooth_discovery_does_not_duplicate_a_control_endpoint(hass):
    info = _bluetooth_discovery()
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="trainer.local",
        data={
            "sensor_connection": "tcp",
            "control_connection": "bluetooth",
            "address": info.address,
            CONF_HOST: "trainer.local",
            CONF_PORT: 36866,
            CONF_NAME: "Trainer",
        },
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=info
    )
    assert result["reason"] == "already_configured"


async def test_zeroconf_does_not_duplicate_a_control_endpoint(hass):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="AA:BB:CC:DD:EE:FF",
        data={
            "sensor_connection": "bluetooth",
            "control_connection": "tcp",
            "address": "AA:BB:CC:DD:EE:FF",
            CONF_HOST: IP,
            CONF_PORT: 36866,
            CONF_NAME: "Trainer",
        },
    ).add_to_hass(hass)
    result = await _start_zeroconf(hass)
    assert result["reason"] == "already_configured"
