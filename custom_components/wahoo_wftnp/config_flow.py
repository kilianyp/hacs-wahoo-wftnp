"""Config flow for Wahoo Kickr Core."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.setup import async_setup_component
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.data_entry_flow import AbortFlow, FlowResult

from .const import (
    CONF_ADDRESS,
    CONF_SENSOR_CONNECTION,
    CONF_CONTROL_CONNECTION,
    CONNECTION_BLUETOOTH,
    CONNECTION_TCP,
    CONF_HOST,
    CONF_HOSTNAME,
    CONF_LAST_SEEN_INTERVAL,
    CONF_NAME,
    CONF_PORT,
    CONF_SLEEP_TIMEOUT,
    CONF_UPDATE_THROTTLE,
    DEFAULT_LAST_SEEN_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_SLEEP_TIMEOUT,
    DEFAULT_UPDATE_THROTTLE,
    DOMAIN,
)
from .migration import async_migrate_legacy_entry
from .client.wftnp import WFTNPClient
from .client.ftms import FTMS_SERVICE_UUID

_LOGGER = logging.getLogger(__name__)
CONNECTION_CHOICES = {CONNECTION_BLUETOOTH: "Bluetooth", CONNECTION_TCP: "Wi-Fi / TCP"}

if TYPE_CHECKING:
    from homeassistant.components.bluetooth import BluetoothServiceInfoBleak


def _friendly_name(service_name: str) -> str:
    """Strip the mDNS service type, e.g. "KICKR CORE 1234._wahoo-fitness-tnp..."."""
    return service_name.split("._", 1)[0].strip()


def _normalize_host(host: str) -> str:
    return host.rstrip(".").lower()


class WahooKickrConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Wahoo Kickr Core."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: Dict[str, Dict[str, Any]] = {}
        self._zeroconf_device: Dict[str, Any] = {}
        self._bluetooth_devices: Dict[str, Dict[str, str]] = {}
        self._bluetooth_device: Dict[str, str] = {}
        self._sensor_connection = CONNECTION_TCP
        self._control_connection = CONNECTION_TCP
        self._setting_control = False
        self._pending_data: Dict[str, Any] = {}

    async def async_step_user(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            self._sensor_connection = user_input[CONF_SENSOR_CONNECTION]
            self._control_connection = user_input[CONF_CONTROL_CONNECTION]
            if self._sensor_connection == CONNECTION_BLUETOOTH:
                return await self.async_step_bluetooth_select()
            return await self.async_step_tcp()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SENSOR_CONNECTION, default=CONNECTION_TCP
                    ): vol.In(CONNECTION_CHOICES),
                    vol.Required(
                        CONF_CONTROL_CONNECTION, default=CONNECTION_TCP
                    ): vol.In(CONNECTION_CHOICES),
                }
            ),
        )

    async def _finish_endpoint(self, data: Dict[str, Any]) -> FlowResult:
        if self._setting_control:
            self._pending_data.update(
                {key: value for key, value in data.items() if key != CONF_NAME}
            )
            return self.async_create_entry(
                title=self._pending_data[CONF_NAME], data=self._pending_data
            )
        self._pending_data = {
            **data,
            CONF_SENSOR_CONNECTION: self._sensor_connection,
            CONF_CONTROL_CONNECTION: self._control_connection,
        }
        if self._control_connection == self._sensor_connection:
            return self.async_create_entry(
                title=data[CONF_NAME], data=self._pending_data
            )
        self._setting_control = True
        if self._control_connection == CONNECTION_BLUETOOTH:
            return await self.async_step_bluetooth_select()
        return await self.async_step_tcp()

    async def async_step_tcp(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            if user_input["device"] == "manual":
                return await self.async_step_manual()

            dev = self._discovered.get(user_input["device"])
            if not dev:
                return self.async_abort(reason="not_found")

            if not self._setting_control:
                await self.async_set_unique_id(user_input["device"])
                self._abort_if_unique_id_configured()
                self._abort_if_host_configured(dev[CONF_HOST])
            return await self._finish_endpoint(
                {
                    CONF_NAME: dev[CONF_NAME],
                    CONF_HOST: dev[CONF_HOST],
                    CONF_PORT: dev[CONF_PORT],
                }
            )

        await self._async_discover()

        if not self._discovered:
            return await self.async_step_manual()

        choices = {key: data[CONF_NAME] for key, data in self._discovered.items()}
        choices["manual"] = "Manual setup"

        schema = vol.Schema({vol.Required("device"): vol.In(choices)})
        return self.async_show_form(
            step_id="tcp",
            data_schema=schema,
            description_placeholders={
                "purpose": "control" if self._setting_control else "sensor data"
            },
        )

    async def async_step_bluetooth_select(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            device = self._bluetooth_devices.get(user_input[CONF_ADDRESS])
            if device is None:
                return self.async_abort(reason="not_found")
            self._bluetooth_device = device
            if self._setting_control:
                return await self._finish_endpoint(device)
            await self.async_set_unique_id(device[CONF_ADDRESS])
            self._abort_if_unique_id_configured()
            return await self.async_step_bluetooth_confirm()

        if not await async_setup_component(self.hass, "bluetooth", {}):
            return self.async_abort(reason="bluetooth_unavailable")
        from homeassistant.components import bluetooth

        configured = self._async_current_ids()
        configured |= {
            entry.data[CONF_ADDRESS]
            for entry in self._async_current_entries(include_ignore=False)
            if CONF_ADDRESS in entry.data
        }
        self._bluetooth_devices = {
            info.address: {CONF_ADDRESS: info.address, CONF_NAME: info.name}
            for info in bluetooth.async_discovered_service_info(
                self.hass, connectable=True
            )
            if str(FTMS_SERVICE_UUID) in {value.lower() for value in info.service_uuids}
            and info.address not in configured
        }
        if not self._bluetooth_devices:
            return self.async_abort(reason="no_bluetooth_devices")
        choices = {
            address: f"{device[CONF_NAME]} ({address})"
            for address, device in self._bluetooth_devices.items()
        }
        return self.async_show_form(
            step_id="bluetooth_select",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(choices)}),
            description_placeholders={
                "purpose": "control" if self._setting_control else "sensor data"
            },
        )

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        self._sensor_connection = CONNECTION_BLUETOOTH
        self._control_connection = CONNECTION_BLUETOOTH
        if any(
            entry.data.get(CONF_ADDRESS) == discovery_info.address
            for entry in self._async_current_entries(include_ignore=False)
        ):
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._bluetooth_device = {
            CONF_ADDRESS: discovery_info.address,
            CONF_NAME: discovery_info.name,
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        self._abort_if_unique_id_configured()
        device = self._bluetooth_device
        self.context["title_placeholders"] = {"name": device[CONF_NAME]}
        if user_input is not None:
            name = user_input.get(CONF_NAME) or device[CONF_NAME]
            self._control_connection = user_input.get(
                CONF_CONTROL_CONNECTION, self._control_connection
            )
            return await self._finish_endpoint({**device, CONF_NAME: name})
        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_NAME, default=device[CONF_NAME]): str,
                    vol.Optional(
                        CONF_CONTROL_CONNECTION, default=self._control_connection
                    ): vol.In(CONNECTION_CHOICES),
                }
            ),
            description_placeholders={"name": device[CONF_NAME]},
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return WahooKickrOptionsFlow(config_entry)

    async def async_step_manual(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        errors = {}

        if user_input is not None:
            if not self._setting_control:
                await self.async_set_unique_id(user_input[CONF_HOST])
                self._abort_if_unique_id_configured()
                self._abort_if_host_configured(user_input[CONF_HOST])
            return await self._finish_endpoint(
                {
                    CONF_NAME: user_input.get(CONF_NAME) or user_input[CONF_HOST],
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_PORT: user_input[CONF_PORT],
                }
            )

        fields = {
            vol.Required(CONF_HOST): str,
            vol.Optional(CONF_PORT, default=DEFAULT_PORT): int,
        }
        if not self._setting_control:
            fields[vol.Optional(CONF_NAME)] = str
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={
                "purpose": "control" if self._setting_control else "sensor data"
            },
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> FlowResult:
        self._sensor_connection = CONNECTION_TCP
        self._control_connection = CONNECTION_TCP
        host = discovery_info.host
        port = discovery_info.port or DEFAULT_PORT
        service_name = discovery_info.name or ""
        hostname = discovery_info.hostname
        unique_id = service_name or host

        await self.async_set_unique_id(unique_id)

        name = _friendly_name(service_name) or "Wahoo Kickr Core"
        self._zeroconf_device = {
            CONF_NAME: name,
            CONF_HOST: host,
            CONF_HOSTNAME: hostname,
            CONF_PORT: port,
        }
        self.context["title_placeholders"] = {"name": name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        device = self._zeroconf_device
        configured = self._find_entry_by_host(device[CONF_HOST], device[CONF_HOSTNAME])
        if (
            configured
            and configured.data.get(CONF_SENSOR_CONNECTION) == CONNECTION_BLUETOOTH
        ):
            return self.async_abort(reason="already_configured")
        async_migrate_legacy_entry(
            self.hass,
            unique_id=self.unique_id or device[CONF_HOST],
            host=device[CONF_HOST],
            hostname=device[CONF_HOSTNAME],
        )
        self._abort_if_unique_id_configured(
            updates={key: device[key] for key in (CONF_HOST, CONF_HOSTNAME, CONF_PORT)}
        )
        if user_input is not None:
            name = user_input.get(CONF_NAME) or device[CONF_NAME]
            self._control_connection = user_input.get(
                CONF_CONTROL_CONNECTION, self._control_connection
            )
            return await self._finish_endpoint({**device, CONF_NAME: name})

        schema = vol.Schema(
            {
                vol.Optional(CONF_NAME, default=device[CONF_NAME]): str,
                vol.Optional(
                    CONF_CONTROL_CONNECTION, default=self._control_connection
                ): vol.In(CONNECTION_CHOICES),
            }
        )
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=schema,
            description_placeholders={"name": device[CONF_NAME]},
        )

    def _find_entry_by_host(self, *hosts: str) -> config_entries.ConfigEntry | None:
        candidates = {_normalize_host(host) for host in hosts if host}
        for entry in self._async_current_entries(include_ignore=False):
            known = {
                _normalize_host(entry.unique_id or ""),
                _normalize_host(str(entry.data.get(CONF_HOST, ""))),
                _normalize_host(entry.data.get(CONF_HOSTNAME, "")),
            }
            if candidates & known:
                return entry
        return None

    def _abort_if_host_configured(self, host: str) -> None:
        if self._find_entry_by_host(host):
            raise AbortFlow("already_configured")

    async def _async_discover(self) -> None:
        self._discovered = {}
        try:
            devices = await WFTNPClient.discover(timeout=2.0)
        except Exception as err:
            _LOGGER.warning("Discovery failed: %s", err)
            return

        configured = self._async_current_ids()
        for dev in devices.values():
            key = dev.name or dev.host
            if key in configured or self._find_entry_by_host(dev.host):
                continue
            self._discovered[key] = {
                CONF_NAME: _friendly_name(dev.name) or dev.host,
                CONF_HOST: dev.host,
                CONF_PORT: dev.port,
            }


class WahooKickrOptionsFlow(config_entries.OptionsFlow):
    """Handle options flow for Wahoo Kickr Core."""

    def __init__(self, entry: config_entries.ConfigEntry) -> None:
        self._entry = entry

    async def async_step_init(
        self, user_input: Dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = self._entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SLEEP_TIMEOUT,
                    default=options.get(CONF_SLEEP_TIMEOUT, DEFAULT_SLEEP_TIMEOUT),
                ): vol.Coerce(int),
                vol.Optional(
                    CONF_LAST_SEEN_INTERVAL,
                    default=options.get(
                        CONF_LAST_SEEN_INTERVAL, DEFAULT_LAST_SEEN_INTERVAL
                    ),
                ): vol.Coerce(int),
                vol.Optional(
                    CONF_UPDATE_THROTTLE,
                    default=options.get(CONF_UPDATE_THROTTLE, DEFAULT_UPDATE_THROTTLE),
                ): vol.Coerce(int),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
