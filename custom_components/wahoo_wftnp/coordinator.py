"""Coordinator for Wahoo Kickr Core integration."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import time
from datetime import timedelta
from typing import Any, AsyncIterator, Dict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ADDRESS,
    CONF_SENSOR_CONNECTION,
    CONF_CONTROL_CONNECTION,
    CONNECTION_BLUETOOTH,
    CONF_HOST,
    CONF_LAST_SEEN_INTERVAL,
    CONF_NAME,
    CONF_PORT,
    CONF_SLEEP_TIMEOUT,
    CONF_UPDATE_THROTTLE,
    DEFAULT_LAST_SEEN_INTERVAL,
    DEFAULT_SLEEP_TIMEOUT,
    DEFAULT_UPDATE_THROTTLE,
)
from .client import FTMSError
from .client.ftms import FTMSClient
from .client.wftnp import WFTNPClient

_LOGGER = logging.getLogger(__name__)


def _has_activity(data: Dict[str, Any]) -> bool:
    for key in ("speed_kmh", "cadence_rpm", "power_w"):
        value = data.get(key)
        if value is None:
            continue
        try:
            if float(value) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


class WahooKickrCoordinator(DataUpdateCoordinator[Dict[str, Any]]):
    """Handle connection and data for a single Kickr Core."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        entry_data = entry.data
        super().__init__(
            hass,
            _LOGGER,
            name=entry_data.get(CONF_NAME),
            update_interval=timedelta(seconds=30),
        )
        self._address: str | None = entry_data.get(CONF_ADDRESS)
        self._host: str | None = entry_data.get(CONF_HOST)
        self._port: int | None = entry_data.get(CONF_PORT)

        self._sensor_connection = entry_data[CONF_SENSOR_CONNECTION]
        self._control_connection = entry_data[CONF_CONTROL_CONNECTION]
        self._client = self._make_client(self._sensor_connection, self._on_disconnected)
        self._control_client = (
            self._client
            if self._control_connection == self._sensor_connection
            else self._make_client(
                self._control_connection, self._on_control_disconnected
            )
        )
        self._control_connected = False
        self._lock = asyncio.Lock()
        self._connected = False
        self._manufacturer = "Wahoo"
        self._model = "KICKR CORE"
        self._unsub_poll = None
        self._reconnect_notice_sent = False
        self._sleep_timeout = float(
            entry.options.get(CONF_SLEEP_TIMEOUT, DEFAULT_SLEEP_TIMEOUT)
        )
        self._last_seen_interval = float(
            entry.options.get(CONF_LAST_SEEN_INTERVAL, DEFAULT_LAST_SEEN_INTERVAL)
        )
        self._update_throttle = float(
            entry.options.get(CONF_UPDATE_THROTTLE, DEFAULT_UPDATE_THROTTLE)
        )
        self._manual_disconnect = False
        self._last_activity_monotonic = time.monotonic()
        self._last_publish_monotonic = 0.0
        self._last_seen_publish_monotonic = 0.0

    @property
    def address(self) -> str | None:
        return self._address

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def manufacturer(self) -> str:
        return self._manufacturer

    @property
    def model(self) -> str:
        return self._model

    @property
    def is_manually_disconnected(self) -> bool:
        return self._manual_disconnect

    async def async_setup(self) -> None:
        self._client.set_data_callback(self._handle_indoor_bike_data)
        try:
            await self._connect_and_init()
        except Exception as err:
            _LOGGER.warning("Initial connect failed; will retry in background: %s", err)
        if self._unsub_poll is None:
            self._unsub_poll = async_track_time_interval(
                self.hass, self._async_periodic_check, timedelta(seconds=10)
            )

    async def _handle_indoor_bike_data(self, data: Dict[str, Any]) -> None:
        now = time.monotonic()
        has_activity = _has_activity(data)

        if not has_activity and self._is_sleeping(now, self._last_activity_monotonic):
            self._maybe_publish_last_seen(now)
            return

        if has_activity:
            self._last_activity_monotonic = now

        self._publish_active(data, now)

    def _is_sleeping(self, now: float, last_activity_monotonic: float) -> bool:
        if self._sleep_timeout <= 0:
            return False
        return (now - last_activity_monotonic) >= self._sleep_timeout

    def _maybe_publish_last_seen(self, now: float) -> None:
        if (now - self._last_seen_publish_monotonic) < self._last_seen_interval:
            return
        self._last_seen_publish_monotonic = now
        updated = dict(self.data or {})
        updated["last_seen"] = dt_util.utcnow()
        self.async_set_updated_data(updated)

    def _publish_active(self, data: Dict[str, Any], now: float) -> None:
        updated = dict(self.data or {})
        updated.update(data)
        updated["last_seen"] = dt_util.utcnow()

        if (
            self._update_throttle
            and (now - self._last_publish_monotonic) < self._update_throttle
        ):
            return

        self._last_publish_monotonic = now
        self._last_seen_publish_monotonic = now
        self.async_set_updated_data(updated)

    async def _async_periodic_check(self, _now) -> None:
        await self.async_request_refresh()

    async def _async_update_data(self) -> Dict[str, Any]:
        """Update data and maintain connection health."""
        _LOGGER.debug(
            "Periodic check tick (connected=%s host=%s port=%s)",
            self._connected,
            self._host,
            self._port,
        )
        async with self._lock:
            if self._manual_disconnect:
                if self._connected:
                    await self._client.close()
                    self._connected = False
                return self.data or {}

            if not self._connected:
                await self._attempt_reconnect(
                    "Kickr Core disconnected; attempting reconnect"
                )
            else:
                await self._verify_connection()

        return self.data or {}

    async def _verify_connection(self) -> None:
        """Verify connection is alive and reconnect if needed."""
        try:
            await asyncio.wait_for(self._client.check_connection(), timeout=3.0)
        except asyncio.TimeoutError:
            _LOGGER.warning("Connection check timed out; reconnecting")
            self._connected = False
            await self._client.close()
            await self._attempt_reconnect()
        except Exception as err:
            _LOGGER.warning("Connection check failed; reconnecting: %s", err)
            self._connected = False
            await self._client.close()
            await self._attempt_reconnect()

    async def _attempt_reconnect(self, info_message: str = None) -> None:
        """Attempt to reconnect and raise UpdateFailed on error."""
        if info_message and not self._reconnect_notice_sent:
            _LOGGER.info(info_message)
            self._reconnect_notice_sent = True

        try:
            await self._connect_and_init()
        except Exception as err:
            _LOGGER.warning("Kickr Core reconnect failed: %s", err)
            raise UpdateFailed(f"Reconnect failed: {err}") from err

    def _make_client(self, connection: str, on_disconnect) -> FTMSClient:
        if connection == CONNECTION_BLUETOOTH:
            from homeassistant.components.bluetooth import async_ble_device_from_address

            from .client.bluetooth import BluetoothFTMSClient

            return BluetoothFTMSClient(
                lambda: async_ble_device_from_address(
                    self.hass, self._address, connectable=True
                ),
                on_disconnect,
            )
        return WFTNPClient(self._host, self._port)

    async def _connect_transport(self, client: FTMSClient, *, monitor: bool) -> None:
        await asyncio.wait_for(client.connect(), timeout=15)
        await asyncio.wait_for(
            client.ftms_init(
                subscribe_indoor_bike_data=monitor, subscribe_status=False
            ),
            timeout=10,
        )

    async def _release_control_connection(self) -> None:
        if self._control_client is self._client:
            return
        try:
            await self._control_client.close()
        finally:
            self._control_connected = False

    @asynccontextmanager
    async def _control_session(
        self, setting: str | None = None, value: float | None = None
    ) -> AsyncIterator[FTMSClient]:
        """Open a control transport only for an explicit action, never on refresh."""
        async with self._lock:
            if self._manual_disconnect:
                raise RuntimeError(
                    "Trainer is manually disconnected; re-enable connection in the UI first"
                )
            try:
                if self._control_client is self._client:
                    await self._ensure_connected()
                else:
                    if self._control_connected:
                        try:
                            await asyncio.wait_for(
                                self._control_client.check_connection(), timeout=3
                            )
                        except Exception:
                            await self._release_control_connection()
                    if not self._control_connected:
                        await self._connect_transport(
                            self._control_client,
                            monitor=False,
                        )
                        self._control_connected = True
                if setting is not None:
                    self._control_client.capabilities.validate(setting, value)
                # Always reacquire: another app may have taken control since the last action.
                await self._control_client.request_control()
                yield self._control_client
            except FTMSError as err:
                await self._release_control_connection()
                raise RuntimeError(f"Trainer control failed: {err}") from err
            except BaseException:
                await self._release_control_connection()
                raise

    async def _ensure_connected(self) -> None:
        if self._manual_disconnect:
            raise RuntimeError(
                "Trainer is manually disconnected; re-enable connection in the UI first"
            )
        if self._connected:
            return
        await self._connect_and_init()

    async def async_disconnect(self) -> None:
        async with self._lock:
            self._manual_disconnect = True

            await self._release_control_connection()
            await self._client.close()
            self._connected = False

        self.async_update_listeners()

    async def async_connect(self) -> None:
        async with self._lock:
            self._manual_disconnect = False
            if not self._connected:
                await self._connect_and_init()

        self.async_update_listeners()

    async def async_shutdown(self) -> None:
        if self._unsub_poll:
            self._unsub_poll()
            self._unsub_poll = None
        await self._release_control_connection()
        await self._client.close()
        self._connected = False
        self._manual_disconnect = False

    async def _connect_and_init(self) -> None:
        try:
            if self._connected:
                await self._client.close()
                self._connected = False
            await self._connect_transport(self._client, monitor=True)
            await self._refresh_device_metadata()
            self._connected = True
            self._reconnect_notice_sent = False
            _LOGGER.info(
                "Connected in monitoring mode - control will be requested when needed"
            )
        except Exception as err:  # broad to surface in config flow
            _LOGGER.warning(
                "Failed to connect to trainer %s: %s",
                self._address
                if self._sensor_connection == CONNECTION_BLUETOOTH
                else f"{self._host}:{self._port}",
                err,
            )
            await self._client.close()
            self._connected = False
            raise

    def _on_disconnected(self) -> None:
        """Mark Bluetooth sensor data unavailable until the next reconnect."""
        self._connected = False
        self.async_set_update_error(UpdateFailed("Bluetooth trainer disconnected"))

    def _on_control_disconnected(self) -> None:
        # Control is reconnected only by the next explicit action.
        self._control_connected = False

    async def _refresh_device_metadata(self) -> None:
        """Best-effort read of manufacturer/model from hardware."""
        try:
            manufacturer, model = await self._client.read_device_information()
        except Exception as err:
            _LOGGER.debug("Could not read hardware device metadata: %s", err)
            return

        if manufacturer:
            self._manufacturer = manufacturer
        if model:
            self._model = model

    async def async_set_erg_watts(self, watts: int) -> None:
        async with self._control_session("target_power", watts) as client:
            await client.start_training()
            await client.set_erg_watts(watts)

    async def async_set_grade(
        self,
        grade_percent: float,
        wind_mps: float = 0.0,
        crr: float = 0.0040,
        cw: float = 0.510,
    ) -> None:
        async with self._control_session("indoor_bike_simulation") as client:
            await client.start_training()
            await client.set_grade(grade_percent, wind_mps=wind_mps, crr=crr, cw=cw)

    async def async_request_control(self) -> None:
        async with self._control_session():
            pass

    async def async_reset(self) -> None:
        async with self._control_session() as client:
            try:
                await client.reset()
            finally:
                await self._release_control_connection()

    async def async_start_training(self) -> None:
        async with self._control_session() as client:
            await client.start_training()

    async def async_stop_training(self) -> None:
        async with self._control_session() as client:
            try:
                await client.stop_training()
            finally:
                await self._release_control_connection()
