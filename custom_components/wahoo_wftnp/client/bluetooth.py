"""Bluetooth GATT transport for the shared FTMS implementation."""

from __future__ import annotations

from collections.abc import Callable
import uuid

from bleak.backends.device import BLEDevice
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from .ftms import FTMSClient, FTMSError


class BluetoothFTMSClient(FTMSClient):
    """Use FTMS over a device supplied by HA discovery or a standalone scanner."""

    def __init__(
        self,
        get_device: Callable[[], BLEDevice | None],
        on_disconnect: Callable[[], None],
    ) -> None:
        super().__init__()
        self._get_device = get_device
        self._on_disconnect = on_disconnect
        self._client: BleakClientWithServiceCache | None = None

    async def connect(self) -> None:
        device = self._get_device()
        if device is None:
            raise FTMSError("Bluetooth trainer is not available")
        self._client = await establish_connection(
            BleakClientWithServiceCache,
            device,
            device.name or device.address,
            disconnected_callback=self._disconnected,
            ble_device_callback=self._get_device,
        )

    def _disconnected(self, client: BleakClientWithServiceCache) -> None:
        if client is not self._client:
            return
        self._client = None
        self._reset_ftms_state()
        self._on_disconnect()

    async def close(self) -> None:
        client, self._client = self._client, None
        try:
            if client is not None:
                await client.disconnect()
        finally:
            self._reset_ftms_state()

    def _connected_client(self) -> BleakClientWithServiceCache:
        if self._client is None or not self._client.is_connected:
            raise FTMSError("Bluetooth trainer is disconnected")
        return self._client

    async def check_connection(self) -> None:
        self._connected_client()

    async def discover_services(self) -> list[uuid.UUID]:
        return [
            uuid.UUID(service.uuid) for service in self._connected_client().services
        ]

    async def discover_characteristics(
        self, service_uuid: uuid.UUID
    ) -> dict[uuid.UUID, int]:
        service = self._connected_client().services.get_service(str(service_uuid))
        if service is None:
            raise FTMSError(f"Bluetooth service {service_uuid} not found")
        characteristics = {}
        for characteristic in service.characteristics:
            properties = characteristic.properties
            characteristics[uuid.UUID(characteristic.uuid)] = (
                (1 if "read" in properties else 0)
                | (
                    2
                    if "write" in properties or "write-without-response" in properties
                    else 0
                )
                | (4 if "notify" in properties or "indicate" in properties else 0)
            )
        return characteristics

    async def read_characteristic(self, char_uuid: uuid.UUID) -> bytes:
        return bytes(await self._connected_client().read_gatt_char(str(char_uuid)))

    async def write_characteristic(self, char_uuid: uuid.UUID, value: bytes) -> None:
        await self._connected_client().write_gatt_char(
            str(char_uuid), value, response=True
        )

    async def enable_notifications(
        self, char_uuid: uuid.UUID, enable: bool = True
    ) -> None:
        client = self._connected_client()
        if not enable:
            await client.stop_notify(str(char_uuid))
            return

        def on_notify(_characteristic, value: bytearray) -> None:
            if client is self._client:
                self._handle_notification(char_uuid, bytes(value))

        await client.start_notify(str(char_uuid), on_notify)
