"""Test the diagnostics download."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from gridyard import CheckCause, CheckResult, SelfCheck
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from custom_components.gridyard.const import (
    CONF_LOCAL_PASSWORD,
    CONF_METER_KEY,
    CONF_PROFILE,
    CONF_UPDATE_CHECK,
)

from . import setup_integration
from .conftest import DEVICE_ID, HOST, PHRASE, SETUP_CODE


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the download holds no setup code, host, Wi-Fi name, reading or device_id."""
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    text = json.dumps(diagnostics)
    assert SETUP_CODE not in text
    assert HOST not in text
    assert DEVICE_ID not in text
    assert diagnostics["device"]["device_id"] == "…6789ab"
    assert mock_config_entry.runtime_data.device.wifi_ssid == "Heimnetz"
    assert "Heimnetz" not in text
    record = mock_gridyard_client.state.return_value.record
    for value in record.values:
        assert str(value.value) not in text
    assert diagnostics == snapshot


async def test_diagnostics_without_wifi(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the download still says that the device stores no Wi-Fi."""
    info = mock_gridyard_client.device_info.return_value
    mock_gridyard_client.device_info.return_value = replace(info, wifi_ssid=None)
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert diagnostics["device"]["wifi_ssid"] is None


@pytest.mark.usefixtures("mock_gridyard_client")
async def test_diagnostics_after_meter_key(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a meter key set in the options is not kept and not in the download."""
    key = "00112233445566778899AABBCCDDEEFF"
    await setup_integration(hass, mock_config_entry)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_PROFILE: "sml-ebz-dd3", CONF_METER_KEY: key, CONF_UPDATE_CHECK: True},
    )
    await hass.async_block_till_done()
    await hass.config_entries.options.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert key not in json.dumps(diagnostics)
    assert key.lower() not in json.dumps(diagnostics)


async def test_diagnostics_self_check(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the self-check is complete, as plain JSON values."""
    mock_gridyard_client.state.return_value = replace(
        mock_gridyard_client.state.return_value,
        check=SelfCheck(
            result=CheckResult.MISMATCH,
            tests={"import": CheckResult.MISMATCH, "export": CheckResult.OPEN},
            cause=CheckCause.SCALE,
            factor=0.1,
            direction_bit=None,
        ),
    )
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert diagnostics["state"]["check"] == {
        "result": "mismatch",
        "tests": {"import": "mismatch", "export": "open"},
        "cause": "scale",
        "factor": 0.1,
        "direction_bit": None,
    }


async def test_diagnostics_without_variant(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test a device that reports no variant has no release in the download."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = replace(state, variant=None)
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert diagnostics["firmware_release"] is None


async def test_diagnostics_local_password(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the local password is not in the download."""
    mock_config_entry.add_to_hass(hass)
    data = {**mock_config_entry.data, CONF_LOCAL_PASSWORD: PHRASE}
    hass.config_entries.async_update_entry(mock_config_entry, data=data)
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert diagnostics["entry"]["data"][CONF_LOCAL_PASSWORD] == "**REDACTED**"
    assert PHRASE not in json.dumps(diagnostics)


async def test_diagnostics_custom_profile(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test the name the user gave the meter is not in the download."""
    info = mock_gridyard_client.device_info.return_value
    mock_gridyard_client.device_info.return_value = replace(
        info, profile_id="custom-7f4a2e00af0915a5", model="Keller Musterweg"
    )
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert diagnostics["device"]["model"] == "**REDACTED**"
    assert "Musterweg" not in json.dumps(diagnostics)
