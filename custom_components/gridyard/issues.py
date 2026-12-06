"""Repair issues: no power without the PIN of the meter, and a suspected new meter."""

from gridyard import MeterHint, State
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, HELP_URL

# Quantities that show the meter sends power; an unlocked meter sends one of them.
POWER_QUANTITIES = {"power", "power_import"}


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
    hass: HomeAssistant, device_id: str, name: str, state: State
) -> None:
    """Follow the issues of a device with its latest state."""
    _update_no_power_issue(hass, device_id, state)
    _update_new_meter_issue(hass, device_id, name, state)


def _update_no_power_issue(hass: HomeAssistant, device_id: str, state: State) -> None:
    """Delete the no-power issue once power arrives or the profile changed."""
    issue_id = _no_power_id(device_id)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if issue is None:
        return
    profile_changed = issue.data["profile"] != state.profile_id
    record = state.record
    has_power = record is not None and any(
        value.quantity in POWER_QUANTITIES for value in record.values
    )
    if profile_changed or has_power:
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
