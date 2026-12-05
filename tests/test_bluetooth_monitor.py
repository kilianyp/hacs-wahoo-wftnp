"""Standalone Bluetooth probe checks; no Home Assistant or Bluetooth hardware needed."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import monitor_bluetooth as probe

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "wahoo_wftnp")
)
from client.ftms import (
    FTMS_CONTROL_POINT_UUID,
    FTMS_FEATURE_UUID,
    FTMS_SERVICE_UUID,
    INDOOR_BIKE_DATA_UUID,
    SUPPORTED_POWER_RANGE_UUID,
    parse_indoor_bike_data,
)


class TestIndoorBikeData(unittest.TestCase):
    def test_normal_and_zero_values(self) -> None:
        for speed, cadence, power in [(2500, 180, 200), (0, 0, 0)]:
            with self.subTest(power=power):
                self.assertEqual(
                    parse_indoor_bike_data(
                        struct.pack("<HHHh", 0x44, speed, cadence, power)
                    ),
                    {
                        "speed_kmh": speed / 100,
                        "cadence_rpm": cadence / 2,
                        "power_w": float(power),
                    },
                )

    def test_more_data_packet_has_no_speed(self) -> None:
        self.assertEqual(
            parse_indoor_bike_data(struct.pack("<HHh", 0x45, 180, 200)),
            {"cadence_rpm": 90.0, "power_w": 200.0},
        )

    def test_skips_optional_fields_before_power(self) -> None:
        packet = struct.pack("<HHHHH", 0x7E, 2500, 2400, 180, 170)
        packet += b"\x01\x02\x03" + struct.pack("<hh", 10, -5)
        self.assertEqual(
            parse_indoor_bike_data(packet),
            {"speed_kmh": 25.0, "cadence_rpm": 90.0, "power_w": -5.0},
        )

    def test_rejects_truncated_packets(self) -> None:
        for packet in [b"", b"\x44", b"\x44\x00\x00\x00", b"\x45\x00\x00\x00"]:
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                parse_indoor_bike_data(packet)


class TestBluetoothMonitor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.device = SimpleNamespace(name="KICKR CORE 8495", address="trainer-uuid")
        self.advertisement = SimpleNamespace(local_name=self.device.name)
        self.client = MagicMock()
        self.client.is_connected = True
        self.client.disconnect = AsyncMock()
        self.client.write_gatt_char = AsyncMock()
        characteristics = [
            SimpleNamespace(
                uuid=str(FTMS_CONTROL_POINT_UUID), properties=["write", "indicate"]
            ),
            SimpleNamespace(uuid=str(INDOOR_BIKE_DATA_UUID), properties=["notify"]),
            SimpleNamespace(uuid=str(FTMS_FEATURE_UUID), properties=["read"]),
            SimpleNamespace(uuid=str(SUPPORTED_POWER_RANGE_UUID), properties=["read"]),
        ]
        service = SimpleNamespace(
            uuid=str(FTMS_SERVICE_UUID), characteristics=characteristics
        )
        self.client.services.__iter__.return_value = [service]
        self.client.services.get_service.return_value = service
        self.values = {
            str(FTMS_FEATURE_UUID): struct.pack(
                "<II", (1 << 1) | (1 << 14), (1 << 3) | (1 << 13)
            ),
            str(SUPPORTED_POWER_RANGE_UUID): struct.pack("<hhH", 0, 2200, 1),
        }
        self.client.read_gatt_char = AsyncMock(
            side_effect=lambda uuid: self.values[uuid]
        )
        self.client.start_notify = AsyncMock()
        self.connect = AsyncMock(return_value=self.client)
        self.output = StringIO()
        self.args = argparse.Namespace(device=None, duration=0.01)

    def scan_patch(self, devices=None):
        return patch.object(
            probe.BleakScanner,
            "discover",
            new=AsyncMock(
                return_value=devices
                if devices is not None
                else {self.device.address: (self.device, self.advertisement)}
            ),
        )

    def connection_patch(self):
        return patch("client.bluetooth.establish_connection", self.connect)

    async def test_reports_capabilities_and_every_packet_without_control(self) -> None:
        async def subscribe(uuid, callback):
            for values in [(0, 0, 0), (2500, 180, 200), (2500, 180, 200)]:
                callback(None, bytearray(struct.pack("<HHHh", 0x44, *values)))

        self.client.start_notify.side_effect = subscribe
        with (
            self.scan_patch(),
            self.connection_patch(),
            patch(
                "asyncio.open_connection",
                side_effect=AssertionError("Unexpected TCP connection"),
            ),
            redirect_stdout(self.output),
        ):
            await probe.monitor(self.args)

        self.client.start_notify.assert_awaited_once_with(
            str(INDOOR_BIKE_DATA_UUID), unittest.mock.ANY
        )
        self.assertEqual(
            [call.args[0] for call in self.client.read_gatt_char.await_args_list],
            [str(FTMS_FEATURE_UUID), str(SUPPORTED_POWER_RANGE_UUID)],
        )
        self.client.write_gatt_char.assert_not_awaited()
        self.client.disconnect.assert_awaited_once()
        provider = self.connect.call_args.kwargs["ble_device_callback"]
        self.assertIs(provider(), self.device)
        output = self.output.getvalue()
        self.assertIn(
            "Supported sensors: ['cadence_rpm', 'power_w', 'speed_kmh']", output
        )
        self.assertIn("Supported ranges: {'target_power': (0, 2200, 1)}", output)
        self.assertEqual(output.count("'power_w': 200.0"), 2)
        self.assertIn("'power_w': 0.0", output)
        self.assertIn("raw=", output)
        self.assertIn("received 3 Indoor Bike Data packets", output)

    async def test_unexpected_disconnect_is_reported(self) -> None:
        async def subscribe(*args):
            self.client.is_connected = False
            self.connect.call_args.kwargs["disconnected_callback"](self.client)

        self.client.start_notify.side_effect = subscribe
        with self.scan_patch(), self.connection_patch(), redirect_stdout(self.output):
            with self.assertRaisesRegex(RuntimeError, "disconnected"):
                await asyncio.wait_for(probe.monitor(self.args), timeout=1)
        self.client.write_gatt_char.assert_not_awaited()

    async def test_partial_connection_failure_is_cleaned_up(self) -> None:
        self.client.read_gatt_char.side_effect = RuntimeError("capability read failed")
        with self.scan_patch(), self.connection_patch(), redirect_stdout(self.output):
            with self.assertRaisesRegex(RuntimeError, "capability read failed"):
                await probe.monitor(self.args)
        self.client.disconnect.assert_awaited_once()
        self.client.write_gatt_char.assert_not_awaited()

    async def test_malformed_packet_is_printed_and_monitoring_continues(self) -> None:
        async def subscribe(uuid, callback):
            callback(None, bytearray(b"\x44"))
            callback(None, bytearray(struct.pack("<HHHh", 0x44, 2500, 180, 200)))

        self.client.start_notify.side_effect = subscribe
        with self.scan_patch(), self.connection_patch(), redirect_stdout(self.output):
            await probe.monitor(self.args)
        self.assertIn(
            "Truncated Indoor Bike Data packet; raw=44", self.output.getvalue()
        )
        self.assertIn("'power_w': 200.0", self.output.getvalue())
        self.assertIn("received 2 Indoor Bike Data packets", self.output.getvalue())
        self.client.disconnect.assert_awaited_once()

    async def test_ambiguous_discovery_does_not_connect(self) -> None:
        other = SimpleNamespace(name="Other trainer", address="other-uuid")
        devices = {
            self.device.address: (self.device, self.advertisement),
            other.address: (other, SimpleNamespace(local_name=other.name)),
        }
        with (
            self.scan_patch(devices),
            self.connection_patch(),
            redirect_stdout(self.output),
        ):
            with self.assertRaisesRegex(RuntimeError, "Multiple trainers"):
                await probe.monitor(self.args)
        self.connect.assert_not_awaited()

    async def test_can_select_exact_address_when_multiple_trainers_are_found(
        self,
    ) -> None:
        other = SimpleNamespace(name="Other trainer", address="other-uuid")
        devices = {
            self.device.address: (self.device, self.advertisement),
            other.address: (other, SimpleNamespace(local_name=other.name)),
        }
        with self.scan_patch(devices), redirect_stdout(self.output):
            result = await probe.find_device(self.device.address)
        self.assertIs(result, self.device)


if __name__ == "__main__":
    unittest.main()
