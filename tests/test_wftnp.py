"""TCP protocol tests runnable with unittest, without Home Assistant."""

from __future__ import annotations

import asyncio
import struct
import sys
import unittest
from pathlib import Path

# Keep these tests runnable without loading the integration's HA-only __init__.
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

from client.wftnp import WFTNPClient, WFTNPError


class TestMonitoringTCP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.requests = []
        self.writers = []
        self.reject_control_subscription = False
        self.features = struct.pack("<II", (1 << 1) | (1 << 14), (1 << 3) | (1 << 13))
        self.power_range = struct.pack("<hhH", 0, 2200, 1)
        self.server = await asyncio.start_server(self.handle_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.client = WFTNPClient("127.0.0.1", self.port)

    async def asyncTearDown(self) -> None:
        await self.client.close()
        for writer in self.writers:
            writer.close()
            await writer.wait_closed()
        self.server.close()
        await self.server.wait_closed()

    async def handle_client(self, reader, writer) -> None:
        self.writers.append(writer)
        try:
            while True:
                header = await reader.readexactly(6)
                version, kind, seq, _, length = struct.unpack("!BBBBH", header)
                payload = await reader.readexactly(length)
                self.requests.append((kind, payload))
                response_code = 0
                if kind == 1:
                    response = FTMS_SERVICE_UUID.bytes
                elif kind == 2:
                    response = (
                        FTMS_SERVICE_UUID.bytes
                        + FTMS_CONTROL_POINT_UUID.bytes
                        + b"\x06"
                        + INDOOR_BIKE_DATA_UUID.bytes
                        + b"\x04"
                        + FTMS_FEATURE_UUID.bytes
                        + b"\x01"
                        + SUPPORTED_POWER_RANGE_UUID.bytes
                        + b"\x01"
                    )
                elif kind == 3:
                    response = (
                        payload[:16]
                        + {
                            FTMS_FEATURE_UUID.bytes: self.features,
                            SUPPORTED_POWER_RANGE_UUID.bytes: self.power_range,
                        }[payload[:16]]
                    )
                else:
                    response = payload[:16]
                    if kind == 5 and payload[:16] == FTMS_CONTROL_POINT_UUID.bytes:
                        response_code = 5 if self.reject_control_subscription else 0
                writer.write(
                    struct.pack(
                        "!BBBBH", version, kind, seq, response_code, len(response)
                    )
                    + response
                )
                if kind == 4:
                    self.notify(
                        writer,
                        FTMS_CONTROL_POINT_UUID,
                        b"\x80" + payload[16:17] + b"\x01",
                    )
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass

    @staticmethod
    def notify(writer, char_uuid, value) -> None:
        payload = char_uuid.bytes + value
        writer.write(struct.pack("!BBBBH", 1, 6, 0, 0, len(payload)) + payload)

    async def connect_monitor(self) -> None:
        await asyncio.wait_for(self.client.connect(), timeout=2)
        await asyncio.wait_for(self.client.ftms_init(), timeout=2)

    async def test_monitoring_receives_data_without_touching_control_point(
        self,
    ) -> None:
        received = asyncio.get_running_loop().create_future()

        async def on_notify(char_uuid, value):
            if char_uuid == INDOOR_BIKE_DATA_UUID:
                received.set_result(parse_indoor_bike_data(value))

        self.client.set_notification_callback(on_notify)
        await self.connect_monitor()
        self.notify(
            self.writers[-1],
            INDOOR_BIKE_DATA_UUID,
            struct.pack("<HHHh", 0x44, 2500, 180, 200),
        )
        data = await asyncio.wait_for(received, timeout=2)

        self.assertEqual(
            data, {"speed_kmh": 25.0, "cadence_rpm": 90.0, "power_w": 200.0}
        )
        self.assertEqual(
            self.requests,
            [
                (1, b""),
                (2, FTMS_SERVICE_UUID.bytes),
                (3, FTMS_FEATURE_UUID.bytes),
                (3, SUPPORTED_POWER_RANGE_UUID.bytes),
                (5, INDOOR_BIKE_DATA_UUID.bytes + b"\x01"),
            ],
        )

    async def test_control_subscribes_before_request_and_after_reconnect(self) -> None:
        for _ in range(2):
            self.requests.clear()
            await self.connect_monitor()
            self.assertEqual(
                self.requests[-1], (5, INDOOR_BIKE_DATA_UUID.bytes + b"\x01")
            )
            self.assertFalse(
                any(
                    payload.startswith(FTMS_CONTROL_POINT_UUID.bytes)
                    for _, payload in self.requests
                )
            )

            await asyncio.wait_for(self.client.request_control(), timeout=2)
            await asyncio.wait_for(self.client.start_training(), timeout=2)
            self.assertEqual(
                self.requests[-3:],
                [
                    (5, FTMS_CONTROL_POINT_UUID.bytes + b"\x01"),
                    (4, FTMS_CONTROL_POINT_UUID.bytes + b"\x00"),
                    (4, FTMS_CONTROL_POINT_UUID.bytes + b"\x07"),
                ],
            )
            await self.client.close()

    async def test_failed_control_subscription_prevents_control_write(self) -> None:
        self.reject_control_subscription = True
        await self.connect_monitor()
        with self.assertRaises(WFTNPError):
            await asyncio.wait_for(self.client.request_control(), timeout=2)
        self.assertFalse(any(kind == 4 for kind, _ in self.requests))

    async def test_reads_reported_capabilities_and_power_range(self) -> None:
        await self.connect_monitor()
        self.assertEqual(
            self.client.capabilities.settings,
            frozenset({"target_power", "indoor_bike_simulation"}),
        )
        self.assertEqual(self.client.capabilities.power_range, (0, 2200, 1))
        await self.client.request_control()
        await self.client.set_erg_watts(1000)
        self.assertEqual(
            self.requests[-1],
            (4, FTMS_CONTROL_POINT_UUID.bytes + b"\x05" + struct.pack("<h", 1000)),
        )

    async def test_rejects_power_outside_range_and_step_without_writing(self) -> None:
        self.power_range = struct.pack("<hhH", 0, 2000, 5)
        await self.connect_monitor()
        for watts in [-1, 2001, 203]:
            with self.subTest(watts=watts), self.assertRaises(RuntimeError):
                await self.client.set_erg_watts(watts)
        self.assertFalse(any(kind == 4 for kind, _ in self.requests))

    async def test_data_only_trainer_rejects_unsupported_controls(self) -> None:
        self.features = struct.pack("<II", 1 << 14, 0)
        await self.connect_monitor()
        self.assertFalse(self.client.capabilities.settings)
        with self.assertRaisesRegex(RuntimeError, "does not support"):
            await self.client.set_erg_watts(100)
        with self.assertRaisesRegex(RuntimeError, "does not support"):
            await self.client.set_grade(3.5)
        self.assertFalse(any(kind == 4 for kind, _ in self.requests))

    async def test_standalone_monitor_runs_without_home_assistant(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts" / "monitor_trainer.py"
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(script),
            "127.0.0.1",
            "--port",
            str(self.port),
            "--duration",
            "0.05",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=5)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertIn(b"Indoor Bike Data only", stdout)
        self.assertIn(b"Disconnected", stdout)
        self.assertEqual(
            self.requests,
            [
                (1, b""),
                (2, FTMS_SERVICE_UUID.bytes),
                (3, FTMS_FEATURE_UUID.bytes),
                (3, SUPPORTED_POWER_RANGE_UUID.bytes),
                (5, INDOOR_BIKE_DATA_UUID.bytes + b"\x01"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
