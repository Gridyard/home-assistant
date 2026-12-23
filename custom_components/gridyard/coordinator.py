"""Coordinators: device state every 5 s, firmware releases every 6 h."""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace

from gridyard import (
    MANIFEST_URL,
    CannotConnect,
    DeviceInfo,
    FirmwareRelease,
    FirmwareTooOld,
    GridyardClient,
    GridyardError,
    InvalidAuth,
    LocalPasswordRequired,
    ProfileValues,
    ReleaseNotFound,
    SessionLost,
    SetupCodeRequired,
    State,
    fetch_release,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .const import (
    DOMAIN,
    FIRMWARE_CHECK_INTERVAL,
    MANIFEST_URL_ENV,
    OTHER_DEVICE_RETRY_DELAY,
    REJECTED_RETRY_DELAYS,
    UPDATE_INTERVAL,
)
from .issues import NoPowerWatch, async_update_issues

_LOGGER = logging.getLogger(__name__)

# Rejections of the stored code or password in a row, per entry ID. Not in the
# coordinator: every retry of a setup creates a new one.
REJECTIONS: HassKey[dict[str, int]] = HassKey(f"{DOMAIN}_rejections")

type GridyardConfigEntry = ConfigEntry[GridyardCoordinator]


class GridyardFirmwareCoordinator(DataUpdateCoordinator[FirmwareRelease | None]):
    """Read the manifest of the device variant in the latest release every 6 h.

    Exists only while the update check is on, so no request goes to GitHub
    otherwise. A device that reports no variant gets no release, so nothing is
    read for it.
    """

    config_entry: GridyardConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GridyardConfigEntry,
        variant: str | None,
    ) -> None:
        """Initialize the coordinator for the variant the device reports."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} firmware",
            update_interval=FIRMWARE_CHECK_INTERVAL,
        )
        self.variant = variant
        self._url = os.environ.get(MANIFEST_URL_ENV, MANIFEST_URL)

    async def _async_update_data(self) -> FirmwareRelease | None:
        """Read the release; without one there is no offer, and an error is logged."""
        if self.variant is None:
            return None
        try:
            return await fetch_release(
                async_get_clientsession(self.hass), self.variant, self._url
            )
        except ReleaseNotFound:
            _LOGGER.debug("No firmware release for %s yet", self.variant)
            return None
        except GridyardError as err:
            msg = f"Firmware manifest: {err}"
            raise UpdateFailed(msg) from err


class GridyardCoordinator(DataUpdateCoordinator[State]):
    """Read the latest record and device state every UPDATE_INTERVAL."""

    config_entry: GridyardConfigEntry
    device: DeviceInfo
    # Values the active profile reads; None if the firmware predates the list.
    profile_values: ProfileValues | None = None
    firmware: GridyardFirmwareCoordinator | None = None
    # Set during a firmware update, from the upload to the end of the trial boot (up to
    # 11 min); polling pauses and keeps the last state. The library reads state itself
    # meanwhile; on the local path the device needs these reads to confirm the firmware.
    updating = False
    # Set once the reload for a new profile is scheduled; the reload replaces this
    # coordinator, so it schedules one reload per profile change.
    _reload_scheduled = False

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GridyardConfigEntry,
        client: GridyardClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self._no_power = NoPowerWatch()

    async def _async_setup(self) -> None:
        """Read device-info and the values of the profile, for device and sensors."""
        with self._map_errors():
            self.device = await self.client.device_info()
        self._check_device(self.device.device_id)
        with self._map_errors():
            self.profile_values = await self._read_profile_values()

    async def _async_update_data(self) -> State:
        """Read state from the device, except while a firmware upload runs."""
        if self.updating:
            return self.data
        with self._map_errors():
            state = await self.client.state()
        self._check_device(state.device_id)
        if state.firmware != self.device.firmware:
            # Other firmware may have the list, or other values in the profile.
            with self._map_errors():
                self.profile_values = await self._read_profile_values()
            self._set_firmware(state.firmware)
        if state.profile_id != self.device.profile_id:
            self._reload_for_profile(state.profile_id)
        self._check_firmware(state.variant)
        async_update_issues(
            self.hass,
            self.device.device_id,
            self.config_entry.title,
            state,
            lacks_power=self._no_power.lacks_power(state, self.profile_values),
        )
        return state

    @contextmanager
    def _map_errors(self) -> Iterator[None]:
        """Turn library errors into the errors the coordinator expects.

        A rejected login asks the user only after several rejections in a row. A device
        that pauses logins raises LoginPaused, which does not count as one. If the
        device takes the one that the entry lacks, only the user can help: ask at once.
        """
        rejections = self.hass.data.setdefault(REJECTIONS, {})
        entry_id = self.config_entry.entry_id
        try:
            yield
        except (LocalPasswordRequired, SetupCodeRequired) as err:
            rejections.pop(entry_id, None)
            raise ConfigEntryAuthFailed(str(err)) from err
        except InvalidAuth as err:
            msg = "The device rejected the login"
            count = rejections.pop(entry_id, 0)
            if count == len(REJECTED_RETRY_DELAYS):
                raise ConfigEntryAuthFailed(msg) from err
            rejections[entry_id] = count + 1
            if count == 0:
                # Home Assistant logs only the first of several failed updates, which
                # can be a lost connection. Neither code nor host belong here.
                _LOGGER.warning(
                    "%s rejected the login, trying again before asking the user",
                    self.config_entry.title,
                )
            # During setup Home Assistant ignores the delay and uses its own: 5 s,
            # doubled with every retry.
            delay = REJECTED_RETRY_DELAYS[count].total_seconds()
            msg = f"{msg}, trying again before asking the user"
            raise UpdateFailed(msg, retry_after=delay) from err
        except GridyardError as err:
            raise UpdateFailed(str(err)) from err
        rejections.pop(entry_id, None)

    def _check_device(self, device_id: str) -> None:
        """Refuse another device at the address of the entry.

        A setup code opens only its own device, but several can have the same local
        password. After a change of addresses the entry would show another meter.
        """
        if device_id != self.config_entry.unique_id:
            msg = "Another gridyard device answers at the address of this entry"
            delay = OTHER_DEVICE_RETRY_DELAY.total_seconds()
            raise UpdateFailed(msg, retry_after=delay)

    async def _read_profile_values(self) -> ProfileValues | None:
        """Return the values the active profile reads, None if the list is missing.

        Older firmware has none. A broken one must not stop the readings either: the
        sensors then follow the records.
        """
        try:
            return await self.client.profile_values()
        except FirmwareTooOld:
            return None
        except CannotConnect, SessionLost, InvalidAuth:
            raise
        except GridyardError as err:
            _LOGGER.warning(
                "Cannot read which values the meter profile has, "
                "sensors follow the records instead: %s",
                err,
            )
            return None

    def _set_firmware(self, firmware: str) -> None:
        """Show a new firmware in the device registry, after any kind of update."""
        self.device = replace(self.device, firmware=firmware)
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, self.device.device_id), self.config_entry.entry_id
        )
        if device is not None:
            registry.async_update_device(device.id, sw_version=firmware)

    def _check_firmware(self, variant: str | None) -> None:
        """Read the manifest of a new variant, such as after a flash over USB."""
        if self.firmware is None or self.firmware.variant == variant:
            return
        self.firmware.variant = variant
        self.config_entry.async_create_task(self.hass, self.firmware.async_refresh())

    def _reload_for_profile(self, profile_id: str | None) -> None:
        """Reload the entry after the profile changed outside the options flow.

        Device model and sensors follow the profile from device-info, which the
        entry reads on setup. The check waits while the entry sets up or unloads,
        and while an options flow is open: that flow reloads the entry itself when
        it changes the profile, and needs the client of this coordinator until then.
        """
        entry = self.config_entry
        if self._reload_scheduled:
            return
        if entry.state is not ConfigEntryState.LOADED:
            return
        options_flows = self.hass.config_entries.options.async_progress_by_handler(
            entry.entry_id, include_uninitialized=True
        )
        if options_flows:
            return
        _LOGGER.info(
            "Meter profile changed on the device from %s to %s, reloading",
            self.device.profile_id,
            profile_id,
        )
        self._reload_scheduled = True
        if profile_id is not None:
            async_remove_value_sensors(self.hass, entry.entry_id)
        self.hass.config_entries.async_schedule_reload(entry.entry_id)


@callback
def async_remove_value_sensors(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the sensors of the old profile; the reload adds the new values.

    Value sensors have no entity category; diagnostic sensors stay.
    """
    registry = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(registry, entry_id):
        if entry.domain == Platform.SENSOR and entry.entity_category is None:
            registry.async_remove(entry.entity_id)
