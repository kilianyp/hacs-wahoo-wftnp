# Wahoo Kickr Core Home Assistant Integration (Custom)

This repository contains a custom Home Assistant integration for a Wahoo KICKR CORE trainer using Bluetooth FTMS or WFTNP over TCP.

## Important notes

- This integration is largely AI-generated.
- I do not take any responsibility for damage of any kind. Use at your own risk.
- Tested with KICKR CORE V2 over Wi-Fi and Bluetooth.

## What it does

- Discovers trainers over Bluetooth and WFTNP on the LAN.
- Exposes sensors for speed, cadence, and power.
- Provides services for ERG and grade control, plus basic control point actions.
- Monitors over Bluetooth alongside Zwift or another training app; requests control only for explicit control actions.

![alt text](image.png)

## Devices (WiFi-capable)

At the time of this writing (late 2025) WFTNP is available on a wide range of indoor trainers from different manufacturers. The table below lists some of them:

| Brand | Model | WiFi |
| --- | --- | --- |
| Elite | Justo 2 | Y |
| Elite | Avanti | Y |
| JetBlack | Victory | Y |
| Tacx | Neo 3M | Y |
| Wahoo | KICKR V6 | Y |
| Wahoo | KICKR BIKE V2 | Y |
| Wahoo | KICKR MOVE | Y |
| Wahoo | KICKR BIKE SHIFT | Y |
| Wahoo | KICKR CORE V2 | Y |

## Installation (custom component)

1. Copy `custom_components/wahoo_wftnp` into your Home Assistant config directory.
2. Restart Home Assistant.
3. Add the integration via Settings -> Devices & Services.

## Installation (HACS)

1. In Home Assistant, go to HACS -> Integrations.
2. Open the three‑dot menu and choose “Custom repositories”.
3. Add this repository URL and select category “Integration”:

```
https://github.com/kilianyp/wahoo-wftnp
```

4. Install “Wahoo Kickr Core” from HACS.
5. Restart Home Assistant.
6. Add the integration via Settings -> Devices & Services.

## Configuration

### Initial setup

Choose **Sensor connection** and **Control connection** independently:

| Sensors | Control | Behavior |
| --- | --- | --- |
| **Bluetooth** | **Bluetooth** | **Recommended when Bluetooth is available.** Reuses the open sensor connection for control actions and allows background monitoring alongside a training app. |
| Wi-Fi / TCP | Wi-Fi / TCP | One TCP connection for monitoring and explicit control actions; no Bluetooth required. |
| Bluetooth | Wi-Fi / TCP | Bluetooth monitoring; TCP opens only when a control action is called. |
| Wi-Fi / TCP | Bluetooth | TCP monitoring; Bluetooth opens only when a control action is called. |

Select or enter each endpoint required by your choices. Bluetooth uses trainers
found by Home Assistant and needs a Bluetooth adapter or an active Bluetooth
proxy nearby. It is only set up when either connection uses Bluetooth. Wi-Fi /
TCP works without Bluetooth. Discovery notifications also offer setup directly,
with a choice of control connection.

For Wi-Fi / TCP manual setup:

- `host`: Hostname or IP address of the trainer.
- `port`: TCP port used by WFTNP. Default: `5555`; discovery uses the advertised port.
- `name`: Friendly device name shown in Home Assistant.

Startup, health checks and sensor reconnects only monitor data. Calling
`request_control`, `set_erg_watts`, `set_grade`, `reset`, `start_training` or
`stop_training` requests trainer control for that action. ERG and grade actions
also start training. An explicit control action can compete with your training
app; background monitoring does not request control.

With the recommended Bluetooth/Bluetooth setup, monitoring keeps the connection
open, so control actions do not need to establish another connection. The first
control action enables control-point notifications; subsequent actions reuse that
subscription. Every action still requests control and waits for trainer responses.
Command latency depends on the trainer and adapter or proxy and has not been measured.

When sensors and control use different transports, the control connection opens
on the first action, then stays open and is reused by later actions. Connection
setup and capability discovery add latency to that first action, including after
a disconnect or release. `stop_training` and `reset`
release that separate connection while sensor monitoring continues. Failed
control attempts also release it. Background refreshes never reconnect a separate
control connection. The Connection switch closes both connections.

For a mixed-transport setup, an explicit `request_control` call can prepare the
connection before time-sensitive ERG or grade changes. It also takes control, so
use it when intentionally starting an integration-controlled session. Keeping a
TCP connection open in the background would reintroduce the training-app conflict
observed on the KICKR CORE V2, even without requesting control.

Bluetooth and TCP use the same FTMS implementation for capability discovery,
sensor decoding and control commands. Both transports
check advertised ERG/simulation support and power limits before requesting control;
unsupported actions and power values outside the reported range or step are rejected.
Capability discovery and notification subscriptions do not request control.

On the tested KICKR CORE V2, even a TCP connection with no subscriptions prevents
Zwift from connecting over Wi-Fi. Select **Bluetooth sensors** for background
monitoring alongside Zwift. A TCP control session can block Zwift until you stop
training, reset, or turn the Connection switch off.

This setup stores explicit sensor and control choices. Re-add entries created
before these choices were introduced; older configurations are not migrated.
Keep previous TCP entries disabled while setting up a replacement, since their
connection alone can cause the conflict. Changing either connection choice also
requires re-adding the entry.

### Options

After setup, open the integration's options to tune update behavior:

- `sleep_timeout` (seconds, default `10`): If speed, cadence, and power stay at `0` for this duration, the trainer is treated as sleeping.
- `last_seen_interval` (seconds, default `60`): While sleeping, how often `last_seen` is refreshed.
- `update_throttle` (seconds, default `0`): Minimum time between active sensor publishes. `0` disables throttling.

Higher `update_throttle` values reduce state churn and database growth at the cost of less frequent updates.

The integration also exposes a diagnostic `Connection` switch in the device UI so you can manually disconnect/reconnect without changing options.

## Docker on macOS note

If you run Home Assistant in Docker on macOS, mDNS discovery may not work. Use manual setup and consider a host-side TCP forward (e.g., socat) to reach the trainer.

## Credits

- **elfrances** — the [unofficial Wahoo Fitness TNP / DIRCON specification](https://github.com/elfrances/wahoo-fitness-tnp), which provided the protocol foundation for the original TCP implementation.
- **Sergey Dudanov and the FTMS project contributors** — the upstream [hassio-ftms integration](https://github.com/dudanov/hassio-ftms) and [python-pyftms library](https://github.com/dudanov/python-pyftms).
- **[michaelw](https://github.com/michaelw)** — the [hassio-ftms](https://github.com/michaelw/hassio-ftms) and [python-pyftms](https://github.com/michaelw/python-pyftms) forks, reviewed for Bluetooth monitoring alongside a training app and KICKR interoperability.

## Development

### TCP checks without Home Assistant

The protocol tests use a local fake trainer and the integration's actual TCP client:

```bash
python3 -m pip install zeroconf
python3 -m unittest discover -s tests -p test_wftnp.py -v
```

To test a real trainer, disable the Home Assistant integration first, then run
the monitor:

```bash
# Discover the trainer and monitor for two minutes
python3 scripts/monitor_trainer.py

# Or specify its address, port and duration
python3 scripts/monitor_trainer.py kickr.local --port 36866 --duration 300
```

The monitor subscribes only to Indoor Bike Data and prints incoming sensor values.
While it is running, try connecting Zwift or another training app and pedaling.
Then repeat with the training app connected before starting the monitor. Check
that the app can control the trainer while sensor updates continue. The monitor
sends no control commands; Ctrl-C disconnects it.

### Bluetooth check without Home Assistant

This probe uses the integration's Bluetooth transport and shared FTMS implementation
without loading Home Assistant. It prints supported sensors, ERG/simulation controls
and the power range, then every Indoor Bike Data packet, including unchanged and
zero values. It subscribes only to Indoor Bike Data, sends no control commands and
opens no TCP connection. It also reports stalled data and disconnects.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install bleak bleak-retry-connector==4.7.1
.venv/bin/python -m unittest discover -s tests -p test_bluetooth_monitor.py -v

# Discover FTMS trainers and monitor for 30 minutes
.venv/bin/python scripts/monitor_bluetooth.py --duration 1800

# If several trainers are found, select an exact name or the printed address
.venv/bin/python scripts/monitor_bluetooth.py "KICKR CORE 8495" --duration 1800
```

On macOS, the Bluetooth address is a system-assigned UUID. Allow Bluetooth
access for the app running the script if prompted.

Keep the Home Assistant integration disabled and stop the TCP monitor. With
Zwift using Wi-Fi/Direct Connect, pedal and check that both Zwift and the
Bluetooth monitor keep receiving data. Also test starting the monitor before
connecting Zwift. Ctrl-C closes the Bluetooth connection.

### Formatting

Ruff formatting is configured via `pyproject.toml`.

```bash
# Apply formatting
make format

# Validate formatting (CI-friendly)
make format-check

# Install Git pre-commit hooks
make precommit-install

# Run hooks manually across all tracked files
make precommit-run
```

The pre-commit hooks use your local `ruff` binary (`language: system`), so hook behavior and Ruff version stay aligned automatically.
