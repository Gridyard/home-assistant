"""Repair issues: no power without the PIN of the meter, and a suspected new meter."""

from time import monotonic

from gridyard import MeterHint, ProfileValues, Quality, State
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, HELP_URL, NO_POWER_AFTER, NO_POWER_MAX_GAP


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


def _new_meter_id(device_id: str) -> str:
    return f"new_meter_{device_id}"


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
    _update_new_meter_issue(hass, device_id, name, state)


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


def _update_new_meter_issue(
    hass: HomeAssistant, device_id: str, name: str, state: State
) -> None:
    """Show the new-meter issue while the device suspects a new meter."""
    issue_id = _new_meter_id(device_id)
    if state.meter_hint is not MeterHint.REPLACED_SUSPECTED:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="new_meter",
        translation_placeholders={"name": name},
    )


@callback
def async_delete_issues(hass: HomeAssistant, device_id: str) -> None:
    """Delete the issues of a device whose entry is removed."""
    ir.async_delete_issue(hass, DOMAIN, _no_power_id(device_id))
    ir.async_delete_issue(hass, DOMAIN, _new_meter_id(device_id))
