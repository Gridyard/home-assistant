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
    CustomProfileChanged,
    DetectResult,
    GridyardError,
    ProfileDefinition,
    ProfileUnknown,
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
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.gridyard.const import (
    CONF_METER_KEY,
    CONF_MODEL,
    CONF_PROFILE,
    CONF_SETUP_CODE,
    CONF_UPDATE_CHECK,
    CONF_VALUES,
    DOMAIN,
    ISSUE_URL,
)

from . import setup_integration
from .conftest import CUSTOM, HOST, SETUP_CODE, detect_result, make_config_entry

# Values in the form: quantity, tariff and phase.
IMPORT, IMPORT_T1 = "energy_import-0-0", "energy_import-1-0"
POWER, POWER_L1, POWER_L2 = "power-0-0", "power-0-1", "power-0-2"


def code(obis: str | None, unit: str | None, value: str) -> TelegramCode:
    """Return a code of a synthetic telegram."""
    return TelegramCode(obis, None, unit, Decimal(value))


TELEGRAM = Telegram(
    age_ms=5000,
    family="sml",
    serial={"baud": 9600, "format": "8N1"},
    request=None,
    encrypted=False,
    truncated=False,
    codes=(
        code("1-0:1.8.0", "Wh", "12345678.9"),
        code("1-0:1.8.1", "Wh", "1000"),
        code("1-0:16.7.0", "W", "-432.1"),
        code("1-0:36.7.0", "W", "150"),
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
        {"value": IMPORT_T1, "label": "Energy import tariff 1: 1 kWh (1-0:1.8.1)"},
        {"value": POWER, "label": "Power: -432.1 W (1-0:16.7.0)"},
        {"value": POWER_L1, "label": "Power L1: 150 W (1-0:36.7.0)"},
    ]
    assert suggested(result) == {CONF_VALUES: [IMPORT, IMPORT_T1, POWER, POWER_L1]}
    assert result["description_placeholders"] == {"codes": "- 1-0:1.6.0: 7000 W"}


PAST = code("1-0:1.8.0*96", "Wh", "5000")


@pytest.mark.parametrize(
    "codes",
    [(PAST, *TELEGRAM.codes), (*TELEGRAM.codes, PAST)],
    ids=["past-first", "past-last"],
)
async def test_past_billing_period(
    flow: Options, client: AsyncMock, codes: tuple[TelegramCode, ...]
) -> None:
    """Test the form shows the present meter reading, wherever a past one stands."""
    client.telegram.return_value = replace(TELEGRAM, codes=codes)
    await flow.open()

    result = await flow.choose("custom")

    assert choices(result, CONF_VALUES)[0] == {
        "value": IMPORT,
        "label": "Energy import: 12345.6789 kWh (1-0:1.8.0)",
    }
    others = result["description_placeholders"]["codes"].splitlines()
    assert sorted(others) == ["- 1-0:1.6.0: 7000 W", "- 1-0:1.8.0*96: 5 kWh"]


async def test_only_past_billing_period(flow: Options, client: AsyncMock) -> None:
    """Test a past meter reading alone is not offered for a new profile."""
    client.telegram.return_value = replace(TELEGRAM, codes=(PAST, *TELEGRAM.codes[2:]))
    await flow.open()

    result = await flow.choose("custom")

    assert [choice["value"] for choice in choices(result, CONF_VALUES)] == [
        POWER,
        POWER_L1,
    ]
    assert "- 1-0:1.8.0*96: 5 kWh" in result["description_placeholders"]["codes"]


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
                {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
                {"quantity": "power", "obis": "1-0:16.7.0"},
            ],
        },
        replaces=None,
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


@pytest.mark.parametrize("outcome", ["ambiguous", "failed"])
async def test_custom_after_other_results(
    flow: Options, client: AsyncMock, outcome: str
) -> None:
    """Test an unclear detection leads to a custom profile as well as to a retry."""
    status = detect_result(
        DetectResult(outcome), candidates=("sml-ebz-dd3", "iec-apator-12ec3")
    )
    client.wait_for_detect.side_effect = [status]
    await flow.open()

    result = await flow.choose("detect")
    assert result["step_id"] == f"detect_{outcome}"
    assert "custom" in result["menu_options"]
    assert {"detect", "detect_choose"} & set(result["menu_options"])

    result = await flow.choose("custom")
    assert result["step_id"] == "custom_values"


async def test_ambiguous_candidates(flow: Options, client: AsyncMock) -> None:
    """Test the candidates of the detection can still be chosen."""
    candidates = ("sml-ebz-dd3", "iec-apator-12ec3")
    status = detect_result(DetectResult.AMBIGUOUS, candidates=candidates)
    client.wait_for_detect.side_effect = [status]
    await flow.open()
    await flow.choose("detect")

    result = await flow.choose("detect_choose")
    assert result["step_id"] == "detect_choose"
    assert [choice["value"] for choice in choices(result, CONF_PROFILE)] == [
        *candidates
    ]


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
        "codes": "- #1: 5\n- 1-0:1.6.0: 7000 W",
        "issue_url": ISSUE_URL,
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
    codes = [code("1-0:16.7.0", "W", "1"), *codes[:17]]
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

    for model in ("  ", "ä" * 51, 'Zähler "Keller"'):
        result = await flow.send({CONF_MODEL: model, CONF_VALUES: []})
        assert result["errors"] == {
            CONF_MODEL: "invalid_model",
            CONF_VALUES: "no_values",
        }

    result = await flow.send({CONF_MODEL: "Keller", CONF_VALUES: every_code})
    assert result["errors"] == {CONF_VALUES: "too_many_values"}
    assert suggested(result) == {CONF_MODEL: "Keller", CONF_VALUES: every_code}

    with pytest.raises(InvalidData):
        await flow.send({CONF_MODEL: "Keller", CONF_VALUES: ["power-0-3"]})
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


async def test_old_telegram(flow: Options, client: AsyncMock) -> None:
    """Test an old telegram says so, and offers a new detection or to go on."""
    client.telegram.return_value = replace(TELEGRAM, age_ms=150_000)
    await flow.open()

    result = await flow.choose("custom")
    assert result["step_id"] == "custom_old"
    assert result["menu_options"] == ["detect", "custom_continue"]
    assert result["description_placeholders"] == {"minutes": "2"}

    result = await flow.choose("custom_continue")
    assert result["step_id"] == "custom_values"


@pytest.mark.parametrize("age_ms", [0, 59_999])
async def test_recent_telegram(flow: Options, client: AsyncMock, age_ms: int) -> None:
    """Test a telegram up to 1 min old goes straight to the form."""
    client.telegram.return_value = replace(TELEGRAM, age_ms=age_ms)
    await flow.open()

    result = await flow.choose("custom")

    assert result["step_id"] == "custom_values"


async def test_locked_by_pin(flow: Options, client: AsyncMock) -> None:
    """Test a meter without power names the PIN before a profile is created."""
    client.telegram.return_value = replace(TELEGRAM, codes=TELEGRAM.codes[:2])
    await flow.open()

    result = await flow.choose("custom")
    assert result["step_id"] == "custom_no_power"
    assert result["menu_options"][:2] == ["detect", "custom_values"]

    # Some meters never send power.
    result = await flow.choose("custom_values")
    assert result["type"] is FlowResultType.FORM
    assert suggested(result) == {CONF_VALUES: [IMPORT, IMPORT_T1]}


async def test_truncated_telegram(flow: Options, client: AsyncMock) -> None:
    """Test the list of codes shows that the meter sends more of them."""
    client.telegram.return_value = replace(TELEGRAM, truncated=True)
    await flow.open()

    result = await flow.choose("custom")

    assert result["description_placeholders"] == {"codes": "- 1-0:1.6.0: 7000 W\n- …"}


async def test_german(hass: HomeAssistant, flow: Options) -> None:
    """Test names and numbers in the language of Home Assistant."""
    hass.config.language = "de"
    await flow.open()

    result = await flow.choose("custom")

    labels = [choice["label"] for choice in choices(result, CONF_VALUES)]
    assert "12345,6789 kWh (1-0:1.8.0)" in labels[0]
    assert labels[2] == "Leistung: -432,1 W (1-0:16.7.0)"


# Nothing of this comes from a telegram, except the code of the meter reading.
READING = {
    "family": "sml",
    "serial": {"baud": 9600, "format": "8N1"},
    "request": {"interval_s": 300, "start_baud": 300},
    "quirks": {"direction": {"status": "1-0:1.8.0", "bit": 11}},
}
STORED = ProfileDefinition(
    CUSTOM.id,
    READING,
    (
        ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0"),
        ProfileValue("power", 0, 0, required=True, obis="1-0:1.7.0"),
        ProfileValue("newer", 0, 2, required=False, obis="1-0:99.7.0"),
    ),
)


@pytest.fixture
def stored(client: AsyncMock) -> AsyncMock:
    """Return the client of a device that stores a custom profile."""
    client.custom_profile.return_value = CUSTOM
    client.profile_definition.return_value = STORED
    return client


@pytest.mark.parametrize(
    "telegram",
    [
        None,
        replace(TELEGRAM, codes=TELEGRAM.codes[:1]),
        replace(TELEGRAM, family="dlms", encrypted=True, codes=()),
        replace(TELEGRAM, family="iec62056-21"),
        replace(TELEGRAM, age_ms=359_000),
    ],
    ids=["none", "locked-by-pin", "locked", "other-meter", "within-interval"],
)
async def test_edit_loses_nothing(
    flow: Options, stored: AsyncMock, telegram: Telegram | None
) -> None:
    """Test only the name changes, whatever the meter sends at the moment."""
    stored.telegram.return_value = telegram
    result = await flow.open()
    assert "custom_edit" in result["menu_options"]

    result = await flow.choose("custom_edit")
    assert result["step_id"] == "custom_edit_direction"
    preset = suggested(result)
    assert preset == {CONF_MODEL: "Keller", CONF_VALUES: [IMPORT, POWER, "newer-0-2"]}
    stored.profile_definition.assert_awaited_once_with(CUSTOM.id)
    result = await flow.after_progress(
        await flow.send({**preset, CONF_MODEL: "Garage"})
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    stored.set_custom_profile.assert_awaited_once_with(
        {
            **READING,
            "model": "Garage",
            "values": [value.to_json() for value in STORED.values],
        },
        replaces=CUSTOM.id,
    )


async def test_edit_form(flow: Options, stored: AsyncMock) -> None:
    """Test values without a reading have a dash, and new ones are not selected."""
    await flow.open()

    result = await flow.choose("custom_edit")

    assert choices(result, CONF_VALUES) == [
        {"value": IMPORT, "label": "Energy import: 12345.6789 kWh (1-0:1.8.0)"},
        {"value": POWER, "label": "Power: \N{EN DASH} (1-0:1.7.0)"},
        {"value": "newer-0-2", "label": "newer: \N{EN DASH} (1-0:99.7.0)"},
        {"value": IMPORT_T1, "label": "Energy import tariff 1: 1 kWh (1-0:1.8.1)"},
        {"value": POWER_L1, "label": "Power L1: 150 W (1-0:36.7.0)"},
    ]
    codes = result["description_placeholders"]["codes"]
    # The standard says this is the power, but the profile has that from another code.
    assert codes == "- 1-0:16.7.0: -432.1 W\n- 1-0:1.6.0: 7000 W"

    typed = {CONF_MODEL: "Keller", CONF_VALUES: [IMPORT, POWER_L1]}
    await flow.after_progress(await flow.send(typed))
    definition = stored.set_custom_profile.await_args.args[0]
    assert definition["request"] == READING["request"]
    assert "quirks" not in definition
    assert definition["values"] == [
        {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
        {"quantity": "power", "phase": 1, "obis": "1-0:36.7.0"},
    ]


@pytest.mark.parametrize(
    ("codes", "reading"),
    [
        ((PAST, *TELEGRAM.codes), "12345.6789 kWh"),
        ((*TELEGRAM.codes, PAST), "12345.6789 kWh"),
        ((PAST, *TELEGRAM.codes[1:]), "5 kWh"),
    ],
    ids=["past-first", "past-last", "past-only"],
)
async def test_edit_past_billing_period(
    flow: Options,
    stored: AsyncMock,
    codes: tuple[TelegramCode, ...],
    reading: str,
) -> None:
    """Test the form shows what the device reads: the present value if there is one."""
    stored.telegram.return_value = replace(TELEGRAM, codes=codes)
    await flow.open()

    result = await flow.choose("custom_edit")

    label = choices(result, CONF_VALUES)[0]["label"]
    assert label == f"Energy import: {reading} (1-0:1.8.0)"


async def test_edit_other_meter(flow: Options, stored: AsyncMock) -> None:
    """Test the readings and values of another meter are not in the form."""
    stored.telegram.return_value = replace(TELEGRAM, family="iec62056-21")
    await flow.open()

    result = await flow.choose("custom_edit")

    assert [choice["label"] for choice in choices(result, CONF_VALUES)] == [
        "Energy import: \N{EN DASH} (1-0:1.8.0)",
        "Power: \N{EN DASH} (1-0:1.7.0)",
        "newer: \N{EN DASH} (1-0:99.7.0)",
    ]
    assert result["description_placeholders"] == {"codes": "\N{EN DASH}"}


async def test_edit_old_telegram(flow: Options, stored: AsyncMock) -> None:
    """Test the age counts on top of the interval, and going on returns to the edit.

    The step is not that of a new profile: a detection can select another profile.
    """
    stored.telegram.return_value = replace(TELEGRAM, age_ms=360_000)
    await flow.open()

    result = await flow.choose("custom_edit")
    assert result["step_id"] == "custom_edit_old"
    assert result["description_placeholders"] == {"minutes": "6"}

    result = await flow.choose("custom_continue")
    assert result["step_id"] == "custom_edit_direction"


@pytest.mark.parametrize("section", ["config", "options"])
@pytest.mark.parametrize(
    ("language", "step", "hint"),
    [
        ("de", "custom_edit_old", "Dein eigenes Profil bleibt gespeichert"),
        ("en", "custom_edit_old", "Your own profile stays stored"),
        ("de", "custom_edit_direction", "die Leistung immer ohne Minus"),
        ("en", "custom_edit_direction", "never has a minus"),
    ],
)
async def test_edit_hints(
    hass: HomeAssistant, section: str, language: str, step: str, hint: str
) -> None:
    """Test the steps of an edit have a text that says what differs."""
    texts = await async_get_translations(hass, language, section, {DOMAIN})

    assert hint in texts[f"component.{DOMAIN}.{section}.step.{step}.description"]


async def test_edit_without_direction_bit(flow: Options, stored: AsyncMock) -> None:
    """Test only a profile with the bit gets the form that explains the direction."""
    reading = {key: value for key, value in READING.items() if key != "quirks"}
    stored.profile_definition.return_value = replace(STORED, reading=reading)
    await flow.open()

    result = await flow.choose("custom_edit")

    assert result["step_id"] == "custom_edit_values"


async def test_edit_error(flow: Options, stored: AsyncMock) -> None:
    """Test the edit form comes back with the error and the input."""
    stored.set_custom_profile.side_effect = ConfigConflict("custom-profile")
    await flow.open()
    await flow.choose("custom_edit")
    typed = {CONF_MODEL: "Garage", CONF_VALUES: [IMPORT]}

    result = await flow.after_progress(await flow.send(typed))

    assert result["step_id"] == "custom_edit_direction"
    assert result["errors"] == {"base": "busy"}
    assert suggested(result) == typed


async def test_edit_changed_meanwhile(flow: Options, stored: AsyncMock) -> None:
    """Test an edit does not overwrite a profile that the app stored meanwhile."""
    stored.set_custom_profile.side_effect = CustomProfileChanged("custom-profile")
    await flow.open()
    await flow.choose("custom_edit")

    typed = {CONF_MODEL: "Garage", CONF_VALUES: [IMPORT]}
    result = await flow.after_progress(await flow.send(typed))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "custom_changed"
    assert stored.set_custom_profile.await_args.kwargs == {"replaces": CUSTOM.id}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ProfileUnknown("profile-values"), {"reason": "custom_changed"}),
        (CannotConnect("refused"), {"step_id": "detect_offline"}),
    ],
)
async def test_edit_not_readable(
    flow: Options, stored: AsyncMock, error: Exception, expected: dict[str, str]
) -> None:
    """Test a profile that another window deleted, and a device that is offline."""
    stored.profile_definition.side_effect = error
    await flow.open()

    result = await flow.choose("custom_edit")

    assert expected.items() <= result.items()


async def test_create_beside_stored_profile(flow: Options, stored: AsyncMock) -> None:
    """Test a new profile takes nothing from the stored one, also after an edit."""
    stored.wait_for_detect.side_effect = [detect_result(DetectResult.UNKNOWN)]
    stored.telegram.return_value = replace(TELEGRAM, age_ms=3_600_000)
    await flow.open()
    await flow.choose("custom_edit")
    result = await flow.choose("detect")
    assert result["step_id"] == "detect_unknown"
    assert result["menu_options"][:2] == ["custom_edit", "custom"]

    stored.telegram.return_value = TELEGRAM
    result = await flow.choose("custom")
    assert suggested(result) == {CONF_VALUES: [IMPORT, IMPORT_T1, POWER, POWER_L1]}
    typed = {CONF_MODEL: "Neu", CONF_VALUES: [IMPORT]}
    await flow.after_progress(await flow.send(typed))

    definition = stored.set_custom_profile.await_args.args[0]
    assert definition.keys() == {"model", "family", "serial", "values"}


async def test_custom_profile_not_readable(
    flow: Options, client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the dialog opens without the custom profile if only that fails."""
    client.custom_profile.side_effect = CannotConnect(f"{HOST} refused")

    result = await flow.open()

    assert result["type"] is FlowResultType.MENU
    assert "detect" in result["menu_options"]
    assert not {"custom", "custom_edit"} & set(result["menu_options"])
    assert "Cannot read the custom profile of the device: CannotConnect" in caplog.text
    assert HOST not in caplog.text


async def test_active_profile_not_readable(options: Options, client: AsyncMock) -> None:
    """Test the settings can be saved if only reading the active profile fails."""
    client.device_info.return_value = replace(
        client.device_info.return_value, profile_id=CUSTOM.id, model=CUSTOM.model
    )
    client.state.return_value = replace(client.state.return_value, profile_id=CUSTOM.id)
    client.custom_profile.side_effect = CannotConnect("refused")
    await options.open()

    result = await options.choose("settings")
    assert choices(result, CONF_PROFILE)[0] == {
        "value": CUSTOM.id,
        "label": f"Keller ({CUSTOM.id})",
    }
    assert suggested(result)[CONF_PROFILE] == CUSTOM.id
    result = await options.send({CONF_PROFILE: CUSTOM.id, CONF_UPDATE_CHECK: False})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_UPDATE_CHECK: False}
    client.set_profile.assert_not_called()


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
        "custom_edit",
        "custom",
        *(["custom_sign", "custom_propose"] if active else []),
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
    client.delete_custom_profile.assert_awaited_once_with(CUSTOM.id)
    assert client.device_info.await_count == (2 if active else 1)


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (ConfigConflict("custom-profile"), "busy"),
        (CustomProfileChanged("custom-profile"), "custom_changed"),
    ],
)
async def test_delete_error(
    options: Options, client: AsyncMock, error: Exception, shown: str
) -> None:
    """Test a failed deletion says why; another profile stays."""
    client.custom_profile.return_value = CUSTOM
    client.delete_custom_profile.side_effect = error
    await options.open()
    await options.choose("custom_delete")

    result = await options.after_progress(await options.send({}))

    assert result["step_id"] == "custom_delete"
    assert result["errors"] == {"base": shown}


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

    async def store(_definition: dict[str, Any], **_: str | None) -> CustomProfile:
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
