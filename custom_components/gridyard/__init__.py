"""The gridyard integration."""

from collections.abc import Mapping
from typing import Any

import aiohttp
from gridyard import GridyardClient
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import CONF_LOCAL_PASSWORD, CONF_SETUP_CODE, CONF_UPDATE_CHECK
from .coordinator import (
    REJECTIONS,
    GridyardConfigEntry,
    GridyardCoordinator,
    GridyardFirmwareCoordinator,
)
from .issues import async_delete_issues

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.UPDATE]


def create_client(hass: HomeAssistant, data: Mapping[str, Any]) -> GridyardClient:
    """Return a client for the data of an entry, with its own HTTP session.

    The library sets the session cookie of the device itself; the cookie jar of a
    shared session would replace it for host names.
    """
    session = async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())
    return GridyardClient(
        session,
        data[CONF_HOST],
        data.get(CONF_SETUP_CODE),
        local_password=data.get(CONF_LOCAL_PASSWORD),
    )


async def async_setup_entry(hass: HomeAssistant, entry: GridyardConfigEntry) -> bool:
    """Set up gridyard from a config entry."""
    client = create_client(hass, entry.data)
    coordinator = GridyardCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    if entry.options.get(CONF_UPDATE_CHECK, True):
        coordinator.firmware = GridyardFirmwareCoordinator(
            hass, entry, coordinator.data.variant
        )
        # Not first_refresh: GitHub being down must not stop the setup.
        await coordinator.firmware.async_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GridyardConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: GridyardConfigEntry) -> None:
    """Delete what is kept outside the entry; the unique ID is the device ID."""
    async_delete_issues(hass, str(entry.unique_id))
    hass.data.get(REJECTIONS, {}).pop(entry.entry_id, None)
