"""Test the gridyard sensors."""

import logging
from collections.abc import Generator
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import (
    CannotConnect,
    CheckResult,
    DeviceError,
    DeviceInfo,
    FirmwareTooOld,
    GridyardError,
    InvalidAuth,
    Quality,
    SelfCheck,
    SessionLost,
    State,
    Value,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.gridyard.const import DOMAIN, UPDATE_INTERVAL

from . import setup_integration
from .conftest import DEVICE_ID, profile_values

ENERGY_IMPORT = "sensor.sm_6789ab_energy_import"
POWER = "sensor.sm_6789ab_power"
POWER_L1 = "sensor.sm_6789ab_power_l1"
POWER_IMPORT = "sensor.sm_6789ab_power_import"
METER_STATE = "sensor.sm_6789ab_meter"
QUALITY = "sensor.sm_6789ab_data_quality"
PROFILE = "sensor.sm_6789ab_meter_profile"
RSSI = "sensor.sm_6789ab_wi_fi_signal"
SELF_CHECK = "sensor.sm_6789ab_self_check"
WIFI = "sensor.sm_6789ab_wi_fi_network"


def value_sensors(
    entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> list[er.RegistryEntry]:
    """Return the sensors of meter values: no entity category."""
    return [
        entity
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.entity_category is None
    ]


@pytest.fixture(autouse=True)
def only_sensors() -> Generator[None]:
    """Load only the sensor platform."""
    with patch("custom_components.gridyard.PLATFORMS", [Platform.SENSOR]):
        yield


async def next_update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move time to the next poll of the coordinator."""
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def with_quality(state: State, quality: Quality) -> State:
    """Return state with another record quality."""
    return replace(state, record=replace(state.record, quality=quality))


@pytest.mark.usefixtures("mock_gridyard_client", "entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the value sensors of the state example and the diagnostic sensors."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the device shows the meter model of the active profile."""
    await setup_integration(hass, mock_config_entry)

    mock_gridyard_client.profiles.assert_not_called()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.manufacturer == "gridyard"
    assert device.model == "eBZ DD3"
    assert device.model_id == "sml-ebz-dd3"
    assert device.sw_version == "v0.5.0"
    assert device.name == "SM-6789AB"


async def test_device_without_profile(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    device_without_profile: AsyncMock,
) -> None:
    """Test a device without profile and live record loads without value sensors."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not value_sensors(entity_registry, mock_config_entry)
    assert hass.states.get(METER_STATE).state == "valid"
    assert hass.states.get(QUALITY).state == STATE_UNKNOWN
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN
    device_without_profile.profiles.assert_not_called()


@pytest.mark.parametrize(
    "quality", [Quality.STALE, Quality.UNAVAILABLE, Quality.INVALID, Quality.UNKNOWN]
)
async def test_unusable_quality(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    quality: Quality,
) -> None:
    """Test sensors are unavailable when the record must not be used."""
    await setup_integration(hass, mock_config_entry)
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = with_quality(state, quality)

    await next_update(hass, freezer)

    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE
    assert hass.states.get(POWER_L1).state == STATE_UNAVAILABLE


async def test_update_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test sensors are unavailable while the device does not answer."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"

    mock_gridyard_client.state.side_effect = CannotConnect("refused")
    await next_update(hass, freezer)

    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE

    mock_gridyard_client.state.side_effect = None
    await next_update(hass, freezer)

    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert mock_gridyard_client.state.await_count == 3


async def test_sensors_before_first_record(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test every value of the profile has a sensor before the meter sends any."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.profile_values.side_effect = [profile_values(state)]
    mock_gridyard_client.state.return_value = replace(state, record=None)
    await setup_integration(hass, mock_config_entry)

    assert len(value_sensors(entity_registry, mock_config_entry)) == 11
    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE

    mock_gridyard_client.state.return_value = state
    await next_update(hass, freezer)

    assert len(value_sensors(entity_registry, mock_config_entry)) == 11
    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"


async def test_value_not_sent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a value the profile reads but the meter does not send is unavailable."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.profile_values.side_effect = [profile_values(state)]
    mock_gridyard_client.state.return_value = with_values(
        state, ("energy_import", 0, "123456789e-1")
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert hass.states.get(POWER).state == STATE_UNAVAILABLE
    assert hass.states.get(POWER_L1).state == STATE_UNAVAILABLE


async def test_sensors_after_firmware_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test new firmware is asked for the profile again, also after a failed try.

    The sensors of further values appear without a reload.
    """
    state = mock_gridyard_client.state.return_value
    read = profile_values(state)
    mock_gridyard_client.state.return_value = with_values(
        state, ("energy_import", 0, "123456789e-1")
    )
    mock_gridyard_client.profile_values.side_effect = FirmwareTooOld("profile-values")
    await setup_integration(hass, mock_config_entry)
    assert len(value_sensors(entity_registry, mock_config_entry)) == 1
    await next_update(hass, freezer)
    assert mock_gridyard_client.profile_values.await_count == 1

    mock_gridyard_client.state.return_value = replace(
        mock_gridyard_client.state.return_value, firmware="v0.6.0"
    )
    mock_gridyard_client.profile_values.side_effect = [CannotConnect("refused"), read]
    await next_update(hass, freezer)
    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE

    await next_update(hass, freezer)

    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert len(value_sensors(entity_registry, mock_config_entry)) == 11
    assert mock_gridyard_client.profile_values.await_count == 3
    assert mock_gridyard_client.device_info.await_count == 1


async def test_sensors_for_added_values(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test values the device adds to the profile get a sensor when they appear.

    The list read on setup lacks them, for example until the meter is unlocked.
    """
    state = mock_gridyard_client.state.return_value
    locked = with_values(state, ("energy_import", 0, "123456789e-1"))
    mock_gridyard_client.profile_values.side_effect = [profile_values(locked)]
    mock_gridyard_client.state.return_value = locked
    await setup_integration(hass, mock_config_entry)
    assert len(value_sensors(entity_registry, mock_config_entry)) == 1

    mock_gridyard_client.state.return_value = state
    await next_update(hass, freezer)

    assert len(value_sensors(entity_registry, mock_config_entry)) == 11
    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert hass.states.get(POWER_L1).state != STATE_UNAVAILABLE

    mock_gridyard_client.state.return_value = locked
    await next_update(hass, freezer)

    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert hass.states.get(POWER_L1).state == STATE_UNAVAILABLE


async def test_record_of_other_profile_adds_no_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a record of another profile than the list adds no sensors to it."""
    state = mock_gridyard_client.state.return_value
    locked = with_values(state, ("energy_import", 0, "123456789e-1"))
    mock_gridyard_client.profile_values.side_effect = [profile_values(locked)]
    mock_gridyard_client.state.return_value = replace(
        state, record=replace(state.record, profile_id="sml-easymeter-q1a")
    )
    await setup_integration(hass, mock_config_entry)

    assert len(value_sensors(entity_registry, mock_config_entry)) == 1


@pytest.mark.parametrize(
    "error",
    [
        CannotConnect("refused"),
        SessionLost("profile-values: session lost again"),
        InvalidAuth("rejected"),
    ],
)
async def test_profile_values_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    error: Exception,
) -> None:
    """Test the setup is tried again when the connection fails at the list."""
    mock_gridyard_client.profile_values.side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "error",
    [
        GridyardError("profile-values: unexpected response: KeyError('q')"),
        DeviceError("profile-values: INTERNAL"),
    ],
)
async def test_broken_profile_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a broken list does not stop the readings: sensors follow the records."""
    mock_gridyard_client.profile_values.side_effect = error
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert "Cannot read which values the meter profile has" in caplog.text


async def test_broken_profile_values_after_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test new firmware with a broken list does not stop the readings either."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.profile_values.side_effect = GridyardError("unexpected")
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = replace(state, firmware="v0.6.0")
    await next_update(hass, freezer)

    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"
    assert mock_config_entry.runtime_data.device.firmware == "v0.6.0"


async def test_sensors_added_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test sensors appear with the first record if the firmware has no list."""
    mock_gridyard_client.profile_values.side_effect = FirmwareTooOld("profile-values")
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = State.from_json(
        load_json_object_fixture("state-without-record.json")
    )
    await setup_integration(hass, mock_config_entry)

    assert not value_sensors(entity_registry, mock_config_entry)

    mock_gridyard_client.state.return_value = state
    await next_update(hass, freezer)

    assert len(value_sensors(entity_registry, mock_config_entry)) == 11
    assert hass.states.get(ENERGY_IMPORT).state == "12345.6789"


@pytest.mark.usefixtures("mock_gridyard_client")
async def test_diagnostic_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test meter state, quality, mode, profile, Wi-Fi; the signal is off by default."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(METER_STATE).state == "valid"
    assert hass.states.get(QUALITY).state == "valid"
    assert hass.states.get("sensor.sm_6789ab_mode").state == "local"
    assert hass.states.get(PROFILE).state == "sml-ebz-dd3"
    assert hass.states.get(WIFI).state == "Heimnetz"
    for disabled in (RSSI, SELF_CHECK):
        assert hass.states.get(disabled) is None
        assert (
            entity_registry.async_get(disabled).disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("result", [None, *CheckResult])
async def test_self_check(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    result: CheckResult | None,
) -> None:
    """Test each result, unknown without a self-check or with a new result."""
    check = result and SelfCheck(
        result=result, tests={}, cause=None, factor=None, direction_bit=None
    )
    mock_gridyard_client.state.return_value = replace(
        mock_gridyard_client.state.return_value, check=check
    )

    await setup_integration(hass, mock_config_entry)

    known = result not in {None, CheckResult.UNKNOWN}
    expected = result.value if known else STATE_UNKNOWN
    assert hass.states.get(SELF_CHECK).state == expected


async def test_diagnostic_sensors_unknown_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test states the contract may add later show as unknown, not as an error."""
    state = mock_gridyard_client.state.return_value
    axes = {**state.axes, "meter": replace(state.axes["meter"], state="new_state")}
    mock_gridyard_client.state.return_value = replace(state, axes=axes, mode="new_mode")

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(METER_STATE).state == STATE_UNKNOWN
    assert hass.states.get("sensor.sm_6789ab_mode").state == STATE_UNKNOWN


def with_values(state: State, *values: tuple[str, int, str]) -> State:
    """Return state whose record has (quantity, phase, value) without tariff."""
    record = replace(
        state.record,
        values=tuple(Value(q, 0, p, Decimal(m)) for q, p, m in values),
    )
    return replace(state, record=record)


# (quantity, phase, value) of a meter without power, and the power it gives.
DERIVED_POWER = {
    "phases": (
        [("power", 1, "160.5"), ("power", 2, "-240"), ("power", 3, "82")],
        "2.5",
    ),
    "import-export": ([("power_import", 0, "0"), ("power_export", 0, "850")], "-850"),
}


@pytest.fixture(params=["profile-list", "older-firmware"])
def any_firmware(
    request: pytest.FixtureRequest, mock_gridyard_client: AsyncMock
) -> None:
    """Run a test with and without the list of the values the profile reads."""
    if request.param == "older-firmware":
        mock_gridyard_client.profile_values.side_effect = FirmwareTooOld("too old")


@pytest.mark.usefixtures("any_firmware")
@pytest.mark.parametrize("case", DERIVED_POWER.values(), ids=DERIVED_POWER.keys())
async def test_power_derived(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    case: tuple[list[tuple[str, int, str]], str],
) -> None:
    """Test a meter without power gets a power sensor from phases or import and export.

    It follows the values and is unavailable once one of them is missing.
    """
    values, power = case
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = with_values(state, *values)
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(POWER).state == power
    entity = er.async_get(hass).async_get(POWER)
    assert entity.unique_id == f"{DEVICE_ID}_power_0_0"
    assert hass.states.get(POWER).attributes["unit_of_measurement"] == "W"

    mock_gridyard_client.state.return_value = with_values(state, *values[1:])
    await next_update(hass, freezer)

    assert hass.states.get(POWER).state == STATE_UNAVAILABLE


async def test_power_missing_phase(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test two phases give no power sensor; the sum would be too small."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = with_values(
        state, ("power", 1, "160"), ("power", 2, "240")
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(POWER) is None
    assert hass.states.get(POWER_L1).state == "160"


async def test_power_import_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test import alone gives no power sensor; it would hide feeding in."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = with_values(
        state, ("power_import", 0, "300")
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(POWER) is None
    assert hass.states.get(POWER_IMPORT).state == "300"


@pytest.mark.usefixtures("mock_gridyard_client")
async def test_power_from_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the power the meter sends wins over the sum of its phases."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(POWER).state == "-432.1"
    assert len(value_sensors(entity_registry, mock_config_entry)) == 11


@pytest.mark.parametrize(
    ("wifi_ssid", "expected"),
    [
        (None, STATE_UNKNOWN),
        ("Caf\ufffd \ufffd", "Caf\ufffd \ufffd"),
        ("missing", STATE_UNKNOWN),
    ],
    ids=["none-stored", "replacement-character", "missing-field"],
)
async def test_wifi_ssid(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    wifi_ssid: str | None,
    expected: str,
) -> None:
    """Test no value without a stored Wi-Fi or from older firmware; U+FFFD stays."""
    data = load_json_object_fixture("device-info.json")
    if wifi_ssid == "missing":
        del data["wifi_ssid"]
    else:
        data["wifi_ssid"] = wifi_ssid
    mock_gridyard_client.device_info.return_value = DeviceInfo.from_json(data)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(WIFI).state == expected


async def test_wifi_ssid_not_logged(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test neither the integration nor the library writes the Wi-Fi name to the log."""
    for name in ("custom_components.gridyard", "gridyard"):
        caplog.set_level(logging.DEBUG, logger=name)
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.state.side_effect = CannotConnect("refused")
    await next_update(hass, freezer)

    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(("custom_components.gridyard", "gridyard"))
    ]
    assert ours
    assert not [message for message in ours if "Heimnetz" in message]


# (Periodically resetting, kWh after 0.5 kWh, an outage and 1 kWh more)
UTILITY_METER = {"counts-outage": (False, "1.5"), "default-loses-outage": (True, "0.5")}


# The meter schedules its next reset at midnight; the test ends before it.
@pytest.mark.parametrize("expected_lingering_timers", [True])
@pytest.mark.parametrize("case", UTILITY_METER.values(), ids=UTILITY_METER.keys())
async def test_utility_meter(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    case: tuple[bool, str],
) -> None:
    """Test a utility meter on Energy import, as the README sets it up for widgets.

    With Periodically resetting off it also counts the energy used while the device was
    offline, like the app; the default loses it.
    """
    periodically_resetting, used = case
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = with_values(
        state, ("energy_import", 0, "1000000")
    )
    await setup_integration(hass, mock_config_entry)
    meter = {
        "source": ENERGY_IMPORT,
        "cycle": "daily",
        "periodically_resetting": periodically_resetting,
    }
    assert await async_setup_component(
        hass, "utility_meter", {"utility_meter": {"today": meter}}
    )
    await hass.async_block_till_done()

    mock_gridyard_client.state.return_value = with_values(
        state, ("energy_import", 0, "1000500")
    )
    await next_update(hass, freezer)
    mock_gridyard_client.state.side_effect = CannotConnect("refused")
    await next_update(hass, freezer)
    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE
    mock_gridyard_client.state.side_effect = None
    mock_gridyard_client.state.return_value = with_values(
        state, ("energy_import", 0, "1001500")
    )
    await next_update(hass, freezer)

    today = hass.states.get("sensor.today")
    assert today.state == used
    assert today.attributes["unit_of_measurement"] == "kWh"
    assert today.attributes["device_class"] == "energy"
    assert today.attributes["state_class"] == "total_increasing"
