"""Shared FTMS capability discovery, sensor decoding and control procedures."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
import logging
import struct
import time
import uuid
from typing import Awaitable, Callable, Dict, Optional, Tuple

from . import ControlCapabilities, DataCallback, FTMSError

_LOGGER = logging.getLogger(__name__)


def ble16_to_uuid(u16: int) -> uuid.UUID:
    return uuid.UUID(f"0000{u16:04x}-0000-1000-8000-00805f9b34fb")


FTMS_SERVICE_UUID = ble16_to_uuid(0x1826)
DEVICE_INFO_SERVICE_UUID = ble16_to_uuid(0x180A)

# FTMS characteristics
FTMS_CONTROL_POINT_UUID = ble16_to_uuid(0x2AD9)  # Fitness Machine Control Point
FTMS_STATUS_UUID = ble16_to_uuid(0x2ADA)  # Fitness Machine Status (optional)
INDOOR_BIKE_DATA_UUID = ble16_to_uuid(0x2AD2)  # Indoor Bike Data (optional)
MANUFACTURER_NAME_UUID = ble16_to_uuid(0x2A29)
MODEL_NUMBER_UUID = ble16_to_uuid(0x2A24)
FTMS_FEATURE_UUID = ble16_to_uuid(0x2ACC)
SUPPORTED_POWER_RANGE_UUID = ble16_to_uuid(0x2AD8)


class FTMSControlPointError(FTMSError):
    """The trainer rejected a control procedure."""


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _ftms_result_to_str(code: int) -> str:
    # Common FTMS Control Point result codes (0x80 responses)
    return {
        0x01: "SUCCESS",
        0x02: "OP_CODE_NOT_SUPPORTED",
        0x03: "INVALID_PARAMETER",
        0x04: "OPERATION_FAILED",
        0x05: "CONTROL_NOT_PERMITTED",
    }.get(code, f"UNKNOWN_RESULT_{code:#04x}")


class FTMSClient(ABC):
    """Common FTMS behavior; subclasses supply GATT-like transport operations."""

    def __init__(self) -> None:
        self._notify_cb = None
        self._data_cb: DataCallback | None = None
        self._cp_lock = asyncio.Lock()
        self._reset_ftms_state()

    def _reset_ftms_state(self) -> None:
        self.capabilities = ControlCapabilities()
        self.supported_sensors: frozenset[str] = frozenset()
        self.ftms_control_point_uuid = None
        self._control_subscribed = False
        self._cp_queue = asyncio.Queue()

    def set_notification_callback(
        self, cb: Optional[Callable[[uuid.UUID, bytes], Awaitable[None] | None]]
    ) -> None:
        self._notify_cb = cb

    def set_data_callback(self, callback: DataCallback) -> None:
        self._data_cb = callback

    def _handle_notification(self, char_uuid: uuid.UUID, value: bytes) -> None:
        if char_uuid == INDOOR_BIKE_DATA_UUID and self._data_cb is not None:
            try:
                data = parse_indoor_bike_data(value)
            except ValueError as err:
                _LOGGER.warning("Ignoring malformed Indoor Bike Data: %s", err)
            else:
                if data:
                    asyncio.create_task(self._data_cb(data))
        if char_uuid == self.ftms_control_point_uuid:
            self._cp_queue.put_nowait(value)
        if self._notify_cb:
            result = self._notify_cb(char_uuid, value)
            if asyncio.iscoroutine(result):
                asyncio.create_task(result)

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def discover_services(self) -> list[uuid.UUID]: ...

    @abstractmethod
    async def discover_characteristics(
        self, service_uuid: uuid.UUID
    ) -> Dict[uuid.UUID, int]: ...

    @abstractmethod
    async def read_characteristic(self, char_uuid: uuid.UUID) -> bytes: ...

    @abstractmethod
    async def write_characteristic(
        self, char_uuid: uuid.UUID, value: bytes
    ) -> None: ...

    @abstractmethod
    async def enable_notifications(
        self, char_uuid: uuid.UUID, enable: bool = True
    ) -> None: ...

    async def check_connection(self) -> None:
        await self.discover_services()

    async def _write_control(self, payload: bytes) -> None:
        if self.ftms_control_point_uuid is None:
            raise FTMSError("FTMS control point is not initialized")
        async with self._cp_lock:
            while not self._cp_queue.empty():
                self._cp_queue.get_nowait()
            await asyncio.wait_for(
                self.write_characteristic(self.ftms_control_point_uuid, payload),
                timeout=5,
            )
            await self._await_cp_result(payload[0])

    @staticmethod
    def _decode_text_characteristic(value: bytes) -> Optional[str]:
        text = value.decode("utf-8", "ignore").replace("\x00", "").strip()
        return text or None

    async def read_device_information(self) -> Tuple[Optional[str], Optional[str]]:
        """Read manufacturer/model from the Device Information service when available."""
        manufacturer: Optional[str] = None
        model: Optional[str] = None

        services = await self.discover_services()
        if DEVICE_INFO_SERVICE_UUID not in services:
            return manufacturer, model

        chars = await self.discover_characteristics(DEVICE_INFO_SERVICE_UUID)

        if MANUFACTURER_NAME_UUID in chars:
            value = await self.read_characteristic(MANUFACTURER_NAME_UUID)
            manufacturer = self._decode_text_characteristic(value)

        if MODEL_NUMBER_UUID in chars:
            value = await self.read_characteristic(MODEL_NUMBER_UUID)
            model = self._decode_text_characteristic(value)

        return manufacturer, model

    # --------- FTMS convenience ----------

    async def ftms_init(
        self,
        *,
        subscribe_indoor_bike_data: bool = True,
        subscribe_status: bool = False,
    ) -> None:
        """Discover FTMS and subscribe to monitoring data only."""
        services = await self.discover_services()
        if FTMS_SERVICE_UUID not in services:
            raise FTMSError(f"FTMS service {FTMS_SERVICE_UUID} not found")

        chars = await self.discover_characteristics(FTMS_SERVICE_UUID)

        if FTMS_CONTROL_POINT_UUID not in chars:
            raise FTMSError("FTMS control point characteristic (0x2AD9) not found")
        self.ftms_control_point_uuid = FTMS_CONTROL_POINT_UUID

        settings = set()
        sensors = {"speed_kmh"} if INDOOR_BIKE_DATA_UUID in chars else set()
        power_range = None
        if FTMS_FEATURE_UUID in chars:
            features, targets = struct.unpack(
                "<II", await self.read_characteristic(FTMS_FEATURE_UUID)
            )
            if features & (1 << 1):
                sensors.add("cadence_rpm")
            if features & (1 << 14):
                sensors.add("power_w")
            if targets & (1 << 3) and SUPPORTED_POWER_RANGE_UUID in chars:
                minimum, maximum, step = struct.unpack(
                    "<hhH", await self.read_characteristic(SUPPORTED_POWER_RANGE_UUID)
                )
                power_range = (minimum, maximum, step)
                settings.add("target_power")
            if targets & (1 << 13):
                settings.add("indoor_bike_simulation")
        self.capabilities = ControlCapabilities(frozenset(settings), power_range)
        self.supported_sensors = frozenset(sensors)

        if subscribe_indoor_bike_data:
            if INDOOR_BIKE_DATA_UUID not in chars:
                raise FTMSError("Indoor Bike Data characteristic (0x2AD2) not found")
            await self.enable_notifications(INDOOR_BIKE_DATA_UUID, True)

        if subscribe_status and FTMS_STATUS_UUID in chars:
            await self.enable_notifications(FTMS_STATUS_UUID, True)

    async def _await_cp_result(
        self, expected_req_opcode: int, timeout: float = 2.0
    ) -> None:
        """
        Wait for FTMS Control Point response:
          0x80, <req_opcode>, <result_code>
        Raise on anything except SUCCESS (0x01).
        """
        deadline = time.monotonic() + timeout
        while True:
            pkt = await asyncio.wait_for(
                self._cp_queue.get(), timeout=max(0, deadline - time.monotonic())
            )
            if len(pkt) >= 3 and pkt[0] == 0x80 and pkt[1] == expected_req_opcode:
                result = pkt[2]
                if result != 0x01:
                    raise FTMSControlPointError(
                        f"FTMS opcode {expected_req_opcode:#04x} failed: {_ftms_result_to_str(result)}"
                    )
                return

    # --- FTMS opcodes ---

    async def request_control(self) -> None:
        if self.ftms_control_point_uuid is None:
            raise FTMSError("FTMS control point is not initialized")
        if not self._control_subscribed:
            await self.enable_notifications(self.ftms_control_point_uuid, True)
            self._control_subscribed = True
        await self._write_control(b"\x00")

    async def reset(self) -> None:
        await self._write_control(b"\x01")

    async def start_training(self) -> None:
        await self._write_control(b"\x07")

    async def stop_training(self) -> None:
        """
        Not all devices support this opcode; if unsupported you'll get OP_CODE_NOT_SUPPORTED.
        """
        await self._write_control(b"\x08\x01")

    # --- high-level helpers ---

    async def set_erg_watts(self, watts: int) -> None:
        """
        Set Target Power (ERG).
        Payload: 0x05 + int16 LE watts.
        """
        self.capabilities.validate("target_power", watts)
        payload = b"\x05" + struct.pack("<h", watts)
        await self._write_control(payload)

    async def set_grade(
        self,
        grade_percent: float,
        *,
        wind_mps: float = 0.0,
        crr: float = 0.0040,
        cw: float = 0.510,
    ) -> None:
        """
        Set Indoor Bike Simulation Parameters (SIM).
        Payload: 0x11 + wind(int16) + grade(int16) + crr(uint8) + cw(uint8)

        Common scalings:
          wind_speed_raw = wind_mps * 1000   (0.001 m/s)
          grade_raw      = grade_percent * 100 (0.01 %)
          crr_raw        = crr * 10000       (0.0001)
          cw_raw         = cw * 100          (0.01 kg/m)

        Note: crr/cw are 1-byte fields, so we clamp into 0..255.
        """
        self.capabilities.validate("indoor_bike_simulation")
        g = clamp(float(grade_percent), -327.68, 327.67)
        w = clamp(float(wind_mps), -50.0, 50.0)  # sanity clamp
        crr_f = clamp(float(crr), 0.0, 0.0255)  # 0..255/10000
        cw_f = clamp(float(cw), 0.0, 2.55)  # 0..255/100

        wind_raw = int(round(w * 1000.0))
        grade_raw = int(round(g * 100.0))
        crr_raw = int(round(crr_f * 10000.0))
        cw_raw = int(round(cw_f * 100.0))

        # clamp to int16 / uint8 ranges
        wind_raw = int(clamp(wind_raw, -32768, 32767))
        grade_raw = int(clamp(grade_raw, -32768, 32767))
        crr_raw = int(clamp(crr_raw, 0, 255))
        cw_raw = int(clamp(cw_raw, 0, 255))

        payload = b"\x11" + struct.pack("<hhBB", wind_raw, grade_raw, crr_raw, cw_raw)
        await self._write_control(payload)


def parse_indoor_bike_data(value: bytes) -> dict[str, float]:
    """Decode speed, cadence and power, respecting optional FTMS fields."""
    offset = 0

    def take(size: int) -> bytes:
        nonlocal offset
        if offset + size > len(value):
            raise ValueError("Truncated Indoor Bike Data packet")
        result = value[offset : offset + size]
        offset += size
        return result

    flags = int.from_bytes(take(2), "little")
    data = {}
    # Bit 0 (More Data) means instantaneous speed is absent from this packet.
    if not flags & 1:
        data["speed_kmh"] = int.from_bytes(take(2), "little") / 100
    if flags & (1 << 1):
        take(2)  # Average speed
    if flags & (1 << 2):
        data["cadence_rpm"] = int.from_bytes(take(2), "little") / 2
    if flags & (1 << 3):
        take(2)  # Average cadence
    if flags & (1 << 4):
        take(3)  # Total distance
    if flags & (1 << 5):
        take(2)  # Resistance level
    if flags & (1 << 6):
        data["power_w"] = float(int.from_bytes(take(2), "little", signed=True))
    return data
