"""Test logins with setup code and local password, and when a rejected one asks.

The entry holds a code that worked before. The device refuses the first step of a login
(LoginPaused) in the pause after a failed one, and the second step (InvalidAuth) for a
wrong code, but also when another client starts a login at the same moment.
"""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import ANY, AsyncMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import (
    CannotConnect,
    InvalidAuth,
    LocalPasswordRequired,
    LoginPaused,
    SetupCodeRequired,
)
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.gridyard.const import (
    CONF_LOCAL_PASSWORD,
    CONF_SETUP_CODE,
    DOMAIN,
    OTHER_DEVICE_RETRY_DELAY,
    REJECTED_RETRY_DELAYS,
    UPDATE_INTERVAL,
)
from custom_components.gridyard.coordinator import REJECTIONS

from . import setup_integration
from .conftest import DEVICE_ID, HOST, PHRASE, SETUP_CODE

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


# What an entry can hold, and what the device says when it takes the other one.
CODE = {CONF_SETUP_CODE: SETUP_CODE}
PASSWORD = {CONF_LOCAL_PASSWORD: PHRASE}
CHANGES = {
    "code-to-password": (CODE, LocalPasswordRequired("password"), PASSWORD),
    "password-to-code": (PASSWORD, SetupCodeRequired("code"), CODE),
}


async def start_setup(hass: HomeAssistant) -> ConfigFlowResult:
    """Start the setup and enter the host."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )


async def send(
    hass: HomeAssistant, result: ConfigFlowResult, typed: dict[str, str]
) -> ConfigFlowResult:
    """Send a form and return the next step."""
    result = await hass.config_entries.flow.async_configure(result["flow_id"], typed)
    await hass.async_block_till_done()
    return result


def passwords_sent(client: AsyncMock) -> tuple[str | None, str | None]:
    """Return setup code and local password of the latest client."""
    call = client.client_class.call_args
    assert call.args[:2] == (ANY, HOST)
    return call.args[2], call.kwargs["local_password"]


async def test_setup_with_local_password(
    hass: HomeAssistant, client: AsyncMock
) -> None:
    """Test a device with a local password is set up with that, as typed."""
    client.uses_local_password.return_value = True
    result = await start_setup(hass)
    assert result["step_id"] == "local_password"
    assert passwords_sent(client) == (None, None)

    for typed in ("zu kurz 9", f" {PHRASE}", "Schlüsselwort 1", "a" * 65):
        result = await send(hass, result, {CONF_LOCAL_PASSWORD: typed})
        assert result["errors"] == {CONF_LOCAL_PASSWORD: "invalid_local_password"}
    client.device_info.assert_not_called()

    client.device_info.side_effect = REJECTED
    result = await send(hass, result, PASSWORD)
    assert result["errors"] == {"base": "invalid_password"}
    client.device_info.side_effect = PAUSED
    result = await send(hass, result, PASSWORD)
    assert result["errors"] == {"base": "login_paused"}

    client.device_info.side_effect = None
    result = await send(hass, result, PASSWORD)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: HOST, **PASSWORD}
    assert passwords_sent(client) == (None, PHRASE)


async def test_setup_unreachable(hass: HomeAssistant, client: AsyncMock) -> None:
    """Test a device that does not answer asks for the setup code, then says so."""
    client.uses_local_password.side_effect = CannotConnect("refused")
    client.device_info.side_effect = CannotConnect("refused")

    result = await start_setup(hass)
    assert result["step_id"] == "setup_code"
    result = await send(hass, result, CODE)

    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
async def test_changed_while_form_open(
    hass: HomeAssistant,
    client: AsyncMock,
    change: tuple[dict[str, str], Exception, dict[str, str]],
) -> None:
    """Test the form switches, and what the device did not check is not stored."""
    before, error, after = change
    client.uses_local_password.return_value = before is PASSWORD
    result = await start_setup(hass)
    client.device_info.side_effect = error

    result = await send(hass, result, before)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == next(iter(after))
    assert result["errors"] == {}

    client.device_info.side_effect = None
    client.uses_local_password.return_value = after is PASSWORD
    result = await send(hass, result, after)
    assert result["data"] == {CONF_HOST: HOST, **after}


@pytest.mark.parametrize("running", [True, False])
@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
async def test_other_password_asks_at_once(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
    change: tuple[dict[str, str], Exception, dict[str, str]],
    *,
    running: bool,
) -> None:
    """Test a change on the device asks without retries, and the entry keeps both."""
    before, error, after = change
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={CONF_HOST: HOST, **before}
    )
    if running:
        await setup_integration(hass, mock_config_entry)
        # A rejection before the change does not count for the new password.
        client.state.side_effect = REJECTED
        await clock.wait(UPDATE_INTERVAL)
        assert hass.data[REJECTIONS] == {mock_config_entry.entry_id: 1}
        assert not asks_for_code(hass)
    client.device_info.side_effect = client.state.side_effect = error
    client.uses_local_password.return_value = after is PASSWORD
    if running:
        await clock.wait(REJECTED_RETRY_DELAYS[0])
    else:
        await setup_integration(hass, mock_config_entry)

    assert asks_for_code(hass)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    step = "reauth_password" if after is PASSWORD else "reauth_confirm"
    assert flow["step_id"] == step
    assert hass.data[REJECTIONS] == {}

    client.device_info.side_effect = client.state.side_effect = None
    result = await send(hass, flow, after)
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # The next change back needs no question: the device says which one it takes.
    assert mock_config_entry.data == {CONF_HOST: HOST, **CODE, **PASSWORD}
    assert passwords_sent(client) == (SETUP_CODE, PHRASE)
    assert PHRASE not in caplog.text
    assert SETUP_CODE not in caplog.text


async def test_reauth_unreachable(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Test an unreachable device asks again for the kind that the entry has."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={CONF_HOST: HOST, **CODE, **PASSWORD}
    )
    client.uses_local_password.side_effect = CannotConnect("refused")

    result = await mock_config_entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_password"


@pytest.mark.parametrize("asked", [CONF_LOCAL_PASSWORD, CONF_SETUP_CODE])
async def test_reauth_unchecked_not_stored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    asked: str,
) -> None:
    """Test what the user typed is dropped if the device took the other one by now."""
    mock_config_entry.add_to_hass(hass)
    data = {CONF_HOST: HOST, **CODE, **PASSWORD}
    hass.config_entries.async_update_entry(mock_config_entry, data=data)
    client.uses_local_password.return_value = asked == CONF_LOCAL_PASSWORD
    result = await mock_config_entry.start_reauth_flow(hass)
    client.uses_local_password.return_value = asked != CONF_LOCAL_PASSWORD

    result = await send(hass, result, {asked: "0123456789AB"})

    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == data


async def test_reauth_new_address(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Test the login goes to the address that discovery found with the form open."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    host = "192.0.2.11"
    hass.config_entries.async_update_entry(
        mock_config_entry, data={CONF_HOST: host, **CODE}
    )

    result = await send(hass, result, CODE)

    assert result["reason"] == "reauth_successful"
    assert [call.args[1] for call in client.client_class.call_args_list] == [
        HOST,
        host,
        host,
    ]


async def test_reauth_other_device_same_password(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Test the password of another device at the address is not stored."""
    await setup_integration(hass, mock_config_entry)
    client.uses_local_password.return_value = True
    client.device_info.return_value = replace(
        client.device_info.return_value, device_id="sm-ffffffffffff"
    )

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await send(hass, result, PASSWORD)

    assert result["reason"] == "wrong_device"
    assert mock_config_entry.data == {CONF_HOST: HOST, **CODE}


@pytest.mark.parametrize("running", [True, False])
async def test_other_device_at_address(  # noqa: PLR0913
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: AsyncMock,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
    *,
    running: bool,
) -> None:
    """Test readings of another device with the same password are not shown."""
    own_info, own_state = client.device_info.return_value, client.state.return_value
    other = "sm-ffffffffffff"
    if running:
        await setup_integration(hass, mock_config_entry)
    client.device_info.return_value = replace(own_info, device_id=other)
    client.state.return_value = replace(
        own_state, device_id=other, profile_id="iec-apator-12ec3", firmware="v9.9.9"
    )
    if running:
        await clock.wait(UPDATE_INTERVAL)
        coordinator = mock_config_entry.runtime_data
        assert not coordinator.last_update_success
        assert coordinator.data.device_id == DEVICE_ID
        assert coordinator.device == own_info
    else:
        await setup_integration(hass, mock_config_entry)
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        client.state.assert_not_called()
    assert "Another gridyard device answers at the address" in caplog.text
    assert HOST not in caplog.text
    assert other not in caplog.text
    assert not asks_for_code(hass)

    if running:
        # The options would change the meter of the other device.
        options = hass.config_entries.options
        result = await options.async_init(mock_config_entry.entry_id)
        assert result["reason"] == "wrong_device"
        client.profiles.assert_not_called()

    client.device_info.return_value, client.state.return_value = own_info, own_state
    client.state.reset_mock()
    if running:
        # Every login there takes the session from the entry of the other device.
        await clock.wait(OTHER_DEVICE_RETRY_DELAY - timedelta(seconds=3))
        client.state.assert_not_called()
    await clock.wait(OTHER_DEVICE_RETRY_DELAY)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.last_update_success
