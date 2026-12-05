"""Monitor FTMS Indoor Bike Data over Bluetooth, without Home Assistant or TCP."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path
import sys

from bleak import BleakScanner
from bleak.exc import BleakError

# Import the same transport and FTMS code without loading Home Assistant.
sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "wahoo_wftnp")
)
from client.bluetooth import BluetoothFTMSClient
from client.ftms import FTMS_SERVICE_UUID, INDOOR_BIKE_DATA_UUID, parse_indoor_bike_data


async def find_device(identifier: str | None):
    print("Scanning for Bluetooth FTMS trainers...", flush=True)
    discovered = await BleakScanner.discover(
        timeout=10, return_adv=True, service_uuids=[str(FTMS_SERVICE_UUID)]
    )
    matches = []
    for device, advertisement in discovered.values():
        name = advertisement.local_name or device.name or "Unnamed FTMS device"
        print(f"  {name}: {device.address}", flush=True)
        if identifier is None or identifier.casefold() in {
            name.casefold(),
            (device.name or "").casefold(),
            device.address.casefold(),
        }:
            matches.append(device)
    if not matches:
        raise RuntimeError(
            "No matching FTMS trainer found. Check Bluetooth and trainer power."
        )
    if len(matches) > 1:
        raise RuntimeError("Multiple trainers found. Supply one exact name or address.")
    return matches[0]


async def monitor(args: argparse.Namespace) -> None:
    device = await find_device(args.device)
    disconnected = asyncio.Event()
    loop = asyncio.get_running_loop()
    last_update = loop.time()
    update_count = 0

    def on_notify(char_uuid, value: bytes) -> None:
        nonlocal update_count, last_update
        if char_uuid != INDOOR_BIKE_DATA_UUID:
            return
        update_count += 1
        last_update = loop.time()
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            data = parse_indoor_bike_data(value)
            print(f"{timestamp} {data} raw={value.hex()}", flush=True)
        except ValueError as error:
            print(f"{timestamp} {error}; raw={value.hex()}", flush=True)

    print(
        f"Connecting to {device.name or device.address} over Bluetooth...", flush=True
    )
    client = BluetoothFTMSClient(lambda: device, disconnected.set)
    client.set_notification_callback(on_notify)
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        await asyncio.wait_for(client.ftms_init(), timeout=10)
        print(f"Supported sensors: {sorted(client.supported_sensors)}", flush=True)
        print(f"Supported controls: {sorted(client.capabilities.settings)}", flush=True)
        ranges = (
            {"target_power": client.capabilities.power_range}
            if client.capabilities.power_range is not None
            else {}
        )
        print(f"Supported ranges: {ranges}", flush=True)
        print(
            "Monitoring Bluetooth Indoor Bike Data only; no control-point subscription, "
            "control commands or TCP connection. Every packet is printed. "
            "Keep Zwift on Wi-Fi/Direct Connect and pedal to check both streams. "
            "Ctrl-C disconnects.",
            flush=True,
        )
        deadline = loop.time() + args.duration
        while (remaining := deadline - loop.time()) > 0:
            try:
                await asyncio.wait_for(disconnected.wait(), timeout=min(10, remaining))
            except asyncio.TimeoutError:
                await client.check_connection()
                quiet = loop.time() - last_update
                if quiet >= 10:
                    print(
                        f"No Indoor Bike Data for {quiet:.0f}s; Bluetooth connected=True; "
                        f"packets received={update_count}.",
                        flush=True,
                    )
            else:
                raise RuntimeError("Trainer disconnected the Bluetooth monitor.")
    finally:
        await client.close()
        print(
            f"Monitor finished; received {update_count} Indoor Bike Data packets.",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "device", nargs="?", help="Exact Bluetooth name or address (UUID on macOS)"
    )
    parser.add_argument(
        "--duration", type=float, default=120, help="Monitoring seconds (default: 120)"
    )
    args = parser.parse_args()
    if args.duration <= 0:
        parser.error("--duration must be positive")
    try:
        asyncio.run(monitor(args))
    except KeyboardInterrupt:
        pass
    except (BleakError, OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
