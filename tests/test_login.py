"""Test when a rejected login asks for the setup code.

The entry holds a code that worked before. The device refuses the first step of a login
(LoginPaused) in the pause after a failed one, and the second step (InvalidAuth) for a
wrong code, but also when another client starts a login at the same moment.
"""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import CannotConnect, InvalidAuth, LoginPaused
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.gridyard.const import (
    DOMAIN,
    REJECTED_RETRY_DELAYS,
    UPDATE_INTERVAL,
)
from custom_components.gridyard.coordinator import REJECTIONS

from . import setup_integration
from .conftest import HOST, SETUP_CODE

REJECTED = InvalidAuth("rejected")
PAUSED = LoginPaused("paused")
# Home Assistant sets up an entry again after 5 s, then doubles the wait.
SETUP_DELAYS = [timedelta(seconds=5 * 2**tries) for tries in range(4)]


@pytest.fixture
def client(mock_gridyard_client: AsyncMock) -> AsyncMock:
    """Return the mock client."""
    return mock_gridyard_client


class Clock:
    """Move the time and let Home Assistant run what is due."""

    def __init__(self, hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
        """Keep both."""
        self.hass = hass
        self.freezer = freezer

    async def wait(self, delay: timedelta) -> None:
        """Wait 1 s longer than delay: Home Assistant spreads its timers."""
        self.freezer.tick(delay + timedelta(seconds=1))
        async_fire_time_changed(self.hass)
        await self.hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
def clock(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> Clock:
    """Return a clock for the test."""
    return Clock(hass, freezer)


def asks_for_code(hass: HomeAssistant) -> bool:
    """Return if Home Assistant asks the user for the setup code."""
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    return [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_rejected_while_running(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test each rejection waits longer, and only the fifth asks for the code."""
    await setup_integration(hass, mock_config_entry)
    # Home Assistant logs only this error, not the rejections after it.
    client.state.side_effect = CannotConnect("refused")
    await clock.wait(UPDATE_INTERVAL)
    client.state.side_effect = REJECTED
    client.state.reset_mock()

    await clock.wait(UPDATE_INTERVAL)
    for attempt, delay in enumerate(REJECTED_RETRY_DELAYS, start=1):
        assert client.state.await_count == attempt
        assert not asks_for_code(hass)
        # Not with the next poll: every rejection doubles the pause of the device.
        await clock.wait(delay - timedelta(seconds=3))
        assert client.state.await_count == attempt
        await clock.wait(timedelta(seconds=3))

    assert client.state.await_count == len(REJECTED_RETRY_DELAYS) + 1
    assert asks_for_code(hass)
    assert caplog.text.count("SM-6789AB rejected the login, trying again") == 1
    assert SETUP_CODE not in caplog.text
    assert HOST not in caplog.text


async def test_rejected_during_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
) -> None:
    """Test rejections count across the retries of a setup."""
    client.device_info.side_effect = REJECTED
    await setup_integration(hass, mock_config_entry)

    for delay in SETUP_DELAYS:
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not asks_for_code(hass)
        await clock.wait(delay)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert asks_for_code(hass)
    # A reload by the user starts over, with the same patience.
    assert hass.data[REJECTIONS] == {}


@pytest.mark.parametrize("running", [True, False])
async def test_paused_never_asks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
    *,
    running: bool,
) -> None:
    """Test a device that pauses logins is asked again later, however long it takes."""
    if not running:
        client.device_info.side_effect = PAUSED
    await setup_integration(hass, mock_config_entry)
    client.state.side_effect = PAUSED

    for _ in range(12):
        await clock.wait(timedelta(minutes=10))
    assert not asks_for_code(hass)

    client.device_info.side_effect = None
    client.state.side_effect = None
    await clock.wait(timedelta(minutes=10))
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.last_update_success


@pytest.mark.parametrize("error", [PAUSED, CannotConnect("refused")])
async def test_other_errors_keep_count(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
    error: Exception,
) -> None:
    """Test a pause or an unreachable device between rejections changes nothing."""
    await setup_integration(hass, mock_config_entry)

    for _ in REJECTED_RETRY_DELAYS:
        for side_effect in (REJECTED, error):
            client.state.side_effect = side_effect
            await clock.wait(REJECTED_RETRY_DELAYS[-1])
    assert not asks_for_code(hass)
    client.state.side_effect = REJECTED
    await clock.wait(UPDATE_INTERVAL)

    assert asks_for_code(hass)


async def test_login_resets_count(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
) -> None:
    """Test single rejections, each followed by a login, never ask for the code."""
    await setup_integration(hass, mock_config_entry)

    for _ in range(len(REJECTED_RETRY_DELAYS) * 2):
        client.state.side_effect = REJECTED
        await clock.wait(UPDATE_INTERVAL)
        client.state.side_effect = None
        await clock.wait(REJECTED_RETRY_DELAYS[0])
        assert mock_config_entry.runtime_data.last_update_success

    assert not asks_for_code(hass)


async def test_removed_entry_leaves_no_count(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Test removing the entry during the retries deletes its count."""
    client.device_info.side_effect = REJECTED
    await setup_integration(hass, mock_config_entry)
    assert hass.data[REJECTIONS] == {mock_config_entry.entry_id: 1}

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert hass.data[REJECTIONS] == {}
