"""Test the gridyard options flow."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest
from gridyard import (
    CannotConnect,
    ConfigConflict,
    DetectResult,
    DetectStatus,
    FirmwareTooOld,
    GridyardError,
    LocalPasswordRequired,
    ProfileUnknown,
    Value,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.gridyard.const import (
    CONF_METER_KEY,
    CONF_PROFILE,
    CONF_UPDATE_CHECK,
)

from . import setup_integration
from .conftest import detect_result, make_config_entry

ENERGY_IMPORT = "sensor.sm_6789ab_energy_import"
CURRENT_L1 = "sensor.sm_6789ab_current_l1"


async def start_options(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Open the settings with the current profile preset and return the flow id."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested == {CONF_PROFILE: "sml-ebz-dd3", CONF_UPDATE_CHECK: True}
    return result["flow_id"]


async def finish_progress(hass: HomeAssistant, flow_id: str) -> dict:
    """Wait for the sending task and return the step after the progress."""
    await hass.async_block_till_done()
    return await hass.config_entries.options.async_configure(flow_id)


async def test_update_check_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test switching the update check sends nothing to the device."""
    await setup_integration(hass, mock_config_entry)
    flow_id = await start_options(hass, mock_config_entry)

    result = await hass.config_entries.options.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3", CONF_UPDATE_CHECK: False}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_UPDATE_CHECK: False}
    mock_gridyard_client.set_profile.assert_not_called()
    mock_gridyard_client.set_meter_key.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_change_profile(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a new profile is sent and only sensors of the new values remain."""
    state = mock_gridyard_client.state.return_value
    current = Value(quantity="current", tariff=0, phase=1, value=Decimal("1.5"))
    record = replace(state.record, values=(*state.record.values, current))
    mock_gridyard_client.state.return_value = replace(state, record=record)
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(CURRENT_L1) is not None
    entity_registry.async_update_entity(ENERGY_IMPORT, name="Renamed")
    flow_id = await start_options(hass, mock_config_entry)

    result = await hass.config_entries.options.async_configure(
        flow_id, {CONF_PROFILE: "iec-apator-12ec3", CONF_UPDATE_CHECK: True}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    mock_gridyard_client.state.return_value = state
    result = await finish_progress(hass, flow_id)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_gridyard_client.set_profile.assert_awaited_once_with("iec-apator-12ec3")
    mock_gridyard_client.set_meter_key.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(CURRENT_L1) is None
    # Diagnostic sensors are not removed with the values of the old profile.
    removed = {unique_id for _, _, unique_id in entity_registry.deleted_entities}
    assert "sm-0123456789ab_meter_state" not in removed
    assert "sm-0123456789ab_current_0_1" in removed
    # Home Assistant restores the settings of a sensor that comes back.
    assert entity_registry.async_get(ENERGY_IMPORT).name == "Renamed"


async def test_profile_for_device_without_profile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_without_profile: AsyncMock,
) -> None:
    """Test the options give a profile to a device that has none."""
    await setup_integration(hass, mock_config_entry)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["menu_options"] == ["detect", "settings"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result["type"] is FlowResultType.FORM

    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PROFILE: "sml-ebz-dd3", CONF_UPDATE_CHECK: True}
    )
    result = await finish_progress(hass, result["flow_id"])
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    device_without_profile.set_profile.assert_awaited_once_with("sml-ebz-dd3")
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_meter_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a new key is sent without changing the profile."""
    await setup_integration(hass, mock_config_entry)
    flow_id = await start_options(hass, mock_config_entry)

    await hass.config_entries.options.async_configure(
        flow_id,
        {
            CONF_PROFILE: "sml-ebz-dd3",
            CONF_METER_KEY: "00112233445566778899aabbccddeeff",
            CONF_UPDATE_CHECK: True,
        },
    )
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_gridyard_client.set_profile.assert_not_called()
    mock_gridyard_client.set_meter_key.assert_awaited_once_with(
        "00112233445566778899AABBCCDDEEFF"
    )


@pytest.mark.parametrize(
    ("user_input", "error"),
    [
        ({CONF_PROFILE: "no-such-profile"}, {CONF_PROFILE: "invalid_profile"}),
        (
            {CONF_PROFILE: "sml-ebz-dd3", CONF_METER_KEY: "0011"},
            {CONF_METER_KEY: "invalid_meter_key"},
        ),
    ],
)
async def test_invalid_input(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    user_input: dict[str, str],
    error: dict[str, str],
) -> None:
    """Test input that is not sent to the device."""
    await setup_integration(hass, mock_config_entry)
    flow_id = await start_options(hass, mock_config_entry)

    result = await hass.config_entries.options.async_configure(
        flow_id, {**user_input, CONF_UPDATE_CHECK: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == error
    mock_gridyard_client.set_profile.assert_not_called()


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (ProfileUnknown("PROFILE_UNKNOWN"), "profile_unknown"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_send_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Test a failed profile change shows the form again and recovers."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.set_profile.side_effect = side_effect
    flow_id = await start_options(hass, mock_config_entry)
    user_input = {CONF_PROFILE: "iec-apator-12ec3", CONF_UPDATE_CHECK: True}

    await hass.config_entries.options.async_configure(flow_id, user_input)
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    assert result["errors"] == {"base": error}

    mock_gridyard_client.set_profile.side_effect = None
    await hass.config_entries.options.async_configure(flow_id, user_input)
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_catalog_unreachable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the options abort when the catalog cannot be read."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.profiles.side_effect = CannotConnect("refused")

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (CannotConnect("refused"), ConfigEntryState.SETUP_RETRY),
        (LocalPasswordRequired("proto-ver"), ConfigEntryState.SETUP_ERROR),
    ],
    ids=["offline", "new-login-needed"],
)
async def test_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """Test the options say why they do not open while the entry is not set up."""
    mock_gridyard_client.device_info.side_effect = error
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is state

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


async def choose(hass: HomeAssistant, flow_id: str, step: str) -> dict:
    """Choose a menu entry."""
    return await hass.config_entries.options.async_configure(
        flow_id, {"next_step_id": step}
    )


async def open_menu(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    """Open the options menu."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"
    return result


async def detect_in_options(
    hass: HomeAssistant, entry: MockConfigEntry
) -> tuple[str, dict]:
    """Start the detection from the options; return flow id and next step."""
    flow_id = (await open_menu(hass, entry))["flow_id"]
    result = await choose(hass, flow_id, "detect")
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "detect_meter"
    return flow_id, await finish_progress(hass, flow_id)


def with_current_l1(client: AsyncMock) -> None:
    """Add a value the next profile does not read to the served record."""
    state = client.state.return_value
    current = Value(quantity="current", tariff=0, phase=1, value=Decimal("1.5"))
    record = replace(state.record, values=(*state.record.values, current))
    client.state.return_value = replace(state, record=record)


def restart_with(client: AsyncMock, profile_id: str | None) -> None:
    """Let the mock report the device after a restart with profile_id."""
    info = client.device_info.return_value
    client.device_info.return_value = replace(info, profile_id=profile_id)
    state = client.state.return_value
    if profile_id is None:
        client.state.return_value = replace(state, profile_id=None, record=None)
        return
    record = replace(state.record, values=state.record.values[:-1])
    client.state.return_value = replace(state, profile_id=profile_id, record=record)


async def test_menu(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test detection comes first; removal only with a profile on the device."""
    await setup_integration(hass, mock_config_entry)

    result = await open_menu(hass, mock_config_entry)

    assert result["menu_options"] == ["detect", "settings", "remove"]


@pytest.mark.parametrize(
    "options", [{}, {CONF_UPDATE_CHECK: True}], ids=["first-save", "same-options"]
)
async def test_detect_found(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gridyard_client: AsyncMock,
    options: dict[str, Any],
) -> None:
    """Test a detected meter replaces the sensors and reloads the entry."""
    entry = make_config_entry(options)
    with_current_l1(mock_gridyard_client)
    await setup_integration(hass, entry)
    assert entity_registry.async_get(CURRENT_L1) is not None

    async def wait_for_detect(
        on_progress: Callable[[DetectStatus | None], None],
    ) -> DetectStatus:
        restart_with(mock_gridyard_client, "iec-apator-12ec3")
        return detect_result(DetectResult.FOUND, profile_id="iec-apator-12ec3")

    mock_gridyard_client.wait_for_detect.side_effect = wait_for_detect
    flow_id, result = await detect_in_options(hass, entry)
    assert result["step_id"] == "detect_found"
    assert result["menu_options"] == ["save", "settings"]
    assert result["description_placeholders"] == {
        "model": "Apator 12EC3 (iec-apator-12ec3)"
    }

    result = await choose(hass, flow_id, "save")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_UPDATE_CHECK: True}
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.device.profile_id == "iec-apator-12ec3"
    assert entity_registry.async_get(CURRENT_L1) is None
    assert entity_registry.async_get(ENERGY_IMPORT) is not None
    mock_gridyard_client.set_profile.assert_not_called()


async def test_detect_same(
    hass: HomeAssistant, mock_gridyard_client: AsyncMock
) -> None:
    """Test the profile on the device fits: nothing changes, no reload."""
    entry = make_config_entry({CONF_UPDATE_CHECK: False})
    await setup_integration(hass, entry)
    mock_gridyard_client.wait_for_detect.side_effect = [
        detect_result(DetectResult.SAME, profile_id="sml-ebz-dd3")
    ]
    setups = mock_gridyard_client.device_info.await_count
    flow_id, result = await detect_in_options(hass, entry)
    assert result["step_id"] == "detect_same"

    result = await choose(hass, flow_id, "save")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_UPDATE_CHECK: False}
    assert mock_gridyard_client.device_info.await_count == setups


async def test_detect_ambiguous(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the chosen candidate is sent as profile."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.wait_for_detect.side_effect = [
        detect_result(
            DetectResult.AMBIGUOUS, candidates=("sml-ebz-dd3", "iec-apator-12ec3")
        )
    ]
    flow_id, result = await detect_in_options(hass, mock_config_entry)
    assert result["step_id"] == "detect_choose"

    await hass.config_entries.options.async_configure(
        flow_id, {CONF_PROFILE: "iec-apator-12ec3"}
    )
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_gridyard_client.set_profile.assert_awaited_once_with("iec-apator-12ec3")


async def test_detect_encrypted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the key of an encrypted meter, then a second detection."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.wait_for_detect.side_effect = [
        detect_result(DetectResult.ENCRYPTED),
        detect_result(DetectResult.FOUND, profile_id="dlms-iskra-am550"),
    ]
    flow_id, result = await detect_in_options(hass, mock_config_entry)
    assert result["step_id"] == "detect_meter_key"

    await hass.config_entries.options.async_configure(
        flow_id, {CONF_METER_KEY: "00112233445566778899AABBCCDDEEFF"}
    )
    result = await finish_progress(hass, flow_id)

    assert result["step_id"] == "detect_found"
    mock_gridyard_client.set_meter_key.assert_awaited_once_with(
        "00112233445566778899AABBCCDDEEFF"
    )


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (detect_result(DetectResult.NO_SIGNAL, signal=False), "no_signal"),
        (detect_result(DetectResult.UNKNOWN), "unknown_meter"),
        (FirmwareTooOld("detect: HTTP 404"), "detect_unsupported"),
    ],
    ids=["no-signal", "unknown-meter", "firmware-too-old"],
)
async def test_detect_to_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    outcome: DetectStatus | Exception,
    error: str,
) -> None:
    """Test results that lead to the profile list, with the reason."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.wait_for_detect.side_effect = [outcome]

    _, result = await detect_in_options(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    assert result["errors"] == {"base": error}


@pytest.mark.parametrize(
    ("outcome", "step_id"),
    [
        (detect_result(DetectResult.FAILED), "detect_failed"),
        (detect_result(DetectResult.CANCELLED), "detect_cancelled"),
        (ConfigConflict("detect: CONFIG_CONFLICT"), "detect_busy"),
        (CannotConnect("refused"), "detect_offline"),
    ],
    ids=["failed", "cancelled", "update-running", "offline"],
)
async def test_detect_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    outcome: DetectStatus | Exception,
    step_id: str,
) -> None:
    """Test results that offer to try again or to choose from the list."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.wait_for_detect.side_effect = [outcome]
    flow_id, result = await detect_in_options(hass, mock_config_entry)
    assert result["step_id"] == step_id
    assert result["menu_options"] == ["detect", "settings"]

    result = await choose(hass, flow_id, "settings")

    assert result["step_id"] == "settings"
    assert result["errors"] == {}


async def test_detect_closed_by_user(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test closing the dialog during the detection: no reload, nothing saved."""
    await setup_integration(hass, mock_config_entry)
    waiting = asyncio.Event()

    async def wait_forever(
        on_progress: Callable[[DetectStatus | None], None],
    ) -> DetectStatus:
        waiting.set()
        await asyncio.Event().wait()
        return detect_result(DetectResult.FOUND, profile_id="sml-ebz-dd3")

    mock_gridyard_client.wait_for_detect.side_effect = wait_forever
    setups = mock_gridyard_client.device_info.await_count
    flow_id = (await open_menu(hass, mock_config_entry))["flow_id"]
    await choose(hass, flow_id, "detect")
    await waiting.wait()

    hass.config_entries.options.async_abort(flow_id)
    await hass.async_block_till_done()

    assert mock_config_entry.options == {}
    assert mock_gridyard_client.device_info.await_count == setups
    assert hass.config_entries.options.async_progress() == []


async def test_change_profile_again(
    hass: HomeAssistant, mock_gridyard_client: AsyncMock
) -> None:
    """Test a profile change reloads the entry also when the options stay the same."""
    entry = make_config_entry({CONF_UPDATE_CHECK: True})
    await setup_integration(hass, entry)
    restart_with(mock_gridyard_client, "iec-apator-12ec3")
    flow_id = await start_options(hass, entry)

    await hass.config_entries.options.async_configure(
        flow_id, {CONF_PROFILE: "iec-apator-12ec3", CONF_UPDATE_CHECK: True}
    )
    result = await finish_progress(hass, flow_id)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.device.profile_id == "iec-apator-12ec3"


async def start_remove(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Open the removal and confirm it; return the flow id."""
    flow_id = (await open_menu(hass, entry))["flow_id"]
    result = await choose(hass, flow_id, "remove")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "remove"
    result = await hass.config_entries.options.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "remove_meter"
    return flow_id


async def test_remove(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test removing the meter: sensors stay, but are unavailable."""
    await setup_integration(hass, mock_config_entry)

    async def remove_profile() -> None:
        restart_with(mock_gridyard_client, None)

    mock_gridyard_client.remove_profile.side_effect = remove_profile
    flow_id = await start_remove(hass, mock_config_entry)

    result = await finish_progress(hass, flow_id)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_gridyard_client.remove_profile.assert_awaited_once()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.device.profile_id is None
    assert entity_registry.async_get(ENERGY_IMPORT) is not None
    assert hass.states.get(ENERGY_IMPORT).state == STATE_UNAVAILABLE
    result = await open_menu(hass, mock_config_entry)
    assert result["menu_options"] == ["detect", "settings"]


async def test_remove_firmware_too_old(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test firmware that cannot remove the meter."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.remove_profile.side_effect = FirmwareTooOld(
        "profile: the firmware of the device cannot remove the profile"
    )
    flow_id = await start_remove(hass, mock_config_entry)

    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "remove_unsupported"
    assert mock_config_entry.options == {}


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (CannotConnect("refused"), "cannot_connect"),
        (GridyardError("profile: device did not restart within 60.0 s"), "not_applied"),
        (RuntimeError("boom"), "unknown"),
    ],
    ids=["offline", "no-restart", "unexpected"],
)
async def test_remove_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Test a failed removal shows the confirmation again and recovers."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.remove_profile.side_effect = side_effect
    flow_id = await start_remove(hass, mock_config_entry)

    result = await finish_progress(hass, flow_id)
    assert result["step_id"] == "remove"
    assert result["errors"] == {"base": error}

    mock_gridyard_client.remove_profile.side_effect = None
    await hass.config_entries.options.async_configure(flow_id, {})
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_remove_closed_by_user(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test closing the dialog while the device restarts saves nothing."""
    await setup_integration(hass, mock_config_entry)
    waiting = asyncio.Event()

    async def remove_slowly() -> None:
        waiting.set()
        await asyncio.Event().wait()

    mock_gridyard_client.remove_profile.side_effect = remove_slowly
    flow_id = await start_remove(hass, mock_config_entry)
    await waiting.wait()

    hass.config_entries.options.async_abort(flow_id)
    await hass.async_block_till_done()

    assert mock_config_entry.options == {}
    assert hass.config_entries.options.async_progress() == []


async def test_detect_found_not_right(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test going back to the previous meter after a wrong detection."""
    await setup_integration(hass, mock_config_entry)
    mock_gridyard_client.wait_for_detect.side_effect = [
        detect_result(DetectResult.FOUND, profile_id="iec-apator-12ec3")
    ]
    flow_id, _ = await detect_in_options(hass, mock_config_entry)

    result = await choose(hass, flow_id, "settings")
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested[CONF_PROFILE] == "iec-apator-12ec3"
    await hass.config_entries.options.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3", CONF_UPDATE_CHECK: True}
    )
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_gridyard_client.set_profile.assert_awaited_once_with("sml-ebz-dd3")
