"""Test suggesting the meter of a custom profile for the list of the firmware."""

import json
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from gridyard import (
    CannotConnect,
    ProfileDefinition,
    ProfileUnknown,
    ProfileValue,
    Telegram,
    TelegramCode,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.gridyard.const import DOMAIN

from .conftest import CUSTOM, DEVICE_ID, HOST, SETUP_CODE
from .test_custom import Options, suggested

STORED = ProfileDefinition(
    CUSTOM.id,
    {
        "family": "sml",
        "serial": {"baud": 9600, "format": "8N1"},
        "quirks": {"direction": {"status": "1-0:1.8.0", "bit": 11}},
    },
    (
        ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0"),
        ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0"),
    ),
)
# Readings, a status word and a meter number that must not get out.
TELEGRAM = Telegram(
    age_ms=2000,
    family="sml",
    serial={"baud": 9600, "format": "8N1"},
    request=None,
    encrypted=False,
    truncated=False,
    codes=(
        TelegramCode("1-0:96.1.0", None, None, Decimal(87654321)),
        TelegramCode("1-0:1.8.0", None, "Wh", Decimal("9988776.5"), 0x7F10904),
        TelegramCode("1-0:16.7.0", None, "W", Decimal(4711)),
        TelegramCode("1-0:81.7.4", None, "°", Decimal(119)),
    ),
)
PLATE = {"manufacturer": "Holley", "model": "DTZ (541) & more"}
PRIVATE = [
    *("87654321", "96.1.0", "9988776", "99887765", "7f10904", "133236996", "4711"),
    *("119", CUSTOM.id, CUSTOM.model, DEVICE_ID, HOST, SETUP_CODE),
]


@pytest.fixture
def client(device_with_custom_profile: AsyncMock) -> AsyncMock:
    """Return the client of a device that reads with its custom profile."""
    device_with_custom_profile.profile_definition.return_value = STORED
    device_with_custom_profile.telegram.return_value = TELEGRAM
    return device_with_custom_profile


@pytest.fixture
def options(
    hass: HomeAssistant, client: AsyncMock, mock_config_entry: MockConfigEntry
) -> Options:
    """Return the options flow of that device."""
    return Options(hass, mock_config_entry)


def fields(url: str) -> dict[str, str]:
    """Return what a link fills in."""
    assert urlsplit(url)[:3] == ("https", "github.com", "/Gridyard/firmware/issues/new")
    query = parse_qs(urlsplit(url).query, strict_parsing=True)
    return {name: value for name, (value,) in query.items()}


async def test_link(options: Options, client: AsyncMock) -> None:
    """Test the link fills in what the dialog shows, and nothing private is in there."""
    result = await options.open()
    assert "custom_propose" in result["menu_options"]
    result = await options.choose("custom_propose")
    assert result["type"] is FlowResultType.FORM
    assert suggested(result) == {}

    result = await options.send(PLATE)

    assert result["step_id"] == "custom_propose_link"
    shown = result["description_placeholders"]
    filled = fields(shown["url"])
    assert filled == {
        "template": "meter.yml",
        "title": "Meter: Holley DTZ (541) & more",
        "proposal": shown["proposal"],
    }
    assert json.loads(shown["proposal"]) == {
        "schema": 1,
        **PLATE,
        "definition": {
            **STORED.reading,
            "values": [value.to_json() for value in STORED.values],
        },
        "codes": [
            {"obis": "1-0:1.8.0", "unit": "Wh", "e": -1},
            {"obis": "1-0:16.7.0", "unit": "W"},
            {"obis": "1-0:81.7.4", "unit": "°"},
        ],
    }
    text = " ".join([shown["url"], *filled.values()]).casefold()
    assert [private for private in PRIVATE if private.casefold() in text] == []
    # Either would end the link in the text of the dialog.
    assert not set("() \n") & set(shown["url"])

    result = await options.choose("save")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    client.set_custom_profile.assert_not_awaited()


async def test_too_long_for_a_link(options: Options, client: AsyncMock) -> None:
    """Test a meter with many codes: the text is there to copy, the link is short."""
    codes = tuple(
        TelegramCode(f"1-0:{group}.25.0", None, "varh", Decimal("1.234"))
        for group in range(20, 41)
    )
    long = replace(TELEGRAM, codes=TELEGRAM.codes + codes * 3)
    client.telegram.return_value = long
    await options.open()
    await options.choose("custom_propose")

    result = await options.send(PLATE)

    assert result["step_id"] == "custom_propose_copy"
    shown = result["description_placeholders"]
    assert len(json.loads(shown["proposal"])["codes"]) == 3 + 63
    assert fields(shown["url"]).keys() == {"template", "title"}


async def test_plate_with_meter_number(options: Options) -> None:
    """Test the form comes back with the input and an error per field."""
    await options.open()
    await options.choose("custom_propose")
    typed = {"manufacturer": " ", "model": "DTZ541 1HLY0212345678"}

    result = await options.send(typed)

    assert result["step_id"] == "custom_propose"
    assert result["errors"] == {
        "manufacturer": "invalid_plate",
        "model": "invalid_plate",
    }
    assert suggested(result) == typed
    result = await options.send(PLATE)
    assert result["step_id"] == "custom_propose_link"


@pytest.mark.parametrize(
    ("telegram", "codes"),
    [
        (None, "1-0:1.8.0, 1-0:16.7.0"),
        (replace(TELEGRAM, family="iec62056-21"), "1-0:1.8.0, 1-0:16.7.0"),
        (replace(TELEGRAM, codes=TELEGRAM.codes[:2]), "1-0:16.7.0"),
    ],
    ids=["none", "other-meter", "locked-by-pin"],
)
async def test_incomplete(
    options: Options, client: AsyncMock, telegram: Telegram | None, codes: str
) -> None:
    """Test no suggestion the firmware could not check: it names what is missing."""
    client.telegram.return_value = telegram
    await options.open()

    result = await options.choose("custom_propose")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "custom_propose_incomplete"
    assert result["description_placeholders"] == {"codes": codes}


@pytest.mark.parametrize(
    ("method", "error", "expected"),
    [
        (
            "profile_definition",
            ProfileUnknown("profile-values"),
            {"reason": "custom_changed"},
        ),
        (
            "profile_definition",
            CannotConnect("refused"),
            {"step_id": "detect_offline"},
        ),
        ("telegram", CannotConnect("refused"), {"step_id": "detect_offline"}),
    ],
)
async def test_not_readable(
    options: Options,
    client: AsyncMock,
    method: str,
    error: Exception,
    expected: dict[str, str],
) -> None:
    """Test a profile that is gone, and a device that is offline."""
    getattr(client, method).side_effect = error
    await options.open()

    result = await options.choose("custom_propose")

    assert expected.items() <= result.items()


async def test_only_for_active_profile(options: Options, client: AsyncMock) -> None:
    """Test no suggestion while the device reads with another profile."""
    state = client.state.return_value
    client.state.return_value = replace(state, profile_id="sml-emh-ed300l")

    result = await options.open()

    assert "custom_propose" not in result["menu_options"]


@pytest.mark.parametrize("language", ["de", "en"])
async def test_texts(hass: HomeAssistant, language: str) -> None:
    """Test each step has a text with the proposal and the link."""
    texts = await async_get_translations(hass, language, "options", {DOMAIN})
    prefix = f"component.{DOMAIN}.options"

    for step in ("link", "copy"):
        text = texts[f"{prefix}.step.custom_propose_{step}.description"]
        assert "```json\n{proposal}\n```" in text
        assert "]({url})" in text
        assert texts[f"{prefix}.step.custom_propose_{step}.menu_options.save"]
    assert texts[f"{prefix}.step.init.menu_options.custom_propose"]
    assert texts[f"{prefix}.step.custom_propose.data.manufacturer"]
    assert texts[f"{prefix}.error.invalid_plate"]
    assert "{codes}" in texts[f"{prefix}.abort.custom_propose_incomplete"]
