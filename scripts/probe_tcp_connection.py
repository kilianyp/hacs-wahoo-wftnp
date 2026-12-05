"""Hold a bare TCP connection without sending any application data."""

import argparse
from datetime import datetime
import select
import socket
import time


def report(message: str) -> None:
    print(
        f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--port", type=int, default=36866)
    parser.add_argument("--duration", type=float, default=300)
    args = parser.parse_args()
    if args.duration <= 0:
        parser.error("--duration must be positive")

    received = 0
    try:
        with socket.create_connection((args.host, args.port), timeout=10) as connection:
            report(
                f"CONNECTED to {args.host}:{args.port}; sending zero application bytes. "
                "No discovery, subscriptions or control commands. "
                "Disconnect and reconnect the trainer in Zwift over Wi-Fi now. "
                "Ctrl-C releases this socket."
            )
            deadline = time.monotonic() + args.duration
            while (remaining := deadline - time.monotonic()) > 0:
                readable, _, _ = select.select([connection], [], [], min(10, remaining))
                if readable:
                    data = connection.recv(4096)
                    if not data:
                        report(
                            "Trainer closed the TCP connection; the probe is no longer holding it."
                        )
                        return
                    received += len(data)
                    report(f"Unsolicited data received: {data.hex()}")
                else:
                    report(
                        f"Socket open; application bytes sent=0, received={received}"
                    )
    except KeyboardInterrupt:
        pass
    except OSError as error:
        parser.exit(1, f"Connection error: {error}\n")
    finally:
        report("Probe finished; socket released.")


if __name__ == "__main__":
    main()
