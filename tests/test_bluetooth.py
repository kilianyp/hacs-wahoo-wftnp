"""Exercise real FTMS commands through a fake Bluetooth GATT connection."""

from __future__ import annotations

import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wahoo_wftnp.client.ftms import (
    FTMS_CONTROL_POINT_UUID,
    FTMS_FEATURE_UUID,
    FTMS_SERVICE_UUID,
    INDOOR_BIKE_DATA_UUID,
    SUPPORTED_POWER_RANGE_UUID,
)
from custom_components.wahoo_wftnp.client import ControlCapabilities
from custom_components.wahoo_wftnp.const import CONF_ADDRESS, CONF_NAME, DOMAIN
from custom_components.wahoo_wftnp.coordinator import WahooKickrCoordinator

pytestmark = pytest.mark.asyncio
ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest.fixture
async def bluetooth_backend(hass):
    callbacks = {}
    client = MagicMock()
    client.is_connected = True
    client.disconnect = AsyncMock()
    characteristics = [
        SimpleNamespace(
            uuid=str(FTMS_CONTROL_POINT_UUID), properties=["write", "indicate"]
        ),
        SimpleNamespace(uuid=str(INDOOR_BIKE_DATA_UUID), properties=["notify"]),
        SimpleNamespace(uuid=str(FTMS_FEATURE_UUID), properties=["read"]),
        SimpleNamespace(uuid=str(SUPPORTED_POWER_RANGE_UUID), properties=["read"]),
    ]
    chars = {char.uuid: char for char in characteristics}
    service = SimpleNamespace(
        uuid=str(FTMS_SERVICE_UUID), characteristics=characteristics
    )
    client.services.__iter__.return_value = [service]
    client.services.get_service.return_value = service
    client.services.get_characteristic.side_effect = lambda value: chars.get(
        normalize_uuid_str(str(value))
    )
    service.get_characteristic = client.services.get_characteristic

    values = {
        str(FTMS_FEATURE_UUID): struct.pack(
            "<II", (1 << 1) | (1 << 14), (1 << 3) | (1 << 13)
        ),
        str(SUPPORTED_POWER_RANGE_UUID): struct.pack("<hhH", 0, 2200, 1),
    }

    async def read(characteristic, **kwargs):
        return values[getattr(characteristic, "uuid", str(characteristic))]

    client.read_gatt_char = AsyncMock(side_effect=read)

    async def subscribe(uuid, callback):
        callbacks[normalize_uuid_str(getattr(uuid, "uuid", uuid))] = callback

    async def write(uuid, value, response):
        uuid = normalize_uuid_str(uuid)
        assert uuid == str(FTMS_CONTROL_POINT_UUID)
        assert response is True
        callbacks[uuid](None, bytearray((0x80, value[0], 0x01)))

    client.start_notify = AsyncMock(side_effect=subscribe)
    client.write_gatt_char = AsyncMock(side_effect=write)
    device = SimpleNamespace(address=ADDRESS, name="KICKR CORE")

    async def establish(*args, **kwargs):
        client.is_connected = True
        return client

    with (
        patch(
            "homeassistant.components.bluetooth.async_ble_device_from_address",
            return_value=device,
        ) as resolve,
        patch(
            "custom_components.wahoo_wftnp.client.bluetooth.establish_connection",
            new=AsyncMock(side_effect=establish),
        ) as connect,
        patch(
            "custom_components.wahoo_wftnp.coordinator.WFTNPClient.connect",
            side_effect=AssertionError("Bluetooth must not open TCP"),
        ),
    ):

        async def disconnect():
            client.is_connected = False
            connect.call_args.kwargs["disconnected_callback"](client)

        client.disconnect.side_effect = disconnect
        yield SimpleNamespace(
            client=client,
            callbacks=callbacks,
            connect=connect,
            resolve=resolve,
            values=values,
        )


@pytest.fixture
async def trainer(hass, bluetooth_backend):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Trainer",
        data={
            CONF_ADDRESS: ADDRESS,
            CONF_NAME: "Trainer",
            "sensor_connection": "bluetooth",
            "control_connection": "bluetooth",
        },
    )
    coordinator = WahooKickrCoordinator(hass, entry)
    await coordinator.async_setup()
    try:
        yield SimpleNamespace(coordinator=coordinator, **vars(bluetooth_backend))
    finally:
        await coordinator.async_shutdown()
        await hass.async_block_till_done()


async def test_monitoring_and_health_checks_do_not_request_control(hass, trainer):
    await trainer.coordinator._async_update_data()
    assert set(trainer.callbacks) == {str(INDOOR_BIKE_DATA_UUID)}
    trainer.client.write_gatt_char.assert_not_awaited()
    trainer.resolve.assert_called_with(hass, ADDRESS, connectable=True)

    trainer.callbacks[str(INDOOR_BIKE_DATA_UUID)](
        None, bytearray(struct.pack("<HHHh", 0x44, 2500, 180, 200))
    )
    await hass.async_block_till_done()
    assert trainer.coordinator.data["speed_kmh"] == 25.0
    assert trainer.coordinator.data["cadence_rpm"] == 90.0
    assert trainer.coordinator.data["power_w"] == 200.0


@pytest.mark.parametrize(
    "method,args,expected",
    [
        ("async_request_control", (), [b"\x00"]),
        ("async_reset", (), [b"\x00", b"\x01"]),
        ("async_start_training", (), [b"\x00", b"\x07"]),
        ("async_stop_training", (), [b"\x00", b"\x08\x01"]),
        ("async_set_erg_watts", (200,), [b"\x00", b"\x07", b"\x05\xc8\x00"]),
        (
            "async_set_grade",
            (3.5,),
            [b"\x00", b"\x07", b"\x11" + struct.pack("<hhBB", 0, 350, 40, 51)],
        ),
    ],
)
async def test_explicit_control_actions_send_shared_ftms_commands(
    trainer, method, args, expected
):
    trainer.client.write_gatt_char.assert_not_awaited()
    assert str(FTMS_CONTROL_POINT_UUID) not in trainer.callbacks
    await getattr(trainer.coordinator, method)(*args)
    assert str(FTMS_CONTROL_POINT_UUID) in trainer.callbacks
    assert [
        call.args[1] for call in trainer.client.write_gatt_char.await_args_list
    ] == expected


async def test_each_action_reacquires_control_without_resubscribing(trainer):
    await trainer.coordinator.async_set_erg_watts(100)
    await trainer.coordinator.async_set_erg_watts(200)
    trainer.connect.assert_awaited_once()
    trainer.client.disconnect.assert_not_awaited()
    writes = [call.args[1] for call in trainer.client.write_gatt_char.await_args_list]
    assert writes.count(b"\x00") == 2
    assert (
        sum(
            getattr(call.args[0], "uuid", call.args[0]) == str(FTMS_CONTROL_POINT_UUID)
            for call in trainer.client.start_notify.await_args_list
        )
        == 1
    )


async def test_reconnect_returns_to_monitoring_and_resubscribes_control_only_on_action(
    trainer,
):
    await trainer.coordinator.async_request_control()
    trainer.client.write_gatt_char.reset_mock()
    trainer.client.is_connected = False
    trainer.connect.call_args.kwargs["disconnected_callback"](trainer.client)
    assert not trainer.coordinator.is_connected
    assert not trainer.coordinator.last_update_success

    trainer.callbacks.clear()
    trainer.client.is_connected = True
    await trainer.coordinator._async_update_data()
    assert trainer.coordinator.is_connected
    assert set(trainer.callbacks) == {str(INDOOR_BIKE_DATA_UUID)}
    trainer.client.write_gatt_char.assert_not_awaited()
    await trainer.coordinator.async_request_control()
    assert str(FTMS_CONTROL_POINT_UUID) in trainer.callbacks
    assert trainer.connect.await_count == 2


async def test_failed_data_subscription_prevents_all_control_writes(trainer):
    await trainer.coordinator.async_disconnect()
    trainer.client.start_notify.side_effect = BleakError("subscription failed")
    with pytest.raises(BleakError, match="subscription failed"):
        await trainer.coordinator.async_connect()
    trainer.client.write_gatt_char.assert_not_awaited()


async def test_failed_control_subscription_prevents_all_control_writes(trainer):
    trainer.client.start_notify.side_effect = BleakError("subscription failed")
    with pytest.raises(BleakError, match="subscription failed"):
        await trainer.coordinator.async_set_erg_watts(200)
    trainer.client.write_gatt_char.assert_not_awaited()
    assert trainer.coordinator.is_connected


async def test_refused_control_does_not_send_training_or_power_commands(trainer):
    async def refuse(uuid, value, response):
        trainer.callbacks[normalize_uuid_str(uuid)](
            None, bytearray((0x80, value[0], 0x05))
        )

    trainer.client.write_gatt_char.side_effect = refuse
    with pytest.raises(RuntimeError, match="CONTROL_NOT_PERMITTED"):
        await trainer.coordinator.async_set_erg_watts(200)
    assert [
        call.args[1] for call in trainer.client.write_gatt_char.await_args_list
    ] == [b"\x00"]


async def test_manual_disconnect_stops_reconnect_until_switch_is_enabled(trainer):
    await trainer.coordinator.async_disconnect()
    await trainer.coordinator._async_update_data()
    assert trainer.coordinator.is_manually_disconnected
    assert trainer.connect.await_count == 1
    trainer.client.disconnect.assert_awaited_once()
    await trainer.coordinator.async_connect()
    assert not trainer.coordinator.is_manually_disconnected
    assert trainer.connect.await_count == 2
    trainer.client.write_gatt_char.assert_not_awaited()


async def test_discovers_capabilities_and_accepts_power_above_600_w(trainer):
    capabilities = trainer.coordinator._client.capabilities
    assert capabilities.settings == frozenset(
        {"target_power", "indoor_bike_simulation"}
    )
    assert capabilities.power_range == (0, 2200, 1)
    assert trainer.coordinator._client.supported_sensors == frozenset(
        {"speed_kmh", "cadence_rpm", "power_w"}
    )
    await trainer.coordinator.async_set_erg_watts(1000)
    assert trainer.client.write_gatt_char.await_args.args[1] == b"\x05" + struct.pack(
        "<h", 1000
    )


@pytest.mark.parametrize("watts", [-1, 2201])
async def test_power_outside_advertised_range_does_not_request_control(trainer, watts):
    with pytest.raises(RuntimeError, match="between 0 and 2200 W"):
        await trainer.coordinator.async_set_erg_watts(watts)
    trainer.client.write_gatt_char.assert_not_awaited()


async def test_power_step_is_checked_before_requesting_control(trainer):
    await trainer.coordinator.async_disconnect()
    trainer.values[str(SUPPORTED_POWER_RANGE_UUID)] = struct.pack("<hhH", 0, 2200, 5)
    await trainer.coordinator.async_connect()
    with pytest.raises(RuntimeError, match="5 W steps"):
        await trainer.coordinator.async_set_erg_watts(201)
    trainer.client.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize(
    "method,value", [("async_set_erg_watts", 200), ("async_set_grade", 3.5)]
)
async def test_unsupported_setting_does_not_request_control(trainer, method, value):
    await trainer.coordinator.async_disconnect()
    trainer.values[str(FTMS_FEATURE_UUID)] = struct.pack("<II", 1 << 14, 0)
    await trainer.coordinator.async_connect()
    with pytest.raises(RuntimeError, match="does not support"):
        await getattr(trainer.coordinator, method)(value)
    trainer.client.write_gatt_char.assert_not_awaited()


async def test_initial_zero_repeated_and_nonzero_to_zero_packets_all_update(
    hass, trainer
):
    callback = trainer.callbacks[str(INDOOR_BIKE_DATA_UUID)]
    with patch.object(
        trainer.coordinator,
        "async_set_updated_data",
        wraps=trainer.coordinator.async_set_updated_data,
    ) as publish:
        for values in [(0, 0, 0), (2500, 180, 200), (2500, 180, 200), (0, 0, 0)]:
            callback(None, bytearray(struct.pack("<HHHh", 0x44, *values)))
            await hass.async_block_till_done()
        assert publish.call_count == 4
    assert trainer.coordinator.data["speed_kmh"] == 0
    assert trainer.coordinator.data["cadence_rpm"] == 0
    assert trainer.coordinator.data["power_w"] == 0


async def test_notifications_from_closed_connection_are_ignored(hass, trainer):
    callback = trainer.callbacks[str(INDOOR_BIKE_DATA_UUID)]
    await trainer.coordinator.async_disconnect()
    callback(None, bytearray(struct.pack("<HHHh", 0x44, 2500, 180, 200)))
    await hass.async_block_till_done()
    assert trainer.coordinator.data is None


@pytest.fixture
async def split_trainer(hass, bluetooth_backend, request):
    sensors, control = request.param
    tcp = SimpleNamespace(
        connect=AsyncMock(),
        close=AsyncMock(),
        ftms_init=AsyncMock(),
        discover_services=AsyncMock(return_value=[]),
        check_connection=AsyncMock(),
        capabilities=ControlCapabilities(
            frozenset({"target_power", "indoor_bike_simulation"}), (0, 2200, 1)
        ),
        read_device_information=AsyncMock(return_value=(None, None)),
        set_data_callback=MagicMock(),
        request_control=AsyncMock(),
        start_training=AsyncMock(),
        stop_training=AsyncMock(),
        reset=AsyncMock(),
        set_erg_watts=AsyncMock(),
        set_grade=AsyncMock(),
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Trainer",
        data={
            CONF_ADDRESS: ADDRESS,
            CONF_NAME: "Trainer",
            "host": "trainer.local",
            "port": 36866,
            "sensor_connection": sensors,
            "control_connection": control,
        },
    )
    with patch(
        "custom_components.wahoo_wftnp.coordinator.WFTNPClient", return_value=tcp
    ):
        coordinator = WahooKickrCoordinator(hass, entry)
        await coordinator.async_setup()
        try:
            yield SimpleNamespace(
                coordinator=coordinator, tcp=tcp, ble=bluetooth_backend
            )
        finally:
            await coordinator.async_shutdown()
            await hass.async_block_till_done()


@pytest.mark.parametrize("split_trainer", [("bluetooth", "tcp")], indirect=True)
async def test_bluetooth_sensors_do_not_open_tcp_until_an_explicit_action(
    split_trainer,
):
    trainer = split_trainer
    await trainer.coordinator._async_update_data()
    trainer.tcp.connect.assert_not_awaited()
    await trainer.coordinator.async_set_erg_watts(200)
    trainer.tcp.connect.assert_awaited_once_with()
    trainer.tcp.ftms_init.assert_awaited_once_with(
        subscribe_indoor_bike_data=False, subscribe_status=False
    )
    trainer.tcp.set_erg_watts.assert_awaited_once_with(200)
    await trainer.coordinator.async_set_erg_watts(250)
    trainer.tcp.connect.assert_awaited_once_with()
    assert trainer.tcp.ftms_init.await_count == 1
    assert trainer.tcp.request_control.await_count == 2
    assert trainer.tcp.set_erg_watts.await_count == 2
    trainer.tcp.set_erg_watts.assert_awaited_with(250)
    trainer.tcp.close.assert_not_awaited()
    await trainer.coordinator.async_stop_training()
    trainer.tcp.close.assert_awaited_once()
    assert trainer.coordinator.is_connected
    await trainer.coordinator._async_update_data()
    assert trainer.tcp.connect.await_count == 1
    trainer.ble.client.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize("split_trainer", [("bluetooth", "tcp")], indirect=True)
async def test_failed_tcp_control_is_released_without_interrupting_bluetooth_sensors(
    split_trainer,
):
    from custom_components.wahoo_wftnp.client.ftms import FTMSError

    trainer = split_trainer
    trainer.tcp.request_control.side_effect = FTMSError("refused")
    with pytest.raises(RuntimeError, match="refused"):
        await trainer.coordinator.async_set_erg_watts(200)
    trainer.tcp.close.assert_awaited_once()
    trainer.tcp.set_erg_watts.assert_not_awaited()
    assert trainer.coordinator.is_connected
    await trainer.coordinator._async_update_data()
    assert trainer.tcp.connect.await_count == 1


@pytest.mark.parametrize("split_trainer", [("tcp", "bluetooth")], indirect=True)
async def test_tcp_sensors_do_not_open_bluetooth_until_an_explicit_action(
    split_trainer,
):
    trainer = split_trainer
    trainer.ble.connect.assert_not_awaited()
    await trainer.coordinator.async_request_control()
    trainer.ble.connect.assert_awaited_once()
    assert str(FTMS_CONTROL_POINT_UUID) in trainer.ble.callbacks
    await trainer.coordinator.async_set_erg_watts(200)
    trainer.ble.connect.assert_awaited_once()
    trainer.ble.client.disconnect.assert_not_awaited()
    await trainer.coordinator.async_stop_training()
    trainer.ble.client.disconnect.assert_awaited_once()
    assert trainer.coordinator.is_connected
    await trainer.coordinator._async_update_data()
    assert trainer.ble.connect.await_count == 1
    assert trainer.tcp.connect.await_count == 1


@pytest.mark.parametrize("split_trainer", [("tcp", "bluetooth")], indirect=True)
async def test_control_disconnect_does_not_reconnect_until_an_explicit_action(
    split_trainer,
):
    trainer = split_trainer
    await trainer.coordinator.async_request_control()
    trainer.ble.connect.call_args.kwargs["disconnected_callback"](trainer.ble.client)
    assert trainer.coordinator.is_connected
    await trainer.coordinator._async_update_data()
    assert trainer.ble.connect.await_count == 1
    await trainer.coordinator.async_request_control()
    assert trainer.ble.connect.await_count == 2
