"""Monitor the integration's TCP client without importing Home Assistant."""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

# Import the actual client directly, bypassing the integration's HA-only __init__.
sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "wahoo_wftnp")
)
from client.ftms import INDOOR_BIKE_DATA_UUID, parse_indoor_bike_data
from client.wftnp import WFTNPClient


async def monitor(args: argparse.Namespace) -> None:
    host, port = args.host, args.port
    if host is None:
        print("Discovering WFTNP trainers...", flush=True)
        devices = await WFTNPClient.discover()
        if not devices:
            raise RuntimeError(
                "No trainer found. Supply its host and --port explicitly."
            )
        if len(devices) != 1:
            for device in devices.values():
                print(f"  {device.name}: {device.host}:{device.port}")
            raise RuntimeError("Multiple trainers found. Supply the desired host.")
        device = next(iter(devices.values()))
        host, port = device.host, port or device.port
    port = port or 36866

    client = WFTNPClient(host, port)
    packet_count = 0

    async def on_notify(char_uuid, value: bytes) -> None:
        nonlocal packet_count
        if char_uuid == INDOOR_BIKE_DATA_UUID:
            packet_count += 1
            data = parse_indoor_bike_data(value)
            print(
                f"{datetime.now().astimezone().isoformat(timespec='seconds')} {data}",
                flush=True,
            )

    client.set_notification_callback(on_notify)
    try:
        try:
            await asyncio.wait_for(client.connect(), timeout=10)
            await asyncio.wait_for(client.ftms_init(), timeout=10)
        except asyncio.TimeoutError:
            raise RuntimeError(
                "Timed out connecting or initializing FTMS monitoring."
            ) from None
        print(
            f"Monitoring {host}:{port}: Indoor Bike Data only; no control-point "
            "subscription or control commands. Try connecting your training app. "
            "Ctrl-C disconnects.",
            flush=True,
        )
        # Surface a dropped connection immediately rather than waiting silently.
        try:
            await asyncio.wait_for(
                asyncio.shield(client._rx_task), timeout=args.duration
            )
        except asyncio.TimeoutError:
            pass
    except asyncio.IncompleteReadError:
        raise RuntimeError("The trainer closed the TCP connection.") from None
    finally:
        # The receive task's error has already been surfaced above.
        if client._rx_task is not None and client._rx_task.done():
            client._rx_task = None
        await client.close()
        print(
            f"Disconnected; received {packet_count} Indoor Bike Data packets.",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "host", nargs="?", help="Trainer hostname/IP; omitted = mDNS discovery"
    )
    parser.add_argument(
        "--port", type=int, help="TCP port (discovered, or 36866 for a manual host)"
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=120,
        help="Monitoring duration in seconds (default: 120)",
    )
    args = parser.parse_args()
    if args.duration <= 0:
        parser.error("--duration must be positive")
    try:
        asyncio.run(monitor(args))
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
