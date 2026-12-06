"""Test the repair issues: no power without the PIN, and a suspected new meter."""

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import DetectResult, MeterHint, State
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.gridyard.const import DOMAIN, UPDATE_INTERVAL

from . import setup_integration
from .conftest import DEVICE_ID, detect_result

NO_POWER_ISSUE = f"no_power_{DEVICE_ID}"
NEW_METER_ISSUE = f"new_meter_{DEVICE_ID}"
POWER_QUANTITIES = {"power", "power_import"}


async def next_update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move time to the next poll of the coordinator."""
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def without_power(state: State) -> State:
    """Return state whose record has only meter readings, as before the PIN."""
    record = state.record
    values = tuple(
        value for value in record.values if value.quantity not in POWER_QUANTITIES
    )
    return replace(state, record=replace(record, values=values))


def no_power_issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    """Return the issue about the missing power, if raised."""
    return ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE)


async def detect_reduced_meter(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Detect the meter on the device from the options: it fits, but is locked."""
    client.wait_for_detect.side_effect = [
        detect_result(DetectResult.SAME, profile_id="sml-ebz-dd3", reduced=True)
    ]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    flow_id = result["flow_id"]
    await hass.config_entries.options.async_configure(
        flow_id, {"next_step_id": "detect"}
    )
    await hass.async_block_till_done()
    await hass.config_entries.options.async_configure(flow_id)
    await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "save"})
    await hass.async_block_till_done()


@pytest.fixture
def locked_meter(mock_gridyard_client: AsyncMock) -> AsyncMock:
    """Return the mock client of a device whose meter sends no power."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = without_power(state)
    return mock_gridyard_client


async def test_no_power_stays_without_power(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    locked_meter: AsyncMock,
) -> None:
    """Test the issue stays while the meter sends no power with the same profile."""
    await setup_integration(hass, mock_config_entry)
    await detect_reduced_meter(hass, mock_config_entry, locked_meter)

    await next_update(hass, freezer)

    issue = no_power_issue(hass)
    assert issue is not None
    assert issue.is_persistent is True
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {"name": "SM-6789AB"}


@pytest.mark.parametrize(
    "after",
    [
        lambda unlocked: replace(
            without_power(unlocked), profile_id="iec-apator-12ec3"
        ),
        lambda unlocked: replace(unlocked, profile_id=None, record=None),
        lambda unlocked: unlocked,
    ],
    ids=["profile-changed", "profile-removed", "power-arrives"],
)
async def test_no_power_deleted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    after: Callable[[State], State],
) -> None:
    """Test the issue goes once power arrives or the profile changes."""
    unlocked = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = without_power(unlocked)
    await setup_integration(hass, mock_config_entry)
    await detect_reduced_meter(hass, mock_config_entry, mock_gridyard_client)
    assert no_power_issue(hass) is not None

    mock_gridyard_client.state.return_value = after(unlocked)
    await next_update(hass, freezer)

    assert no_power_issue(hass) is None


async def test_issues_deleted_with_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    locked_meter: AsyncMock,
) -> None:
    """Test removing the entry deletes the issues of its device."""
    state = locked_meter.state.return_value
    locked_meter.state.return_value = replace(
        state, meter_hint=MeterHint.REPLACED_SUSPECTED
    )
    await setup_integration(hass, mock_config_entry)
    await detect_reduced_meter(hass, mock_config_entry, locked_meter)
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, NEW_METER_ISSUE) is not None

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get_issue(DOMAIN, NO_POWER_ISSUE) is None
    assert registry.async_get_issue(DOMAIN, NEW_METER_ISSUE) is None


async def test_new_meter(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the new-meter issue follows meter_hint of the device."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = replace(
        state, meter_hint=MeterHint.REPLACED_SUSPECTED
    )
    await setup_integration(hass, mock_config_entry)
    registry = ir.async_get(hass)

    issue = registry.async_get_issue(DOMAIN, NEW_METER_ISSUE)
    assert issue is not None
    assert issue.translation_key == "new_meter"
    assert issue.translation_placeholders == {"name": "SM-6789AB"}
    assert issue.is_fixable is False

    mock_gridyard_client.state.return_value = state
    await next_update(hass, freezer)

    assert registry.async_get_issue(DOMAIN, NEW_METER_ISSUE) is None


@pytest.mark.parametrize("hint", [None, MeterHint.UNKNOWN])
async def test_no_new_meter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    hint: MeterHint | None,
) -> None:
    """Test no issue without a hint or with a hint the integration does not know."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = replace(state, meter_hint=hint)

    await setup_integration(hass, mock_config_entry)

    assert ir.async_get(hass).async_get_issue(DOMAIN, NEW_METER_ISSUE) is None
