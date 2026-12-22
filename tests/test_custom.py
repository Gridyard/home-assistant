"""Test the custom meter profile in setup and options."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest
from gridyard import (
    CannotConnect,
    ConfigConflict,
    ConfigInvalid,
    CustomProfile,
    DetectResult,
    GridyardError,
    ProfileValue,
    ProfileValues,
    Telegram,
    TelegramCode,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.gridyard.const import (
    CONF_METER_KEY,
    CONF_MODEL,
    CONF_PROFILE,
    CONF_SETUP_CODE,
    CONF_UPDATE_CHECK,
    CONF_VALUES,
    DOMAIN,
)

from . import setup_integration
from .conftest import HOST, SETUP_CODE, detect_result, make_config_entry

CUSTOM = CustomProfile("custom-7f4a2e00af0915a5", "Keller")
IMPORT, POWER, POWER_L1 = "1-0:1.8.0", "1-0:16.7.0", "1-0:36.7.0"


def code(obis: str | None, unit: str | None, value: str) -> TelegramCode:
    """Return a code of a synthetic telegram."""
    return TelegramCode(obis, None, unit, Decimal(value))


TELEGRAM = Telegram(
    family="sml",
    serial={"baud": 9600, "format": "8N1"},
    request=None,
    encrypted=False,
    truncated=False,
    codes=(
        code(IMPORT, "Wh", "12345678.9"),
        code("1-0:1.8.1", "Wh", "1000"),
        code(POWER, "W", "-432.1"),
        code(POWER_L1, "W", "150"),
        code("1-0:1.6.0", "W", "7000"),
    ),
)
UNCLEAR = replace(
    TELEGRAM,
    family="dlms",
    codes=(TelegramCode(None, 1, None, Decimal(5)), code("1-0:1.6.0", "W", "7000")),
)
LOCKED = replace(TELEGRAM, family="dlms", encrypted=True, codes=())


@pytest.fixture
def client(mock_gridyard_client: AsyncMock) -> AsyncMock:
    """Return the client of a device that supports custom profiles and stores none."""
    mock_gridyard_client.supports_custom_profiles.return_value = True
    mock_gridyard_client.custom_profile.return_value = None
    mock_gridyard_client.telegram.return_value = TELEGRAM
    mock_gridyard_client.set_custom_profile.return_value = CUSTOM
    return mock_gridyard_client


class Options:
    """Options flow of the entry."""

    def __init__(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """Keep the entry."""
        self.hass = hass
        self.entry = entry
        self.flow_id = ""

    async def open(self) -> dict:
        """Open the options and return the menu."""
        await setup_integration(self.hass, self.entry)
        result = await self.hass.config_entries.options.async_init(self.entry.entry_id)
        self.flow_id = result["flow_id"]
        return result

    async def send(self, user_input: dict[str, Any] | None = None) -> dict:
        """Answer the current step."""
        return await self.hass.config_entries.options.async_configure(
            self.flow_id, user_input
        )

    async def choose(self, step: str) -> dict:
        """Choose a menu entry and wait for a progress it starts."""
        result = await self.send({"next_step_id": step})
        return await self.after_progress(result)

    async def after_progress(self, result: dict) -> dict:
        """Wait for a progress and return the step after it."""
        if result["type"] is not FlowResultType.SHOW_PROGRESS:
            return result
        await self.hass.async_block_till_done()
        return await self.send()


class Setup(Options):
    """Config flow of a device without profile."""

    async def open(self) -> dict:
        """Enter host and setup code and return the menu."""
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        self.flow_id = result["flow_id"]
        await self.send({CONF_HOST: HOST})
        return await self.send({CONF_SETUP_CODE: SETUP_CODE})

    async def send(self, user_input: dict[str, Any] | None = None) -> dict:
        """Answer the current step."""
        return await self.hass.config_entries.flow.async_configure(
            self.flow_id, user_input
        )


@pytest.fixture
def options(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, client: AsyncMock
) -> Options:
    """Return the options flow of a device that supports custom profiles."""
    return Options(hass, mock_config_entry)


@pytest.fixture
def setup(
    hass: HomeAssistant, device_without_profile: AsyncMock, client: AsyncMock
) -> Setup:
    """Return the config flow of a device without profile."""
    return Setup(hass, MockConfigEntry(domain=DOMAIN))


@pytest.fixture(params=["options", "setup"])
def flow(request: pytest.FixtureRequest) -> Options:
    """Run a test in the options and in the setup."""
    return request.getfixturevalue(request.param)


def suggested(result: dict) -> dict[str, Any]:
    """Return the preset values of a form."""
    return {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }


def choices(result: dict, field: str) -> list[dict[str, str]]:
    """Return the entries of a selection."""
    return result["data_schema"].schema[field].config["options"]


async def test_menu_older_firmware(options: Options, client: AsyncMock) -> None:
    """Test firmware without custom profiles offers none and is not asked for one."""
    client.supports_custom_profiles.return_value = False

    result = await options.open()

    assert result["menu_options"] == ["detect", "settings", "remove"]
    client.custom_profile.assert_not_called()


async def test_values_form(flow: Options) -> None:
    """Test the form shows every clear value with its reading, and lists the others."""
    result = await flow.open()
    assert "custom" in result["menu_options"]
    assert "custom_delete" not in result["menu_options"]

    result = await flow.choose("custom")

    assert result["step_id"] == "custom_values"
    assert choices(result, CONF_VALUES) == [
        {"value": IMPORT, "label": "Energy import: 12345.6789 kWh (1-0:1.8.0)"},
        {"value": "1-0:1.8.1", "label": "Energy import tariff 1: 1 kWh (1-0:1.8.1)"},
        {"value": POWER, "label": "Power: -432.1 W (1-0:16.7.0)"},
        {"value": POWER_L1, "label": "Power L1: 150 W (1-0:36.7.0)"},
    ]
    assert suggested(result) == {CONF_VALUES: [IMPORT, "1-0:1.8.1", POWER, POWER_L1]}
    assert result["description_placeholders"] == {"codes": "- 1-0:1.6.0: 7000 W"}


async def test_store_in_options(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    options: Options,
    client: AsyncMock,
) -> None:
    """Test the device gets the definition and the sensors follow the new profile."""
    await options.open()
    await options.choose("custom")

    result = await options.send({CONF_MODEL: " Keller ", CONF_VALUES: [POWER, IMPORT]})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    state = client.state.return_value
    client.device_info.return_value = replace(
        client.device_info.return_value, profile_id=CUSTOM.id, model=CUSTOM.model
    )
    client.state.return_value = replace(
        state,
        profile_id=CUSTOM.id,
        record=replace(state.record, profile_id=CUSTOM.id, values=()),
    )
    client.profile_values.side_effect = [
        ProfileValues(CUSTOM.id, (ProfileValue("power", 0, 0, required=False),))
    ]
    result = await options.after_progress(result)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    client.set_custom_profile.assert_awaited_once_with(
        {
            "model": "Keller",
            "family": "sml",
            "serial": {"baud": 9600, "format": "8N1"},
            "values": [
                {"quantity": "energy_import", "required": True, "obis": IMPORT},
                {"quantity": "power", "obis": POWER},
            ],
        }
    )
    entry = options.entry
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.device.model == "Keller"
    values = [
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.domain == "sensor" and entity.entity_category is None
    ]
    assert values == ["sm-0123456789ab_power_0_0"]


async def test_store_in_setup(
    hass: HomeAssistant, setup: Setup, client: AsyncMock
) -> None:
    """Test a meter the detection does not know gets a profile during setup."""
    client.wait_for_detect.side_effect = [detect_result(DetectResult.UNKNOWN)]
    result = await setup.open()
    assert result["menu_options"] == ["detect", "profile", "custom"]

    result = await setup.choose("detect")
    assert result["step_id"] == "detect_unknown"
    assert result["menu_options"] == ["custom", "profile"]
    result = await setup.choose("custom")
    result = await setup.send({CONF_MODEL: "Keller", CONF_VALUES: [IMPORT]})
    result = await setup.after_progress(result)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SM-6789AB"
    client.set_custom_profile.assert_awaited_once()
    client.set_profile.assert_not_called()


async def test_unknown_meter_older_firmware(flow: Options, client: AsyncMock) -> None:
    """Test an unknown meter leads to the list when there are no custom profiles."""
    client.supports_custom_profiles.return_value = False
    client.wait_for_detect.side_effect = [detect_result(DetectResult.UNKNOWN)]
    await flow.open()

    result = await flow.choose("detect")

    assert result["step_id"] in ("settings", "profile")
    assert result["errors"] == {"base": "unknown_meter"}


async def test_no_telegram(flow: Options, client: AsyncMock) -> None:
    """Test a device that heard nothing yet detects first."""
    client.telegram.return_value = None
    client.wait_for_detect.side_effect = [detect_result(DetectResult.UNKNOWN)]
    await flow.open()

    result = await flow.choose("custom")
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "custom_no_telegram"

    result = await flow.choose("detect")
    assert result["step_id"] == "detect_unknown"


async def test_locked_telegram(flow: Options, client: AsyncMock) -> None:
    """Test an encrypted meter asks for its key, detects again and offers the values."""
    client.telegram.return_value = LOCKED
    client.wait_for_detect.side_effect = [detect_result(DetectResult.UNKNOWN)]
    await flow.open()

    result = await flow.choose("custom")
    assert result["step_id"] == "detect_meter_key"

    client.telegram.return_value = replace(TELEGRAM, encrypted=True)
    result = await flow.send({CONF_METER_KEY: "0" * 32})
    result = await flow.after_progress(result)
    assert result["step_id"] == "detect_unknown"
    result = await flow.choose("custom")
    assert result["step_id"] == "custom_values"


async def test_no_clear_values(flow: Options, client: AsyncMock) -> None:
    """Test a telegram without a clear value shows its codes instead of a form."""
    client.telegram.return_value = UNCLEAR
    await flow.open()

    result = await flow.choose("custom")

    assert result["step_id"] == "custom_no_values"
    assert result["description_placeholders"] == {
        "codes": "- #1: 5\n- 1-0:1.6.0: 7000 W"
    }


async def test_read_error(flow: Options, client: AsyncMock) -> None:
    """Test a device that does not answer offers to try again."""
    client.telegram.side_effect = CannotConnect("refused")
    await flow.open()

    result = await flow.choose("custom")

    assert result["step_id"] == "detect_offline"


def many_values() -> Telegram:
    """Return a telegram with 18 clear values, more than a profile takes."""
    codes = [code(f"1-0:{c}.8.{e}", "Wh", "1") for c in (1, 2) for e in range(9)]
    return replace(TELEGRAM, codes=tuple(codes))


async def test_preset_at_most_16(flow: Options, client: AsyncMock) -> None:
    """Test a telegram with more values presets only as many as a profile takes."""
    client.telegram.return_value = many_values()
    await flow.open()

    result = await flow.choose("custom")

    assert len(choices(result, CONF_VALUES)) == 18
    assert len(suggested(result)[CONF_VALUES]) == 16


async def test_input_errors(flow: Options, client: AsyncMock) -> None:
    """Test name and number of values are checked, and the form keeps the input."""
    client.telegram.return_value = many_values()
    await flow.open()
    result = await flow.choose("custom")
    every_code = [choice["value"] for choice in choices(result, CONF_VALUES)]

    result = await flow.send({CONF_MODEL: "  ", CONF_VALUES: []})
    assert result["errors"] == {CONF_MODEL: "invalid_model", CONF_VALUES: "no_values"}

    result = await flow.send({CONF_MODEL: "Keller", CONF_VALUES: every_code})
    assert result["errors"] == {CONF_VALUES: "too_many_values"}
    assert suggested(result) == {CONF_MODEL: "Keller", CONF_VALUES: every_code}

    with pytest.raises(InvalidData):
        await flow.send({CONF_MODEL: "Keller", CONF_VALUES: ["1-0:1.6.0"]})
    client.set_custom_profile.assert_not_called()


STORE_ERRORS = {
    "model": (
        ConfigInvalid("custom-profile: CONFIG_INVALID (model)", field="model"),
        {CONF_MODEL: "invalid_model"},
    ),
    "value": (
        ConfigInvalid("custom-profile: CONFIG_INVALID", field="values.1.obis"),
        {"base": "custom_rejected"},
    ),
    "busy": (ConfigConflict("custom-profile: CONFIG_CONFLICT"), {"base": "busy"}),
    "offline": (CannotConnect("refused"), {"base": "cannot_connect"}),
    "no-restart": (GridyardError("no restart"), {"base": "not_applied"}),
    "unexpected": (RuntimeError("boom"), {"base": "unknown"}),
}


@pytest.mark.parametrize("case", STORE_ERRORS.values(), ids=STORE_ERRORS.keys())
async def test_store_errors(
    flow: Options, client: AsyncMock, case: tuple[Exception, dict[str, str]]
) -> None:
    """Test the form comes back with the error and the input, and can be sent again."""
    error, errors = case
    client.set_custom_profile.side_effect = error
    await flow.open()
    await flow.choose("custom")
    typed = {CONF_MODEL: "Keller", CONF_VALUES: [IMPORT]}

    result = await flow.after_progress(await flow.send(typed))
    assert result["step_id"] == "custom_values"
    assert result["errors"] == errors
    assert suggested(result) == typed

    client.set_custom_profile.side_effect = None
    result = await flow.after_progress(await flow.send(typed))
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("active", [True, False])
async def test_edit(options: Options, client: AsyncMock, *, active: bool) -> None:
    """Test the stored profile presets its name, and its values while it is active."""
    client.custom_profile.return_value = CUSTOM
    if active:
        client.profile_values.side_effect = None
        client.profile_values.return_value = ProfileValues(
            CUSTOM.id, (ProfileValue("power", 0, 0, required=False, obis=POWER),)
        )
    await options.open()

    result = await options.choose("custom")

    every_code = [choice["value"] for choice in choices(result, CONF_VALUES)]
    assert suggested(result) == {
        CONF_MODEL: "Keller",
        CONF_VALUES: [POWER] if active else every_code,
    }


async def test_stored_profile_in_list(
    hass: HomeAssistant, flow: Options, client: AsyncMock
) -> None:
    """Test a stored profile comes first in the list and can be selected again."""
    client.custom_profile.return_value = CUSTOM
    await flow.open()
    in_options = not isinstance(flow, Setup)

    result = await flow.choose("settings" if in_options else "profile")
    assert choices(result, CONF_PROFILE)[0] == {
        "value": CUSTOM.id,
        "label": f"Keller ({CUSTOM.id})",
    }
    typed: dict[str, Any] = {CONF_PROFILE: CUSTOM.id}
    if in_options:
        typed[CONF_UPDATE_CHECK] = True
    result = await flow.after_progress(await flow.send(typed))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    client.set_profile.assert_awaited_once_with(CUSTOM.id)


@pytest.mark.parametrize("active", [True, False])
async def test_delete(
    hass: HomeAssistant, options: Options, client: AsyncMock, *, active: bool
) -> None:
    """Test deleting the profile reloads the entry only if the device read with it."""
    # With the options saved before; the first save would reload the entry as well.
    options.entry = make_config_entry({CONF_UPDATE_CHECK: True})
    client.custom_profile.return_value = CUSTOM
    if active:
        client.device_info.return_value = replace(
            client.device_info.return_value, profile_id=CUSTOM.id
        )
        client.state.return_value = replace(
            client.state.return_value, profile_id=CUSTOM.id
        )
    result = await options.open()
    assert result["menu_options"] == [
        "detect",
        "settings",
        "custom",
        "custom_delete",
        "remove",
    ]

    result = await options.choose("custom_delete")
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"] == {"model": "Keller"}
    client.delete_custom_profile.assert_not_called()
    result = await options.after_progress(await options.send({}))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    client.delete_custom_profile.assert_awaited_once_with()
    assert client.device_info.await_count == (2 if active else 1)


async def test_delete_error(options: Options, client: AsyncMock) -> None:
    """Test a failed deletion can be tried again."""
    client.custom_profile.return_value = CUSTOM
    client.delete_custom_profile.side_effect = ConfigConflict("custom-profile")
    await options.open()
    await options.choose("custom_delete")

    result = await options.after_progress(await options.send({}))

    assert result["step_id"] == "custom_delete"
    assert result["errors"] == {"base": "busy"}


async def test_readings_not_logged(
    flow: Options, client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test neither a reading nor the name of the meter gets into the log."""
    caplog.set_level("DEBUG", logger="custom_components.gridyard")
    client.set_custom_profile.side_effect = STORE_ERRORS["value"][0]
    await flow.open()
    await flow.choose("custom")
    await flow.after_progress(
        await flow.send({CONF_MODEL: "Keller", CONF_VALUES: [IMPORT]})
    )

    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.gridyard")
    ]
    assert any("rejected the custom profile" in message for message in ours)
    assert not [m for m in ours if "Keller" in m or "12345" in m]


async def test_closed_by_user(
    hass: HomeAssistant, options: Options, client: AsyncMock
) -> None:
    """Test closing the dialog while the device restarts leaves the entry working."""
    release = asyncio.Event()

    async def store(_definition: dict[str, Any]) -> CustomProfile:
        await release.wait()
        return CUSTOM

    client.set_custom_profile.side_effect = store
    await options.open()
    await options.choose("custom")
    result = await options.send({CONF_MODEL: "Keller", CONF_VALUES: [IMPORT]})
    assert result["type"] is FlowResultType.SHOW_PROGRESS

    hass.config_entries.options.async_abort(options.flow_id)
    release.set()
    await hass.async_block_till_done()

    assert options.entry.state is ConfigEntryState.LOADED
