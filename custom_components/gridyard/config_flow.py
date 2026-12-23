"""Config flow for the gridyard integration."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import probatio
from gridyard import (
    API,
    ApiUnsupported,
    CannotConnect,
    Catalog,
    DetectStatus,
    DeviceInfo,
    FirmwareTooOld,
    GridyardClient,
    GridyardError,
    InvalidAuth,
    LocalPasswordRequired,
    LoginPaused,
    SessionLost,
    SetupCodeRequired,
    local_password_valid,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from yarl import URL

from .const import (
    CONF_LOCAL_PASSWORD,
    CONF_METER_KEY,
    CONF_PROFILE,
    CONF_SETUP_CODE,
    CONF_UPDATE_CHECK,
    DOMAIN,
)
from .coordinator import GridyardConfigEntry, async_remove_value_sensors
from .custom import CustomFlowMixin
from .detect import DetectFlowMixin
from .issues import async_create_no_power_issue
from .propose import ProposeFlowMixin
from .settings import (
    METER_KEY_SELECTOR,
    add_active_profile,
    meter_key_valid,
    normalize_meter_key,
    profile_encrypted,
    profile_in_catalog,
    profile_schema,
    profile_selector,
    send_settings,
    settings_error,
)
from .sign import SignFlowMixin

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema({probatio.Required(CONF_HOST): str})
STEP_SETUP_CODE_DATA_SCHEMA = probatio.Schema({probatio.Required(CONF_SETUP_CODE): str})
STEP_LOCAL_PASSWORD_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCAL_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)
STEP_METER_KEY_DATA_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_METER_KEY): METER_KEY_SELECTOR}
)
# 12 characters Crockford Base32, as on the label of the device.
SETUP_CODE_PATTERN = re.compile(r"[0-9ABCDEFGHJKMNPQRSTVWXYZ]{12}")


def normalize_setup_code(setup_code: str) -> str:
    """Normalize a typed setup code the way the gridyard app does.

    Crockford Base32: case does not matter, O is read as 0, I and L as 1, spaces
    and hyphens are ignored.
    """
    code = re.sub(r"[\s-]", "", setup_code.upper())
    return code.replace("O", "0").replace("I", "1").replace("L", "1")


def host_valid(host: str) -> bool:
    """Return if this is a bare host name or IP address, without scheme and port."""
    try:
        URL.build(scheme="http", host=host, port=80)
    except ValueError:
        return False
    return True


def device_title(device_id: str) -> str:
    """Return the name on the label and in mDNS, such as SM-ABCDEF."""
    return f"SM-{device_id[-6:].upper()}"


# Form errors of a login; LoginPaused is a CannotConnect, so it comes first. InvalidAuth
# depends on what the user typed.
LOGIN_ERRORS = (
    (LoginPaused, "login_paused"),
    (CannotConnect, "cannot_connect"),
    (SessionLost, "cannot_connect"),
    (ApiUnsupported, "api_unsupported"),
)


class GridyardConfigFlow(CustomFlowMixin, DetectFlowMixin, ConfigFlow, domain=DOMAIN):
    """Handle a config flow for gridyard.

    Steps: host, setup code or local password, and for a device without profile the
    meter: detected by the device, or the profile from the list, the meter key of an
    encrypted meter, and the restart of the device with both; or a custom profile.
    """

    VERSION = 1
    FINISH_STEP = "finish"
    LIST_STEP = "profile"

    def __init__(self) -> None:
        """Initialize the flow."""
        self._host = ""
        # Setup code and local password by their key in the entry, as far as known.
        self._passwords: dict[str, str] = {}
        self._catalog = Catalog(catalog="", profiles=())
        self._profile_id: str | None = None
        self._meter_key: str | None = None
        self._send_task: asyncio.Task[None] | None = None
        self._send_error: str | None = None
        self._no_power_status: DetectStatus | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: GridyardConfigEntry,
    ) -> GridyardOptionsFlow:
        """Return the options flow."""
        return GridyardOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the host of the device."""
        errors = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            if host_valid(self._host):
                return await self._async_step_login()
            errors[CONF_HOST] = "invalid_host"
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a device found by mDNS; a known device gets its new address."""
        properties = discovery_info.properties
        if properties.get("api") != str(API):
            return self.async_abort(reason="api_unsupported")
        device_id = properties.get("id")
        if not device_id:
            return self.async_abort(reason="invalid_discovery_info")
        await self.async_set_unique_id(device_id)
        # The address, not the mDNS name, so the entry does not depend on mDNS.
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.host})
        self._host = discovery_info.host
        self.context["title_placeholders"] = {"name": device_title(device_id)}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether to set up the found device."""
        if user_input is not None:
            return await self._async_step_login()
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"name": device_title(str(self.unique_id))},
        )

    async def _async_step_login(self) -> ConfigFlowResult:
        """Ask for what the device takes: its setup code or its local password.

        If it does not answer, ask for what the entry has, or for the setup code; the
        login then says what is wrong.
        """
        try:
            async with self._client() as client:
                local = await client.uses_local_password()
        except GridyardError:
            local = CONF_LOCAL_PASSWORD in self._passwords
        return await self._async_step_ask(local=local)

    async def _async_step_ask(self, *, local: bool) -> ConfigFlowResult:
        if self.source == SOURCE_REAUTH:
            if local:
                return await self.async_step_reauth_password()
            return await self.async_step_reauth_confirm()
        if local:
            return await self.async_step_local_password()
        return await self.async_step_setup_code()

    async def async_step_setup_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the setup code and check it with a session."""
        return await self._async_login_form("setup_code", CONF_SETUP_CODE, user_input)

    async def async_step_local_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the local password and check it with a session."""
        return await self._async_login_form(
            "local_password", CONF_LOCAL_PASSWORD, user_input
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after the device did not take what the entry has."""
        self._host = entry_data[CONF_HOST]
        self._passwords = {
            key: entry_data[key]
            for key in (CONF_SETUP_CODE, CONF_LOCAL_PASSWORD)
            if key in entry_data
        }
        return await self._async_step_login()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the setup code again and check it with a session."""
        return await self._async_login_form(
            "reauth_confirm", CONF_SETUP_CODE, user_input
        )

    async def async_step_reauth_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new local password and check it with a session."""
        return await self._async_login_form(
            "reauth_password", CONF_LOCAL_PASSWORD, user_input
        )

    async def _async_login_form(
        self, step_id: str, key: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Ask for the setup code or the local password, by its key in the entry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info, errors = await self._async_login(key, user_input[key])
            except (LocalPasswordRequired, SetupCodeRequired) as err:
                # The password was set or deleted while the form was open.
                local = isinstance(err, LocalPasswordRequired)
                return await self._async_step_ask(local=local)
            if info is not None:
                return await self._async_logged_in(info)
        placeholders = None
        if self.source == SOURCE_REAUTH:
            placeholders = {"name": self._get_reauth_entry().title}
        if key == CONF_LOCAL_PASSWORD:
            schema = STEP_LOCAL_PASSWORD_DATA_SCHEMA
        else:
            schema = STEP_SETUP_CODE_DATA_SCHEMA
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _async_logged_in(self, info: DeviceInfo) -> ConfigFlowResult:
        """Store the login of an existing entry, or go on with a new device."""
        # An open flow of the discovery does not stop this one: the user just typed the
        # code here. Home Assistant closes the other one once the entry exists.
        await self.async_set_unique_id(info.device_id, raise_on_progress=False)
        if self.source == SOURCE_REAUTH:
            # Another device can have the same local password.
            self._abort_if_unique_id_mismatch(reason="wrong_device")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=self._passwords
            )
        self._abort_if_unique_id_configured()
        if info.profile_id is not None:
            return self._async_create_entry()
        return await self.async_step_meter()

    async def _async_login(
        self, key: str, typed: str
    ) -> tuple[DeviceInfo | None, dict[str, str]]:
        """Open a session with what the user typed; return device-info or form errors.

        Keep it only if the device checked it: with both known, it may have taken the
        other one by now. A setup code is normalized, a local password goes to the
        device as typed.
        """
        if self.source == SOURCE_REAUTH:
            # Discovery can have updated the address while the form was open.
            self._host = self._get_reauth_entry().data[CONF_HOST]
        if key == CONF_LOCAL_PASSWORD:
            password, valid = typed, local_password_valid(typed)
        else:
            password = normalize_setup_code(typed)
            valid = SETUP_CODE_PATTERN.fullmatch(password) is not None
        if not valid:
            # A wrong one would also lock the device for up to 300 s.
            return None, {key: f"invalid_{key}"}
        local = key == CONF_LOCAL_PASSWORD
        known, checked = self._passwords, False
        self._passwords = {**known, key: password}
        try:
            info, took_local = await self._async_read_device()
            checked = took_local == local
        except LocalPasswordRequired, SetupCodeRequired:
            raise
        except InvalidAuth:
            return None, {"base": "invalid_password" if local else "invalid_auth"}
        except (CannotConnect, SessionLost, ApiUnsupported) as err:
            error = next(name for kind, name in LOGIN_ERRORS if isinstance(err, kind))
            return None, {"base": error}
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return None, {"base": "unknown"}
        finally:
            if not checked:
                self._passwords = known
        return info, {}

    async def async_step_meter(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the detection first, the profile list second, a custom one last."""
        return self.async_show_menu(
            step_id="meter",
            menu_options=["detect", "profile", *self._custom_menu()],
        )

    async def _async_step_list(self) -> ConfigFlowResult:
        return await self.async_step_profile()

    def _detect_device(self) -> tuple[str, str]:
        return str(self.unique_id), device_title(str(self.unique_id))

    async def async_step_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the meter profile of a device that has none."""
        errors = self._pop_send_error()
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE]
            if not profile_in_catalog(self._catalog, profile_id):
                errors[CONF_PROFILE] = "invalid_profile"
            else:
                self._profile_id = profile_id
                if profile_encrypted(self._catalog, profile_id):
                    return await self.async_step_meter_key()
                return await self.async_step_send()
        return self.async_show_form(
            step_id="profile",
            data_schema=profile_schema(self._catalog, CONF_PROFILE),
            errors=errors,
        )

    async def async_step_meter_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the key of an encrypted meter."""
        errors = self._pop_send_error()
        if user_input is not None:
            meter_key = normalize_meter_key(user_input[CONF_METER_KEY])
            if not meter_key_valid(meter_key):
                errors[CONF_METER_KEY] = "invalid_meter_key"
            else:
                self._meter_key = meter_key
                return await self.async_step_send()
        return self.async_show_form(
            step_id="meter_key", data_schema=STEP_METER_KEY_DATA_SCHEMA, errors=errors
        )

    async def async_step_send(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Send profile and key; the device restarts, which takes up to a minute."""
        if self._send_task is None:
            # Not eager: the first call always shows the progress, as the flow expects.
            self._send_task = self.hass.async_create_task(
                self._async_send(), eager_start=False
            )
        if not self._send_task.done():
            return self.async_show_progress(
                step_id="send",
                progress_action="send_settings",
                progress_task=self._send_task,
            )
        task, self._send_task = self._send_task, None
        self._send_error = _task_error(task)
        if self._send_error is None:
            return self.async_show_progress_done(next_step_id="finish")
        if self._send_error == "invalid_meter_key":
            return self.async_show_progress_done(next_step_id="meter_key")
        return self.async_show_progress_done(next_step_id="profile")

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the entry after the device took the settings.

        The issue about a meter without power waits for the entry: without one,
        nothing would ever delete it. A profile chosen from the list replaces the
        detected one, so the issue does not apply then.
        """
        status = self._no_power_status
        if status is not None and self._profile_id is None:
            device_id, name = self._detect_device()
            async_create_no_power_issue(
                self.hass, device_id, name, str(status.profile_id)
            )
        return self._async_create_entry()

    def _raise_no_power_issue(self, status: DetectStatus) -> None:
        """Keep the issue until the entry is created in finish."""
        self._no_power_status = status

    def _async_create_entry(self) -> ConfigFlowResult:
        return self.async_create_entry(
            title=device_title(str(self.unique_id)),
            data={CONF_HOST: self._host, **self._passwords},
        )

    def _pop_send_error(self) -> dict[str, str]:
        """Return the error of the last sending as form errors, once."""
        error, self._send_error = self._send_error, None
        return {} if error is None else {"base": error}

    async def _async_read_device(self) -> tuple[DeviceInfo, bool]:
        """Read device-info, and for a new device without profile the catalog.

        Also return if the device took the local password, not the setup code.
        """
        async with self._client() as client:
            info = await client.device_info()
            local = await client.uses_local_password()
            if self.source != SOURCE_REAUTH and info.profile_id is None:
                await self._async_read_catalog(client)
        return info, local

    async def _async_send(self) -> None:
        async with self._client() as client:
            await send_settings(client, self._profile_id, self._meter_key)

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[GridyardClient]:
        """Yield a client on a session that is released afterwards."""
        session = async_create_clientsession(
            self.hass, auto_cleanup=False, cookie_jar=aiohttp.DummyCookieJar()
        )
        try:
            yield GridyardClient(
                session,
                self._host,
                self._passwords.get(CONF_SETUP_CODE),
                local_password=self._passwords.get(CONF_LOCAL_PASSWORD),
            )
        finally:
            session.detach()


class GridyardOptionsFlow(
    SignFlowMixin, ProposeFlowMixin, DetectFlowMixin, OptionsFlowWithReload
):
    """Detect, choose, create or remove the meter, and switch the update check.

    The entry reloads after a change on the device, so device model and sensors
    follow the profile.
    """

    FINISH_STEP = "save"
    LIST_STEP = "settings"

    def __init__(self) -> None:
        """Initialize the flow."""
        self._catalog = Catalog(catalog="", profiles=())
        self._profile_id: str | None = None
        self._meter_key: str | None = None
        self._removed = False
        self._update_check = True
        self._send_task: asyncio.Task[None] | None = None
        self._send_error: str | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer detection, the profile list, a custom profile, and removal."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            # Offline since the start, or waiting for a new login: there is no client.
            return self.async_abort(reason="not_loaded")
        coordinator = self.config_entry.runtime_data
        try:
            state = await coordinator.client.state()
            if state.device_id != self.config_entry.unique_id:
                # It can have the same local password; nothing here is meant for it.
                return self.async_abort(reason="wrong_device")
            await self._async_read_catalog(coordinator.client)
        except GridyardError:
            return self.async_abort(reason="cannot_connect")
        self._catalog = add_active_profile(self._catalog, coordinator.device)
        self._update_check = self.config_entry.options.get(CONF_UPDATE_CHECK, True)
        menu_options = ["detect", "settings", *self._custom_menu()]
        if self._custom is not None:
            if coordinator.data.profile_id == self._custom.id:
                menu_options += ["custom_sign", "custom_propose"]
            menu_options.append("custom_delete")
        if coordinator.data.profile_id is not None:
            menu_options.append("remove")
        return self.async_show_menu(step_id="init", menu_options=menu_options)

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show profile, key and update check."""
        device_profile = self.config_entry.runtime_data.device.profile_id
        current_profile = self._detected_profile or device_profile
        error, self._send_error = self._send_error, None
        errors = {} if error is None else {"base": error}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE]
            meter_key = normalize_meter_key(user_input.get(CONF_METER_KEY, ""))
            if not profile_in_catalog(self._catalog, profile_id):
                errors[CONF_PROFILE] = "invalid_profile"
            elif meter_key and not meter_key_valid(meter_key):
                errors[CONF_METER_KEY] = "invalid_meter_key"
            else:
                self._profile_id = None if profile_id == current_profile else profile_id
                self._meter_key = meter_key or None
                self._update_check = user_input[CONF_UPDATE_CHECK]
                if self._profile_id is None and self._meter_key is None:
                    return self._async_save()
                return await self.async_step_send()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_PROFILE): profile_selector(self._catalog),
                probatio.Optional(CONF_METER_KEY): METER_KEY_SELECTOR,
                probatio.Required(CONF_UPDATE_CHECK): BooleanSelector(),
            }
        )
        suggested = {
            CONF_PROFILE: current_profile,
            CONF_UPDATE_CHECK: self._update_check,
        }
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def _async_step_list(self) -> ConfigFlowResult:
        return await self.async_step_settings()

    def _detect_device(self) -> tuple[str, str]:
        return str(self.config_entry.unique_id), self.config_entry.title

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[GridyardClient]:
        """Yield the client of the entry, which the coordinator uses as well."""
        yield self.config_entry.runtime_data.client

    async def async_step_send(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Send profile and key; the device restarts, which takes up to a minute."""
        if self._send_task is None:
            client = self.config_entry.runtime_data.client
            self._send_task = self.hass.async_create_task(
                send_settings(client, self._profile_id, self._meter_key),
                eager_start=False,
            )
        if not self._send_task.done():
            return self.async_show_progress(
                step_id="send",
                progress_action="send_settings",
                progress_task=self._send_task,
            )
        task, self._send_task = self._send_task, None
        self._send_error = _task_error(task)
        if self._send_error is not None:
            return self.async_show_progress_done(next_step_id="settings")
        return self.async_show_progress_done(next_step_id="save")

    async def async_step_remove(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before removing the meter from the device."""
        error, self._send_error = self._send_error, None
        if user_input is not None:
            return await self.async_step_removing()
        return self.async_show_form(
            step_id="remove", errors={} if error is None else {"base": error}
        )

    async def async_step_removing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove the profile; the device restarts without it."""
        if self._send_task is None:
            client = self.config_entry.runtime_data.client
            self._send_task = self.hass.async_create_task(
                client.remove_profile(), eager_start=False
            )
        if not self._send_task.done():
            return self.async_show_progress(
                step_id="removing",
                progress_action="remove_meter",
                progress_task=self._send_task,
            )
        task, self._send_task = self._send_task, None
        self._send_error = _task_error(task)
        if self._send_error == "firmware_too_old":
            return self.async_show_progress_done(next_step_id="remove_unsupported")
        if self._send_error is not None:
            return self.async_show_progress_done(next_step_id="remove")
        self._removed = True
        return self.async_show_progress_done(next_step_id="save")

    async def async_step_remove_unsupported(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """End the flow: the firmware cannot remove the meter."""
        return self.async_abort(reason="remove_unsupported")

    async def async_step_custom_delete(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before deleting the custom profile from the device."""
        error, self._send_error = self._send_error, None
        if user_input is not None:
            return await self.async_step_custom_deleting()
        return self.async_show_form(
            step_id="custom_delete",
            errors={} if error is None else {"base": error},
            description_placeholders={"model": self._custom.model},
        )

    async def async_step_custom_deleting(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Delete the custom profile; the device restarts if it reads with it."""
        coordinator = self.config_entry.runtime_data
        if self._send_task is None:
            self._send_task = self.hass.async_create_task(
                coordinator.client.delete_custom_profile(self._custom.id),
                eager_start=False,
            )
        if not self._send_task.done():
            return self.async_show_progress(
                step_id="custom_deleting",
                progress_action="delete_custom",
                progress_task=self._send_task,
            )
        task, self._send_task = self._send_task, None
        self._send_error = _task_error(task)
        if self._send_error is not None:
            return self.async_show_progress_done(next_step_id="custom_delete")
        # The sensors follow the device only if it read with this profile.
        self._removed = coordinator.device.profile_id == self._custom.id
        return self.async_show_progress_done(next_step_id="save")

    async def async_step_save(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save the options after the device took the settings."""
        if self._profile_id is not None or self._detected_profile is not None:
            async_remove_value_sensors(self.hass, self.config_entry.entry_id)
        return self._async_save()

    def _async_save(self) -> ConfigFlowResult:
        """Save the options; reload the entry after any change on the device.

        OptionsFlowWithReload reloads only when the options change, and a change on
        the device leaves them as they are.
        """
        options = {CONF_UPDATE_CHECK: self._update_check}
        device_changed = self._removed or any(
            change is not None
            for change in (self._profile_id, self._meter_key, self._detected_profile)
        )
        if device_changed and options == self.config_entry.options:
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return self.async_create_entry(data=options)


def _task_error(task: asyncio.Task[None]) -> str | None:
    """Return the error key of a finished sending task, None after success."""
    try:
        task.result()
    except FirmwareTooOld:
        return "firmware_too_old"
    except GridyardError as err:
        return settings_error(err)
    except Exception:
        _LOGGER.exception("Unexpected exception")
        return "unknown"
    return None
