"""Repair issues: no power without the PIN, a new meter, values that do not match."""

from time import monotonic

from gridyard import (
    CheckCause,
    CheckResult,
    MeterHint,
    MeterHintReason,
    ProfileValues,
    Quality,
    SelfCheck,
    State,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, HELP_URL, NO_POWER_AFTER, NO_POWER_MAX_GAP

# Issues about the meter itself, at most one at a time. Each has its own ID, so that
# ignoring one does not hide the next.
NEW_METER = "new_meter"
NEW_METER_REASONS = {
    MeterHintReason.NUMBER: "new_meter_number",
    MeterHintReason.READING: "new_meter_reading",
    MeterHintReason.SILENT: "new_meter_silent",
}
READING_JUMPED = "reading_jumped"
METER_ISSUES = (NEW_METER, *NEW_METER_REASONS.values(), READING_JUMPED)


class NoPowerWatch:
    """Measure how long a meter sends no power although its profile reads it.

    Only valid records count: a partial one lacks more than power, and the others have
    no current values. They are a gap like a failed poll and do not start the time anew,
    since a meter that sends every 3 to 4 s is stale in between. Only power, another
    profile or no list of its values does.
    """

    def __init__(self) -> None:
        """Start without a record."""
        self._since: float | None = None
        self._last = 0.0

    def lacks_power(self, state: State, profile: ProfileValues | None) -> bool:
        """Take the latest state; return if power is missing for NO_POWER_AFTER."""
        if (
            profile is None
            or not profile.reads_power
            or _power_or_other(state, profile)
        ):
            self._since = None
            return False
        if state.record is None or state.record.quality is not Quality.VALID:
            return False
        now = monotonic()
        if self._since is None or now - self._last > NO_POWER_MAX_GAP.total_seconds():
            self._since = now
        self._last = now
        return now - self._since >= NO_POWER_AFTER.total_seconds()


def _power_or_other(state: State, profile: ProfileValues) -> bool:
    """Return if the state has power, or belongs to another profile."""
    record = state.record
    if record is None:
        return state.profile_id != profile.profile_id
    return (
        record.sends_power
        or not profile.profile_id == state.profile_id == record.profile_id
    )


def _no_power_id(device_id: str) -> str:
    return f"no_power_{device_id}"


def _mismatch_id(device_id: str) -> str:
    return f"mismatch_{device_id}"


@callback
def async_create_no_power_issue(
    hass: HomeAssistant, device_id: str, name: str, profile_id: str
) -> None:
    """Report that the meter sends no power until it is unlocked with its PIN.

    The issue survives a restart of Home Assistant and stays until power arrives or
    the device reads another profile; profile_id is the profile it was raised for.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        _no_power_id(device_id),
        data={"profile": profile_id},
        is_fixable=False,
        is_persistent=True,
        learn_more_url=HELP_URL,
        severity=ir.IssueSeverity.WARNING,
        translation_key="no_power",
        translation_placeholders={"name": name},
    )


@callback
def async_update_issues(
    hass: HomeAssistant, device_id: str, name: str, state: State, *, lacks_power: bool
) -> None:
    """Follow the issues of a device with its latest state.

    lacks_power comes from NoPowerWatch; a detection on the device raises the same
    issue at once.
    """
    _update_no_power_issue(hass, device_id, state)
    if lacks_power and state.profile_id is not None:
        async_create_no_power_issue(hass, device_id, name, state.profile_id)
    _update_meter_issue(hass, device_id, name, state)
    _update_mismatch_issue(hass, device_id, name, state)


def _update_no_power_issue(hass: HomeAssistant, device_id: str, state: State) -> None:
    """Delete the no-power issue once power arrives or the profile changed."""
    issue_id = _no_power_id(device_id)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if issue is None:
        return
    profile_changed = issue.data["profile"] != state.profile_id
    record = state.record
    if profile_changed or (record is not None and record.sends_power):
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def _meter_issue(state: State) -> str | None:
    """Return the issue about the meter itself, None without one.

    A jumped reading without a hint comes from the same meter, as its number shows.
    """
    if state.meter_hint is MeterHint.REPLACED_SUSPECTED:
        return NEW_METER_REASONS.get(state.meter_hint_reason, NEW_METER)
    if state.meter_hint is None and state.meter_hint_reason is MeterHintReason.READING:
        return READING_JUMPED
    return None


def _update_meter_issue(
    hass: HomeAssistant, device_id: str, name: str, state: State
) -> None:
    """Show what the device noticed about the meter, as long as it reports it."""
    current = _meter_issue(state)
    for issue in METER_ISSUES:
        if issue != current:
            ir.async_delete_issue(hass, DOMAIN, f"{issue}_{device_id}")
    if current is None:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{current}_{device_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=current,
        translation_placeholders={"name": name},
    )


def _mismatch_text(check: SelfCheck) -> tuple[str, dict[str, str]]:
    """Return translation key and placeholders for the cause of a mismatch."""
    factor = check.factor
    if check.cause is CheckCause.SCALE and factor is not None:
        if factor > 1:
            return "mismatch_too_high", {"factor": str(round(factor))}
        if 0 < factor < 1:
            return "mismatch_too_low", {"factor": str(round(1 / factor))}
    if check.cause is CheckCause.SIGN:
        return "mismatch_sign", {}
    if check.cause is CheckCause.SWAPPED:
        return "mismatch_swapped", {}
    return "mismatch_unknown", {}


def _update_mismatch_issue(
    hass: HomeAssistant, device_id: str, name: str, state: State
) -> None:
    """Show that the values do not fit together until they do, or cannot be checked.

    After a restart the device reports a stored mismatch as open for a while, so open
    neither raises nor deletes the issue, and it survives a restart of Home Assistant.
    Another profile starts the check anew.
    """
    issue_id = _mismatch_id(device_id)
    result = None if state.check is None else state.check.result
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if issue is not None and (
        issue.data["profile"] != state.profile_id
        or result in {CheckResult.OK, CheckResult.NOT_CHECKABLE}
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    if result is not CheckResult.MISMATCH:
        return
    translation_key, placeholders = _mismatch_text(state.check)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={"profile": state.profile_id},
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=translation_key,
        translation_placeholders={"name": name, **placeholders},
    )


@callback
def async_delete_issues(hass: HomeAssistant, device_id: str) -> None:
    """Delete the issues of a device whose entry is removed."""
    ir.async_delete_issue(hass, DOMAIN, _no_power_id(device_id))
    ir.async_delete_issue(hass, DOMAIN, _mismatch_id(device_id))
    for issue in METER_ISSUES:
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{device_id}")
