"""Test the reload after the profile changed outside the options flow."""

from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import DeviceInfo, State, Value
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)

from custom_components.gridyard.const import (
    CONF_PROFILE,
    CONF_UPDATE_CHECK,
    DOMAIN,
    UPDATE_INTERVAL,
)

from . import setup_integration
from .conftest import DEVICE_ID, make_config_entry

ENERGY_IMPORT = "sensor.sm_6789ab_energy_import"
CURRENT_L1 = "sensor.sm_6789ab_current_l1"
APATOR = "iec-apator-12ec3"
EBZ = "sml-ebz-dd3"


def serve(
    client: AsyncMock, profile_id: str | None, *, current_l1: bool = False
) -> None:
    """Let the mock report the device running with profile_id.

    Without profile there is no live record; current_l1 adds a value that only
    this profile reads.
    """
    info = DeviceInfo.from_json(load_json_object_fixture("device-info.json"))
    client.device_info.return_value = replace(info, profile_id=profile_id)
    state = State.from_json(load_json_object_fixture("state.json"))
    record = state.record
    if current_l1:
        current = Value(quantity="current", tariff=0, phase=1, value=Decimal("1.5"))
        record = replace(record, values=(*record.values, current))
    if profile_id is None:
        record = None
    client.state.return_value = replace(state, profile_id=profile_id, record=record)


async def next_update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move time to the next poll of the coordinator."""
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def setups(client: AsyncMock) -> int:
    """Return how often the entry was set up; every setup reads device-info once."""
    return client.device_info.await_count


async def test_profile_changed_in_app(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a new profile reloads the entry once and replaces the value sensors."""
    serve(mock_gridyard_client, EBZ, current_l1=True)
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(CURRENT_L1) is not None

    serve(mock_gridyard_client, APATOR)
    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 2
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.device.profile_id == APATOR
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.model_id == APATOR
    assert entity_registry.async_get(CURRENT_L1) is None
    assert entity_registry.async_get(ENERGY_IMPORT) is not None
    # Diagnostic sensors are not removed with the values of the old profile.
    removed = {unique_id for _, _, unique_id in entity_registry.deleted_entities}
    assert "sm-0123456789ab_meter_state" not in removed

    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 2


async def test_first_profile(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the first profile on a device without one reloads the entry."""
    serve(mock_gridyard_client, None)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENERGY_IMPORT) is None

    serve(mock_gridyard_client, EBZ)
    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 2
    assert mock_config_entry.runtime_data.device.profile_id == EBZ
    assert hass.states.get(ENERGY_IMPORT) is not None


async def test_profile_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test removing the profile reloads the entry; the sensors stay unavailable."""
    await setup_integration(hass, mock_config_entry)

    serve(mock_gridyard_client, None)
    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 2
    assert mock_config_entry.runtime_data.device.profile_id is None
    assert entity_registry.async_get(ENERGY_IMPORT) is not None
    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE


async def test_device_restart_same_profile(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a restart of the device with the same profile does not reload."""
    await setup_integration(hass, mock_config_entry)
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = replace(
        state, boot_id="synthetic-boot-2", uptime_ms=1200, record=None
    )

    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 1
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_home_assistant_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a profile changed while Home Assistant was off needs no reload."""
    serve(mock_gridyard_client, APATOR)
    await setup_integration(hass, mock_config_entry)

    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 1
    assert mock_config_entry.runtime_data.device.profile_id == APATOR


async def test_change_during_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a change between device-info and state waits for the next poll."""

    async def restart_before_state() -> State:
        serve(mock_gridyard_client, APATOR)
        return mock_gridyard_client.state.return_value

    mock_gridyard_client.state.side_effect = restart_before_state
    await setup_integration(hass, mock_config_entry)

    assert setups(mock_gridyard_client) == 1
    assert mock_config_entry.runtime_data.device.profile_id == EBZ

    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 2
    assert mock_config_entry.runtime_data.device.profile_id == APATOR


async def test_second_change_before_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a second change while the reload waits schedules no second reload.

    A later change after the reload reloads the entry again.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    # Something else holds the entry, so the reload waits.
    async with mock_config_entry.setup_lock:
        serve(mock_gridyard_client, APATOR)
        await coordinator.async_refresh()
        serve(mock_gridyard_client, None)
        await coordinator.async_refresh()
        assert mock_config_entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done()

    assert setups(mock_gridyard_client) == 2
    assert mock_config_entry.runtime_data.device.profile_id is None

    serve(mock_gridyard_client, EBZ)
    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 3
    assert mock_config_entry.runtime_data.device.profile_id == EBZ


async def test_change_while_options_open(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a change in the app waits for the open options dialog to close."""
    await setup_integration(hass, mock_config_entry)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.MENU

    serve(mock_gridyard_client, APATOR)
    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 1

    hass.config_entries.options.async_abort(result["flow_id"])
    await next_update(hass, freezer)

    assert setups(mock_gridyard_client) == 2
    assert mock_config_entry.runtime_data.device.profile_id == APATOR


@pytest.mark.parametrize(
    "options", [{}, {CONF_UPDATE_CHECK: True}], ids=["first-save", "same-options"]
)
async def test_change_by_options_flow(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_gridyard_client: AsyncMock,
    options: dict[str, bool],
) -> None:
    """Test a profile sent by the options flow reloads the entry only once."""
    entry = make_config_entry(options)
    await setup_integration(hass, entry)

    async def set_profile(profile_id: str) -> None:
        serve(mock_gridyard_client, profile_id)

    mock_gridyard_client.set_profile.side_effect = set_profile
    result = await hass.config_entries.options.async_init(entry.entry_id)
    flow_id = result["flow_id"]
    await hass.config_entries.options.async_configure(
        flow_id, {"next_step_id": "settings"}
    )
    result = await hass.config_entries.options.async_configure(
        flow_id, {CONF_PROFILE: APATOR, CONF_UPDATE_CHECK: True}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    # The device restarted with the profile before the flow finished.
    await next_update(hass, freezer)
    assert setups(mock_gridyard_client) == 1

    result = await hass.config_entries.options.async_configure(flow_id)
    await next_update(hass, freezer)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setups(mock_gridyard_client) == 2
    assert entry.runtime_data.device.profile_id == APATOR
