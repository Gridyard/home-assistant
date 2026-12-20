"""Test the gridyard sensors."""

from collections.abc import Generator
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import CannotConnect, Quality, State, Value
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.gridyard.const import DOMAIN, UPDATE_INTERVAL

from . import setup_integration
from .conftest import DEVICE_ID

ENERGY_IMPORT = "sensor.sm_6789ab_energy_import"
POWER = "sensor.sm_6789ab_power"
POWER_L1 = "sensor.sm_6789ab_power_l1"
METER_STATE = "sensor.sm_6789ab_meter"
QUALITY = "sensor.sm_6789ab_data_quality"
PROFILE = "sensor.sm_6789ab_meter_profile"
RSSI = "sensor.sm_6789ab_wi_fi_signal"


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


async def test_sensors_added_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test sensors appear once the device has its first record."""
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
    """Test meter state, quality, mode and profile; the signal is off by default."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(METER_STATE).state == "valid"
    assert hass.states.get(QUALITY).state == "valid"
    assert hass.states.get("sensor.sm_6789ab_mode").state == "local"
    assert hass.states.get(PROFILE).state == "sml-ebz-dd3"
    assert hass.states.get(RSSI) is None
    assert (
        entity_registry.async_get(RSSI).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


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
