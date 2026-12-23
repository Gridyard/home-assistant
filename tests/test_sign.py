"""Test the check of the sign of the power for a custom profile."""

from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from gridyard import (
    CannotConnect,
    ConfigConflict,
    ConfigInvalid,
    CustomProfileChanged,
    DetectResult,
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

from custom_components.gridyard.const import CONF_MODEL, CONF_VALUES, DOMAIN

from .conftest import CUSTOM, detect_result
from .test_custom import Options

STORED = ProfileDefinition(
    CUSTOM.id,
    {"family": "sml", "serial": {"baud": 9600, "format": "8N1"}, "quirks": {"new": 1}},
    (
        ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0"),
        ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0"),
        ProfileValue("voltage", 0, 1, required=False, obis="1-0:32.7.0"),
    ),
)
READ_MENU = ["custom_sign_drawing", "custom_sign_feeding"]
DASH = "\N{EN DASH}"


def telegram(status: int | None, power: str | None = "1234.5") -> Telegram:
    """Return a telegram with the status word at the meter reading, as many send it."""
    codes = [TelegramCode("1-0:1.8.0", None, "Wh", Decimal(1000), status)]
    if power is not None:
        codes.append(TelegramCode("1-0:16.7.0", None, "W", Decimal(power)))
    return Telegram(
        age_ms=2000,
        family="sml",
        serial={"baud": 9600, "format": "8N1"},
        request=None,
        encrypted=False,
        truncated=False,
        codes=tuple(codes),
    )


# SML_DIRECTION_IMPORT and SML_DIRECTION_EXPORT of the firmware.
DRAWING, FEEDING = telegram(0x10104), telegram(0x10904, "800")


@pytest.fixture
def client(device_with_custom_profile: AsyncMock) -> AsyncMock:
    """Return the client of a device that reads with its custom profile."""
    client = device_with_custom_profile
    client.profile_definition.return_value = STORED
    client.set_custom_profile.return_value = replace(
        CUSTOM, id="custom-0000000000000001"
    )
    return client


@pytest.fixture
def options(
    hass: HomeAssistant, client: AsyncMock, mock_config_entry: MockConfigEntry
) -> Options:
    """Return the options flow of that device."""
    return Options(hass, mock_config_entry)


async def read(options: Options, client: AsyncMock, *samples: tuple) -> dict:
    """Open the check and read the given sides."""
    await options.open()
    result = await options.choose("custom_sign")
    for side, sample in samples:
        client.telegram.side_effect = [sample]
        result = await options.choose(f"custom_sign_{side}")
    return result


async def test_store_direction(options: Options, client: AsyncMock) -> None:
    """Test both readings, the question with the minus, and the stored profile."""
    result = await options.open()
    assert "custom_sign" in result["menu_options"]

    result = await options.choose("custom_sign")
    assert result["step_id"] == "custom_sign_read"
    assert result["menu_options"] == READ_MENU
    assert result["description_placeholders"] == {"drawing": DASH, "feeding": DASH}

    client.telegram.return_value = DRAWING
    result = await options.choose("custom_sign_drawing")
    assert result["step_id"] == "custom_sign_read"
    assert result["description_placeholders"] == {
        "drawing": "1234.5 W",
        "feeding": DASH,
    }

    client.telegram.return_value = FEEDING
    result = await options.choose("custom_sign_feeding")
    assert result["step_id"] == "custom_sign_found"
    assert result["menu_options"] == ["custom_sign_accept", "custom_sign"]
    assert result["description_placeholders"] == {
        "drawing": "1234.5 W",
        "feeding": "-800 W",
    }
    client.set_custom_profile.assert_not_awaited()

    result = await options.choose("custom_sign_accept")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    client.set_custom_profile.assert_awaited_once_with(
        {
            "model": "Keller",
            **STORED.reading,
            "quirks": {"new": 1, "direction": {"status": "1-0:1.8.0", "bit": 11}},
            "values": [value.to_json() for value in STORED.values],
        },
        replaces=CUSTOM.id,
    )


async def test_any_order_and_again(options: Options, client: AsyncMock) -> None:
    """Test feeding in can come first, and a no starts over without storing."""
    result = await read(options, client, ("feeding", FEEDING), ("drawing", DRAWING))
    assert result["step_id"] == "custom_sign_found"

    result = await options.choose("custom_sign")

    assert result["step_id"] == "custom_sign_read"
    assert result["description_placeholders"] == {"drawing": DASH, "feeding": DASH}
    client.set_custom_profile.assert_not_awaited()


async def test_rejected_bit_is_not_stored(options: Options, client: AsyncMock) -> None:
    """Test a bit the user rejected does not get into a later edit of the profile."""
    result = await read(options, client, ("drawing", DRAWING), ("feeding", FEEDING))
    assert result["step_id"] == "custom_sign_found"
    client.profile_definition.side_effect = CannotConnect("refused")
    result = await options.choose("custom_sign")
    assert result["step_id"] == "detect_offline"

    client.profile_definition.side_effect = None
    client.telegram.side_effect = None
    client.telegram.return_value = FEEDING
    client.wait_for_detect.side_effect = [detect_result(DetectResult.UNKNOWN)]
    result = await options.choose("detect")
    assert result["step_id"] == "detect_unknown"
    await options.choose("custom_edit")
    values = ["energy_import-0-0", "power-0-0"]
    result = await options.send({CONF_MODEL: "Garage", CONF_VALUES: values})
    result = await options.after_progress(result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    definition = client.set_custom_profile.await_args.args[0]
    assert definition["model"] == "Garage"
    assert definition["quirks"] == {"new": 1}


@pytest.mark.parametrize("last", [False, True], ids=["past-first", "past-last"])
async def test_past_billing_period(
    options: Options, client: AsyncMock, *, last: bool
) -> None:
    """Test the present power and status word count, not those of a past period."""
    past = (
        TelegramCode("1-0:1.8.0*96", None, "Wh", Decimal(5), 0x10904),
        TelegramCode("1-0:16.7.0*96", None, "W", Decimal(-7)),
    )
    drawing, feeding = (
        replace(now, codes=(*now.codes, *past) if last else (*past, *now.codes))
        for now in (DRAWING, FEEDING)
    )

    result = await read(options, client, ("drawing", drawing), ("feeding", feeding))

    assert result["step_id"] == "custom_sign_found"
    assert result["description_placeholders"] == {
        "drawing": "1234.5 W",
        "feeding": "-800 W",
    }
    await options.choose("custom_sign_accept")
    definition = client.set_custom_profile.await_args.args[0]
    assert definition["quirks"]["direction"] == {"status": "1-0:1.8.0", "bit": 11}


@pytest.mark.parametrize(
    ("drawing", "feeding"),
    [
        (telegram(0x1C0104), telegram(0x1C1104)),
        (telegram(0x1), telegram(0x61)),
        (telegram(0x182), telegram(0x982)),
        (DRAWING, DRAWING),
        (FEEDING, DRAWING),
        (DRAWING, telegram(0x10904, "0")),
        (DRAWING, telegram(0x10904, None)),
    ],
    ids=[
        "one-line",
        "two-bits",
        "bit-the-device-ignores",
        "same",
        "mixed-up",
        "0-watt",
        "no-power",
    ],
)
async def test_unclear(
    options: Options, client: AsyncMock, drawing: Telegram, feeding: Telegram
) -> None:
    """Test no suggestion without a clear bit; the user can read again or stop."""
    result = await read(options, client, ("drawing", drawing), ("feeding", feeding))

    assert result["step_id"] == "custom_sign_unclear"
    assert result["menu_options"] == [*READ_MENU, "save"]
    assert "-" not in result["description_placeholders"]["feeding"]

    result = await options.choose("save")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    client.set_custom_profile.assert_not_awaited()


async def test_unclear_then_clear(options: Options, client: AsyncMock) -> None:
    """Test one new reading is enough after a mistake."""
    result = await read(
        options,
        client,
        ("drawing", DRAWING),
        ("feeding", DRAWING),
        ("feeding", FEEDING),
    )

    assert result["step_id"] == "custom_sign_found"


@pytest.mark.parametrize("side", ["drawing", "feeding"])
@pytest.mark.parametrize(
    ("sample", "reason"),
    [
        (telegram(0x10904, "-800"), "custom_sign_signed"),
        (telegram(None), "custom_sign_unsupported"),
    ],
)
async def test_nothing_to_set(
    options: Options, client: AsyncMock, side: str, sample: Telegram, reason: str
) -> None:
    """Test one reading is enough for a meter with a minus or without status words."""
    result = await read(options, client, (side, sample))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"values": STORED.values[:1]}, "custom_sign_no_power"),
        ({"reading": {"family": "iec62056-21"}}, "custom_sign_unsupported"),
    ],
)
async def test_profile_without_direction(
    options: Options, client: AsyncMock, change: dict, reason: str
) -> None:
    """Test a profile that cannot have the bit ends the check before any reading."""
    client.profile_definition.return_value = replace(STORED, **change)

    result = await read(options, client)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    client.telegram.assert_not_awaited()


@pytest.mark.parametrize(
    "sample",
    [
        None,
        CannotConnect("refused"),
        replace(FEEDING, age_ms=60_000),
        replace(FEEDING, from_detection=True),
        replace(FEEDING, family="dlms"),
    ],
    ids=["none", "offline", "old", "detection", "other-meter"],
)
async def test_nothing_new(
    options: Options, client: AsyncMock, sample: Telegram | Exception | None
) -> None:
    """Test a telegram that does not show the present keeps the other reading."""
    result = await read(options, client, ("drawing", DRAWING), ("feeding", sample))

    assert result["step_id"] == "custom_sign_failed"
    assert result["menu_options"] == READ_MENU
    assert result["description_placeholders"] == {
        "drawing": "1234.5 W",
        "feeding": DASH,
    }

    client.telegram.side_effect = [FEEDING]
    result = await options.choose("custom_sign_feeding")
    assert result["step_id"] == "custom_sign_found"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConfigConflict("custom-profile"), "busy"),
        (ConfigInvalid("custom-profile", field="quirks.direction"), "sign_rejected"),
    ],
)
async def test_store_error(
    options: Options, client: AsyncMock, error: Exception, expected: str
) -> None:
    """Test an error is shown, and a second try stores the same bit."""
    await read(options, client, ("drawing", DRAWING), ("feeding", FEEDING))
    client.set_custom_profile.side_effect = error

    result = await options.choose("custom_sign_accept")
    assert result["step_id"] == "custom_sign_store"
    assert result["errors"] == {"base": expected}

    client.set_custom_profile.side_effect = None
    result = await options.after_progress(await options.send({}))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    first, second = client.set_custom_profile.await_args_list
    assert first == second


async def test_changed_meanwhile(options: Options, client: AsyncMock) -> None:
    """Test the bit does not go into a profile that the app stored meanwhile."""
    await read(options, client, ("drawing", DRAWING), ("feeding", FEEDING))
    client.set_custom_profile.side_effect = CustomProfileChanged("custom-profile")

    result = await options.choose("custom_sign_accept")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "custom_changed"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ProfileUnknown("profile-values"), {"reason": "custom_changed"}),
        (CannotConnect("refused"), {"step_id": "detect_offline"}),
    ],
)
async def test_profile_not_readable(
    options: Options, client: AsyncMock, error: Exception, expected: dict[str, str]
) -> None:
    """Test a profile that is gone, and a device that is offline."""
    client.profile_definition.side_effect = error

    result = await read(options, client)

    assert expected.items() <= result.items()


async def test_only_for_active_profile(options: Options, client: AsyncMock) -> None:
    """Test no check while the device reads with another profile."""
    state = client.state.return_value
    client.state.return_value = replace(state, profile_id="sml-emh-ed300l")

    result = await options.open()

    assert "custom_edit" in result["menu_options"]
    assert "custom_sign" not in result["menu_options"]


@pytest.mark.parametrize("language", ["de", "en"])
async def test_texts(hass: HomeAssistant, language: str) -> None:
    """Test each step, menu entry and end of the check has a text."""
    texts = await async_get_translations(hass, language, "options", {DOMAIN})
    prefix = f"component.{DOMAIN}.options"

    for step, menu in {
        "read": READ_MENU,
        "failed": READ_MENU,
        "unclear": [*READ_MENU, "save"],
        "found": ["custom_sign_accept", "custom_sign"],
    }.items():
        name = f"{prefix}.step.custom_sign_{step}"
        assert "{drawing}" in texts[f"{name}.description"]
        assert "{feeding}" in texts[f"{name}.description"]
        assert all(texts[f"{name}.menu_options.{entry}"] for entry in menu)
    assert texts[f"{prefix}.step.init.menu_options.custom_sign"]
    assert texts[f"{prefix}.step.custom_sign_store.description"]
    assert texts[f"{prefix}.error.sign_rejected"]
    for reason in ("signed", "unsupported", "no_power"):
        assert texts[f"{prefix}.abort.custom_sign_{reason}"]
