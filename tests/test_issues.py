"""Test the repair issues: no power without the PIN, and what the device noticed.

The rows NP1 to NP12, NM1 to NM9 and SC1 to SC15 are in matrix.md.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from gridyard import (
    CannotConnect,
    CheckCause,
    CheckResult,
    DetectResult,
    FirmwareTooOld,
    MeterHint,
    MeterHintReason,
    ProfileValue,
    ProfileValues,
    Quality,
    SelfCheck,
    State,
    Value,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.gridyard.const import (
    DOMAIN,
    HELP_URL,
    NO_POWER_AFTER,
    NO_POWER_MAX_GAP,
    UPDATE_INTERVAL,
)

from . import setup_integration
from .conftest import DEVICE_ID, detect_result, profile_values

NO_POWER_ISSUE = f"no_power_{DEVICE_ID}"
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


def issues(hass: HomeAssistant) -> dict[str, ir.IssueEntry]:
    """Return the issues of the integration by translation key."""
    return {
        issue.translation_key: issue
        for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
    }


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
    assert set(issues(hass)) == {"no_power", "new_meter"}

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issues(hass) == {}


EBZ = "sml-ebz-dd3"
APATOR = "iec-apator-12ec3"
LINES = (1, 2, 3)


def reads(*keys: tuple[str, int], profile_id: str | None = EBZ) -> ProfileValues:
    """Return a profile that reads (quantity, phase) besides the meter reading."""
    return ProfileValues(
        profile_id=profile_id,
        values=tuple(
            ProfileValue(quantity, tariff=0, phase=phase, required=False)
            for quantity, phase in (("energy_import", 0), *keys)
        ),
    )


def sends(state: State, *keys: tuple[str, int], value: str = "0") -> State:
    """Return state whose record has (quantity, phase) besides the meter reading."""
    values = tuple(
        Value(quantity, 0, phase, Decimal(value))
        for quantity, phase in (("energy_import", 0), *keys)
    )
    return replace(state, record=replace(state.record, values=values))


async def poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, duration: timedelta
) -> None:
    """Let the coordinator poll for duration."""
    for _ in range(duration // UPDATE_INTERVAL):
        await next_update(hass, freezer)


@pytest.fixture
def silent_meter(mock_gridyard_client: AsyncMock) -> AsyncMock:
    """Return the client of a meter that sends no power although its profile reads it.

    Nothing was detected, so only the time without power can raise the issue.
    """
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.profile_values.side_effect = None
    mock_gridyard_client.profile_values.return_value = profile_values(state)
    mock_gridyard_client.state.return_value = without_power(state)
    return mock_gridyard_client


@pytest.mark.parametrize(
    "keys",
    [
        [("power", 0)],
        [("power", phase) for phase in LINES],
        [("power_import", 0), ("power_export", 0)],
        [("power_import", 0)],
        [("power_import", phase) for phase in LINES],
        [("power", 1)],  # sml-dzg-dws7412-1-g2-1
        [("power_import", 3)],  # iec-easymeter-q1d
        [("power", 1), ("power", 2)],
        [("power_export", 0)],
    ],
    ids=[
        "total",
        "phases",
        "import-export",
        "import",
        "import-phases",
        "one-phase",
        "import-one-phase",
        "two-phases",
        "export",
    ],
)
async def test_np1_np4_no_power_for_five_minutes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
    keys: list[tuple[str, int]],
) -> None:
    """Test the issue comes after 5 min, not earlier, and stays."""
    silent_meter.profile_values.return_value = reads(*keys)
    await setup_integration(hass, mock_config_entry)

    await poll(hass, freezer, NO_POWER_AFTER - UPDATE_INTERVAL)
    assert no_power_issue(hass) is None

    await next_update(hass, freezer)
    issue = no_power_issue(hass)
    assert issue is not None
    assert issue.translation_key == "no_power"
    assert issue.translation_placeholders == {"name": "SM-6789AB"}
    assert issue.learn_more_url == HELP_URL
    assert issue.is_persistent is True
    assert issue.severity is ir.IssueSeverity.WARNING

    await next_update(hass, freezer)
    assert no_power_issue(hass) == issue


@pytest.mark.parametrize(
    "keys",
    [
        [],
        [("energy_export", 0)],
        [("voltage", 1), ("reactive_power", 0), ("apparent_power", 0)],
    ],
    ids=["meter-reading", "meter-readings", "other-values"],
)
async def test_np2_profile_without_power(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
    keys: list[tuple[str, int]],
) -> None:
    """Test no issue when the profile reads no power."""
    silent_meter.profile_values.return_value = reads(*keys)
    await setup_integration(hass, mock_config_entry)

    await poll(hass, freezer, NO_POWER_AFTER * 2)

    assert no_power_issue(hass) is None


@pytest.mark.parametrize(
    "case",
    [
        ([("power", 0)], [("power", 0)]),
        ([("power_import", 0)], [("power_import", 0)]),
        (
            [("power_import", phase) for phase in LINES],
            [("power_import", phase) for phase in LINES],
        ),
        ([("power", phase) for phase in LINES], [("power", 1)]),
        ([("power_import", 0), ("power_export", 0)], [("power_export", 0)]),
    ],
    ids=["total-0-w", "import-only", "import-phases-only", "one-phase", "export-only"],
)
async def test_np3_meter_sends_power(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
    case: tuple[list[tuple[str, int]], list[tuple[str, int]]],
) -> None:
    """Test no issue when the meter sends any power: it is not locked."""
    profile, keys = case
    silent_meter.profile_values.return_value = reads(*profile)
    silent_meter.state.return_value = sends(silent_meter.state.return_value, *keys)
    await setup_integration(hass, mock_config_entry)

    await poll(hass, freezer, NO_POWER_AFTER * 2)

    assert no_power_issue(hass) is None


def with_quality(state: State, quality: Quality | None) -> State:
    """Return state with a record of this quality, or without one."""
    if quality is None:
        return replace(state, record=None)
    return replace(state, record=replace(state.record, quality=quality))


# Everything the device reports between two valid records; None is no record.
NOT_VALID = [None, *(quality for quality in Quality if quality is not Quality.VALID)]


@pytest.mark.parametrize("quality", NOT_VALID)
async def test_np5_never_valid(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
    quality: Quality | None,
) -> None:
    """Test no issue without a valid record, however long it takes."""
    valid = silent_meter.state.return_value
    silent_meter.state.return_value = with_quality(valid, quality)
    await setup_integration(hass, mock_config_entry)

    await poll(hass, freezer, NO_POWER_AFTER * 2)

    assert no_power_issue(hass) is None


@pytest.mark.parametrize("quality", NOT_VALID)
async def test_np5_alternating(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
    quality: Quality | None,
) -> None:
    """Test a meter that is stale between its telegrams still gets the issue."""
    valid = silent_meter.state.return_value
    other = with_quality(valid, quality)
    await setup_integration(hass, mock_config_entry)

    for poll_number in range(1, NO_POWER_AFTER // UPDATE_INTERVAL):
        silent_meter.state.return_value = other if poll_number % 3 else valid
        await next_update(hass, freezer)
        assert no_power_issue(hass) is None
    silent_meter.state.return_value = valid
    await next_update(hass, freezer)

    assert no_power_issue(hass) is not None


async def test_np5_long_gap(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test more than 1 min without a valid record starts the time anew."""
    valid = silent_meter.state.return_value
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER - UPDATE_INTERVAL)

    silent_meter.state.return_value = with_quality(valid, Quality.STALE)
    await poll(hass, freezer, NO_POWER_MAX_GAP)
    silent_meter.state.return_value = valid
    await poll(hass, freezer, NO_POWER_AFTER)
    assert no_power_issue(hass) is None

    await next_update(hass, freezer)
    assert no_power_issue(hass) is not None


async def test_np6_power_comes_and_goes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test the issue goes with power and comes back only after 5 min without."""
    silent = silent_meter.state.return_value
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER)
    assert no_power_issue(hass) is not None

    silent_meter.state.return_value = sends(silent, ("power", 0))
    await next_update(hass, freezer)
    assert no_power_issue(hass) is None

    silent_meter.state.return_value = silent
    await poll(hass, freezer, NO_POWER_AFTER)
    assert no_power_issue(hass) is None

    await next_update(hass, freezer)
    assert no_power_issue(hass) is not None


@pytest.mark.parametrize(
    "case",
    [(UPDATE_INTERVAL, True), (NO_POWER_MAX_GAP, False)],
    ids=["one-failed-poll", "longer"],
)
async def test_np7_gap(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
    case: tuple[timedelta, bool],
) -> None:
    """Test a failed poll does not matter, but a longer gap starts the time anew."""
    outage, raised = case
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER - UPDATE_INTERVAL)

    silent_meter.state.side_effect = CannotConnect("refused")
    await poll(hass, freezer, outage)
    silent_meter.state.side_effect = None
    await next_update(hass, freezer)

    assert (no_power_issue(hass) is not None) is raised


async def test_np8_older_firmware(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test no issue without the list; a detection still raises it."""
    silent_meter.profile_values.side_effect = FirmwareTooOld("profile-values")
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER * 2)
    assert no_power_issue(hass) is None

    await detect_reduced_meter(hass, mock_config_entry, silent_meter)

    assert no_power_issue(hass) is not None


async def test_np9_profile_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test another profile deletes the issue and gets its own 5 min."""
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER)
    assert no_power_issue(hass) is not None

    state = silent_meter.state.return_value
    silent_meter.state.return_value = replace(
        state, profile_id=APATOR, record=replace(state.record, profile_id=APATOR)
    )
    silent_meter.device_info.return_value = replace(
        silent_meter.device_info.return_value, profile_id=APATOR
    )
    silent_meter.profile_values.return_value = reads(("power", 0), profile_id=APATOR)
    await next_update(hass, freezer)
    assert no_power_issue(hass) is None

    await poll(hass, freezer, NO_POWER_AFTER - UPDATE_INTERVAL)
    assert no_power_issue(hass) is None
    await next_update(hass, freezer)
    assert no_power_issue(hass).data == {"profile": APATOR}


async def test_np10_list_of_other_profile(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test the list of the old profile says nothing about the new one.

    An open options dialog delays the reload that reads the new list.
    """
    await setup_integration(hass, mock_config_entry)
    await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    state = silent_meter.state.return_value
    silent_meter.state.return_value = replace(
        state, profile_id=APATOR, record=replace(state.record, profile_id=APATOR)
    )

    await poll(hass, freezer, NO_POWER_AFTER * 2)

    assert no_power_issue(hass) is None


async def test_np11_issue_survives_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test a reload keeps the issue, and power deletes it afterwards."""
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await next_update(hass, freezer)
    assert no_power_issue(hass) is not None

    state = silent_meter.state.return_value
    silent_meter.state.return_value = sends(state, ("power", 0))
    await next_update(hass, freezer)
    assert no_power_issue(hass) is None


async def test_np12_ignored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    silent_meter: AsyncMock,
) -> None:
    """Test an issue the user ignores stays ignored while power is missing."""
    await setup_integration(hass, mock_config_entry)
    await poll(hass, freezer, NO_POWER_AFTER)
    ir.async_ignore_issue(hass, DOMAIN, NO_POWER_ISSUE, ignore=True)
    ignored = no_power_issue(hass)
    assert ignored.dismissed_version is not None

    await next_update(hass, freezer)

    assert no_power_issue(hass) == ignored


SUSPECTED = MeterHint.REPLACED_SUSPECTED


@pytest.mark.parametrize(
    ("hint", "reason", "expected"),
    [
        pytest.param(SUSPECTED, None, "new_meter", id="NM1"),
        pytest.param(SUSPECTED, MeterHintReason.UNKNOWN, "new_meter", id="NM1-unknown"),
        pytest.param(SUSPECTED, MeterHintReason.SILENT, "new_meter_silent", id="NM2"),
        pytest.param(SUSPECTED, MeterHintReason.NUMBER, "new_meter_number", id="NM3"),
        pytest.param(SUSPECTED, MeterHintReason.READING, "new_meter_reading", id="NM4"),
        pytest.param(None, MeterHintReason.READING, "reading_jumped", id="NM5"),
        pytest.param(None, None, None, id="NM6"),
        pytest.param(None, MeterHintReason.UNKNOWN, None, id="NM6-unknown"),
        pytest.param(None, MeterHintReason.SILENT, None, id="NM6-silent"),
        pytest.param(None, MeterHintReason.NUMBER, None, id="NM6-number"),
        pytest.param(MeterHint.UNKNOWN, None, None, id="NM7"),
        pytest.param(
            MeterHint.UNKNOWN, MeterHintReason.READING, None, id="NM7-reading"
        ),
    ],
)
async def test_meter_issue(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    hint: MeterHint | None,
    reason: MeterHintReason | None,
    expected: str | None,
) -> None:
    """Test the issue follows hint and reason, and goes once the device drops them."""
    state = mock_gridyard_client.state.return_value
    mock_gridyard_client.state.return_value = replace(
        state, meter_hint=hint, meter_hint_reason=reason
    )
    await setup_integration(hass, mock_config_entry)

    raised = issues(hass)
    assert set(raised) == ({expected} if expected else set())
    for issue in raised.values():
        assert issue.translation_placeholders == {"name": "SM-6789AB"}
        assert issue.is_fixable is False

    mock_gridyard_client.state.return_value = state
    await next_update(hass, freezer)

    assert issues(hass) == {}


async def test_nm8_reason_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> None:
    """Test another reason replaces the issue, also one the user ignores."""
    state = mock_gridyard_client.state.return_value
    silent = replace(
        state, meter_hint=SUSPECTED, meter_hint_reason=MeterHintReason.SILENT
    )
    mock_gridyard_client.state.return_value = silent
    await setup_integration(hass, mock_config_entry)
    issue_id = issues(hass)["new_meter_silent"].issue_id
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)
    await next_update(hass, freezer)
    assert issues(hass)["new_meter_silent"].dismissed_version is not None

    mock_gridyard_client.state.return_value = replace(
        silent, meter_hint_reason=MeterHintReason.NUMBER
    )
    await next_update(hass, freezer)

    raised = issues(hass)
    assert set(raised) == {"new_meter_number"}
    assert raised["new_meter_number"].dismissed_version is None


@pytest.mark.parametrize("reason", [None, *MeterHintReason])
@pytest.mark.parametrize("hint", [None, SUSPECTED])
async def test_nm9_deleted_with_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    hint: MeterHint | None,
    reason: MeterHintReason | None,
) -> None:
    """Test removing the entry deletes the issue, whatever the reason."""
    mock_gridyard_client.state.return_value = replace(
        mock_gridyard_client.state.return_value,
        meter_hint=hint,
        meter_hint_reason=reason,
    )
    await setup_integration(hass, mock_config_entry)

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issues(hass) == {}


def self_check(
    result: CheckResult = CheckResult.MISMATCH,
    cause: CheckCause | None = None,
    factor: float | None = None,
) -> SelfCheck:
    """Return a self-check of the device with the fields the issue uses."""
    return SelfCheck(
        result=result, tests={}, cause=cause, factor=factor, direction_bit=None
    )


def mismatch_issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    """Return the issue about values that do not fit together, if raised."""
    return ir.async_get(hass).async_get_issue(DOMAIN, f"mismatch_{DEVICE_ID}")


@pytest.fixture
async def mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
) -> State:
    """Set up a device that reports a mismatch; return its state."""
    state = replace(mock_gridyard_client.state.return_value, check=self_check())
    mock_gridyard_client.state.return_value = state
    await setup_integration(hass, mock_config_entry)
    assert mismatch_issue(hass) is not None
    return state


@pytest.mark.parametrize(
    ("cause", "factor", "key", "times"),
    [
        pytest.param(CheckCause.SCALE, 10.0, "mismatch_too_high", "10", id="SC1"),
        pytest.param(
            CheckCause.SCALE, 1e6, "mismatch_too_high", "1000000", id="SC1-max"
        ),
        pytest.param(CheckCause.SCALE, 0.1, "mismatch_too_low", "10", id="SC2"),
        pytest.param(CheckCause.SCALE, 0.001, "mismatch_too_low", "1000", id="SC2-kW"),
        pytest.param(
            CheckCause.SCALE, 1e-6, "mismatch_too_low", "1000000", id="SC2-max"
        ),
        pytest.param(CheckCause.SIGN, None, "mismatch_sign", None, id="SC3"),
        pytest.param(CheckCause.SWAPPED, None, "mismatch_swapped", None, id="SC4"),
        pytest.param(CheckCause.UNKNOWN, None, "mismatch_unknown", None, id="SC5"),
        pytest.param(None, None, "mismatch_unknown", None, id="SC5-none"),
        pytest.param(
            CheckCause.SCALE, None, "mismatch_unknown", None, id="SC5-no-factor"
        ),
        pytest.param(CheckCause.SCALE, 1.0, "mismatch_unknown", None, id="SC5-one"),
        pytest.param(CheckCause.SCALE, 0.0, "mismatch_unknown", None, id="SC5-zero"),
    ],
)
async def test_mismatch_cause(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    cause: CheckCause | None,
    factor: float | None,
    key: str,
    times: str | None,
) -> None:
    """Test the issue names the likely cause, and the factor in whole numbers."""
    mock_gridyard_client.state.return_value = replace(
        mock_gridyard_client.state.return_value,
        check=self_check(cause=cause, factor=factor),
    )

    await setup_integration(hass, mock_config_entry)

    issue = mismatch_issue(hass)
    assert issue is not None
    assert issue.translation_key == key
    placeholders = {"name": "SM-6789AB"} | ({"factor": times} if times else {})
    assert issue.translation_placeholders == placeholders
    assert issue.is_fixable is False
    assert issue.is_persistent is True


@pytest.mark.parametrize(
    "check",
    [
        None,
        *(
            self_check(result)
            for result in CheckResult
            if result is not CheckResult.MISMATCH
        ),
    ],
    ids=lambda check: "none" if check is None else check.result.value,
)
async def test_sc6_no_mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    check: SelfCheck | None,
) -> None:
    """Test no issue for any other result and without a self-check."""
    mock_gridyard_client.state.return_value = replace(
        mock_gridyard_client.state.return_value, check=check
    )

    await setup_integration(hass, mock_config_entry)

    assert issues(hass) == {}


@pytest.mark.parametrize(
    ("check", "stays"),
    [
        pytest.param(self_check(CheckResult.OK), False, id="SC7"),
        pytest.param(self_check(CheckResult.NOT_CHECKABLE), False, id="SC8"),
        pytest.param(self_check(CheckResult.OPEN), True, id="SC9"),
        pytest.param(None, True, id="SC10"),
        pytest.param(self_check(CheckResult.UNKNOWN), True, id="SC10-unknown"),
    ],
)
async def test_mismatch_ends(  # noqa: PLR0913
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_gridyard_client: AsyncMock,
    mismatch: State,
    check: SelfCheck | None,
    *,
    stays: bool,
) -> None:
    """Test which results delete the issue."""
    before = mismatch_issue(hass)

    mock_gridyard_client.state.return_value = replace(mismatch, check=check)
    await next_update(hass, freezer)

    assert mismatch_issue(hass) == (before if stays else None)


async def test_sc9_restart_of_the_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_gridyard_client: AsyncMock,
    mismatch: State,
) -> None:
    """Test mismatch, open, mismatch keeps an issue the user ignores."""
    issue_id = mismatch_issue(hass).issue_id
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)
    ignored = mismatch_issue(hass)
    assert ignored.dismissed_version is not None

    for result in (CheckResult.OPEN, CheckResult.MISMATCH):
        mock_gridyard_client.state.return_value = replace(
            mismatch, check=self_check(result)
        )
        await next_update(hass, freezer)

        assert mismatch_issue(hass) == ignored


@pytest.mark.parametrize("profile_id", ["sml-other", None])
async def test_sc11_profile_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_gridyard_client: AsyncMock,
    mismatch: State,
    profile_id: str | None,
) -> None:
    """Test another profile or none deletes the issue; the check starts anew."""
    check = None if profile_id is None else self_check(CheckResult.OPEN)
    mock_gridyard_client.state.return_value = replace(
        mismatch, profile_id=profile_id, check=check
    )
    await next_update(hass, freezer)

    assert mismatch_issue(hass) is None


async def test_sc12_other_profile_does_not_fit_either(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_gridyard_client: AsyncMock,
    mismatch: State,
) -> None:
    """Test ignoring the issue does not hide the one of another profile."""
    issue_id = mismatch_issue(hass).issue_id
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)

    mock_gridyard_client.state.return_value = replace(mismatch, profile_id="sml-other")
    await next_update(hass, freezer)

    issue = mismatch_issue(hass)
    assert issue is not None
    assert issue.dismissed_version is None
    assert issue.data == {"profile": "sml-other"}


async def test_sc13_cause_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_gridyard_client: AsyncMock,
    mismatch: State,
) -> None:
    """Test the text follows the cause, and an ignored issue stays ignored."""
    issue_id = mismatch_issue(hass).issue_id
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)

    mock_gridyard_client.state.return_value = replace(
        mismatch, check=self_check(cause=CheckCause.SWAPPED)
    )
    await next_update(hass, freezer)

    issue = mismatch_issue(hass)
    assert issue.translation_key == "mismatch_swapped"
    assert issue.dismissed_version is not None


async def test_sc14_reload_while_open(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gridyard_client: AsyncMock,
    mismatch: State,
) -> None:
    """Test the issue outlives a reload while the device reports open."""
    before = mismatch_issue(hass)
    mock_gridyard_client.state.return_value = replace(
        mismatch, check=self_check(CheckResult.OPEN)
    )

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mismatch_issue(hass) == before


@pytest.mark.usefixtures("mismatch")
async def test_sc15_deleted_with_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test removing the entry deletes the issue."""
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issues(hass) == {}
