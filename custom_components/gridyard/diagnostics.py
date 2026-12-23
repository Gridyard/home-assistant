"""Diagnostics download of a gridyard entry."""

from dataclasses import asdict
from typing import Any

from gridyard import DeviceInfo
from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import (
    CONF_LOCAL_PASSWORD,
    CONF_METER_KEY,
    CONF_SETUP_CODE,
    CUSTOM_PROFILE_PREFIX,
)
from .coordinator import GridyardConfigEntry

# The meter key is never stored in Home Assistant; redacted in case that changes.
TO_REDACT = {CONF_HOST, CONF_LOCAL_PASSWORD, CONF_METER_KEY, CONF_SETUP_CODE}


def _short(device_id: str) -> str:
    """Keep only the last 6 characters of the device_id."""
    return f"…{device_id[-6:]}"


def _model(device: DeviceInfo) -> str | None:
    """Return the meter model; the user typed the one of a custom profile."""
    if (device.profile_id or "").startswith(CUSTOM_PROFILE_PREFIX):
        return REDACTED
    return device.model


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GridyardConfigEntry
) -> dict[str, Any]:
    """Return entry, device and state, without what identifies the household.

    That is secrets, readings, device_id, the name of the Wi-Fi and of a custom profile.
    """
    coordinator = entry.runtime_data
    device = coordinator.device
    firmware = coordinator.firmware
    state = coordinator.data
    record = state.record
    profile_values = coordinator.profile_values
    return {
        "entry": {
            "data": async_redact_data(entry.data, TO_REDACT),
            "options": async_redact_data(entry.options, TO_REDACT),
        },
        "device": {
            **asdict(device),
            "device_id": _short(state.device_id),
            "model": _model(device),
            # Whether the device stores one helps; the name can hold that of a person.
            "wifi_ssid": None if device.wifi_ssid is None else REDACTED,
        },
        "state": {
            "device_id": _short(state.device_id),
            "firmware": state.firmware,
            "variant": state.variant,
            "mode": state.mode,
            "uptime_ms": state.uptime_ms,
            "profile_id": state.profile_id,
            "axes": {name: asdict(axis) for name, axis in state.axes.items()},
            "detect": None if state.detect is None else asdict(state.detect),
            "meter_hint": state.meter_hint,
            "meter_hint_reason": state.meter_hint_reason,
            "check": None if state.check is None else asdict(state.check),
            "diag": state.diag,
        },
        # What the profile reads and, as of the setup, what the device adds from the
        # telegram; None if the firmware has no list.
        "profile_values": None
        if profile_values is None
        else {
            "profile_id": profile_values.profile_id,
            "values": [
                {
                    "q": value.quantity,
                    "t": value.tariff,
                    "p": value.phase,
                    "required": value.required,
                    "added": value.added,
                }
                for value in profile_values.values
            ],
        },
        "record": None
        if record is None
        else {
            "quality": record.quality.value,
            "age_ms": record.age_ms,
            "profile_id": record.profile_id,
            # Which values the meter sends, not the readings: downloads end up in
            # public issues, and readings are personal data.
            "values": [
                {"q": value.quantity, "t": value.tariff, "p": value.phase}
                for value in record.values
            ],
        },
        "firmware_release": None
        if firmware is None or not firmware.last_update_success or firmware.data is None
        else asdict(firmware.data),
    }
