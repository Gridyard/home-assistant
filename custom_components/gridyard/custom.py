"""Custom meter profile in the config and options flow, for a meter not in the list.

The device reports every code of the latest telegram. The user chooses the values, names
the meter, and the device stores the profile and reads with it.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from typing import Any

import probatio
from gridyard import (
    PROFILE_VALUES_MAX,
    CannotConnect,
    Catalog,
    ConfigConflict,
    ConfigInvalid,
    CustomProfile,
    GridyardClient,
    GridyardError,
    Profile,
    ProfileValue,
    ProfileValues,
    SessionLost,
    Telegram,
    TelegramCode,
)
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.helpers.translation import async_get_translations

from .const import CONF_MODEL, CONF_VALUES, DOMAIN
from .entity import value_translation

_LOGGER = logging.getLogger(__name__)

type StepResult = Awaitable[ConfigFlowResult]


class CustomFlowMixin:
    """Steps of the custom profile, shared by the config and the options flow.

    Works next to DetectFlowMixin, which offers the detection when the device heard no
    telegram yet, and asks for the key of an encrypted one. Ends in FINISH_STEP like a
    detection that found a meter.
    """

    FINISH_STEP: str
    LIST_STEP: str
    hass: HomeAssistant
    _catalog: Catalog
    _detected_profile: str | None
    _custom_supported = False
    _custom: CustomProfile | None = None
    _custom_task: asyncio.Task[CustomProfile] | None = None
    # Set by the step custom, before the form that uses them.
    _telegram: Telegram
    _custom_input: dict[str, Any]
    _custom_errors: dict[str, str]

    # Provided by the flow and by DetectFlowMixin.
    _client: Callable[[], AbstractAsyncContextManager[GridyardClient]]
    async_step_detect_meter_key: Callable[[], StepResult]
    async_step_detect_offline: Callable[[], StepResult]
    # Provided by FlowHandler.
    add_suggested_values_to_schema: Callable[..., probatio.Schema]
    async_show_form: Callable[..., ConfigFlowResult]
    async_show_menu: Callable[..., ConfigFlowResult]
    async_show_progress: Callable[..., ConfigFlowResult]
    async_show_progress_done: Callable[..., ConfigFlowResult]

    def _active_values(self) -> ProfileValues | None:
        """Return what the active profile reads, None if the flow does not know."""
        return None

    async def _async_read_catalog(self, client: GridyardClient) -> None:
        """Read the profiles to choose from; the custom one joins those of the list."""
        self._catalog = await client.profiles()
        self._custom_supported = await client.supports_custom_profiles()
        if not self._custom_supported:
            return
        self._custom = await client.custom_profile()
        if self._custom is not None:
            profile_id, model = self._custom.id, self._custom.model
            custom = Profile(profile_id, model, rev=1, encrypted=False)
            profiles = (custom, *self._catalog.profiles)
            self._catalog = replace(self._catalog, profiles=profiles)

    async def async_step_custom(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the codes of the latest telegram, and preset the stored profile."""
        try:
            async with self._client() as client:
                telegram = await client.telegram()
        except GridyardError:
            return await self.async_step_detect_offline()
        if telegram is None:
            return await self.async_step_custom_no_telegram()
        if telegram.locked:
            return await self.async_step_detect_meter_key()
        self._telegram = telegram
        if not telegram.suggestions:
            return await self.async_step_custom_no_values()
        self._custom_errors = {}
        self._custom_input = {CONF_VALUES: self._preset_values(telegram)}
        if self._custom is not None:
            self._custom_input[CONF_MODEL] = self._custom.model
        return await self.async_step_custom_values()

    def _preset_values(self, telegram: Telegram) -> list[str]:
        """Return the codes the active custom profile reads, else the first ones."""
        codes = [str(value.obis) for value, _ in telegram.suggestions]
        active = self._active_values()
        if (
            active is not None
            and self._custom is not None
            and active.profile_id == self._custom.id
        ):
            read = {value.obis for value in active.values}
            return [code for code in codes if code in read]
        return codes[:PROFILE_VALUES_MAX]

    async def async_step_custom_no_telegram(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the detection: it makes the device listen to the meter."""
        return self.async_show_menu(
            step_id="custom_no_telegram", menu_options=["detect", self.LIST_STEP]
        )

    async def async_step_custom_no_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the codes of a telegram that has none with a clear meaning."""
        return self.async_show_menu(
            step_id="custom_no_values",
            menu_options=["detect", self.LIST_STEP],
            description_placeholders={"codes": self._other_codes()},
        )

    async def async_step_custom_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the name of the meter and the values to read."""
        errors, self._custom_errors = self._custom_errors, {}
        if user_input is not None:
            self._custom_input = user_input
            errors = _input_errors(user_input)
            if not errors:
                return await self.async_step_custom_send()
        names = await async_get_translations(
            self.hass, self.hass.config.language, "entity", {DOMAIN}
        )
        options = [
            SelectOptionDict(value=str(value.obis), label=_label(names, value, code))
            for value, code in self._telegram.suggestions
        ]
        selector = SelectSelector(
            SelectSelectorConfig(
                options=options, multiple=True, mode=SelectSelectorMode.LIST
            )
        )
        schema = probatio.Schema(
            {
                probatio.Required(CONF_MODEL): TextSelector(),
                probatio.Required(CONF_VALUES): selector,
            }
        )
        return self.async_show_form(
            step_id="custom_values",
            data_schema=self.add_suggested_values_to_schema(schema, self._custom_input),
            errors=errors,
            description_placeholders={"codes": self._other_codes()},
        )

    async def async_step_custom_send(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Store the profile; the device restarts, which takes up to a minute."""
        if self._custom_task is None:
            # Not eager: the first call always shows the progress, as the flow expects.
            self._custom_task = self.hass.async_create_task(
                self._async_store(), eager_start=False
            )
        if not self._custom_task.done():
            return self.async_show_progress(
                step_id="custom_send",
                progress_action="send_settings",
                progress_task=self._custom_task,
            )
        task, self._custom_task = self._custom_task, None
        try:
            self._detected_profile = task.result().id
        except Exception as err:  # noqa: BLE001
            self._custom_errors = _store_errors(err)
            return self.async_show_progress_done(next_step_id="custom_values")
        return self.async_show_progress_done(next_step_id=self.FINISH_STEP)

    async def _async_store(self) -> CustomProfile:
        chosen = set(self._custom_input[CONF_VALUES])
        values = [
            value for value, _ in self._telegram.suggestions if value.obis in chosen
        ]
        model = self._custom_input[CONF_MODEL].strip()
        async with self._client() as client:
            return await client.set_custom_profile(
                self._telegram.definition(model, values)
            )

    def _other_codes(self) -> str:
        """Return a list of the codes that cannot be chosen, as Markdown."""
        chosen = {code for _, code in self._telegram.suggestions}
        lines = [
            f"- {code.obis or f'#{code.position}'}: {_reading(code)}"
            for code in self._telegram.codes
            if code not in chosen
        ]
        return "\n".join(lines) or "–"  # noqa: RUF001


def _input_errors(user_input: dict[str, Any]) -> dict[str, str]:
    """Return the form errors the device need not check."""
    errors = {}
    if not user_input[CONF_MODEL].strip():
        errors[CONF_MODEL] = "invalid_model"
    if not user_input[CONF_VALUES]:
        errors[CONF_VALUES] = "no_values"
    elif len(user_input[CONF_VALUES]) > PROFILE_VALUES_MAX:
        errors[CONF_VALUES] = "too_many_values"
    return errors


def _store_errors(err: Exception) -> dict[str, str]:
    """Return the form errors for a profile the device did not take."""
    if isinstance(err, ConfigInvalid):
        if err.field == "model":
            return {CONF_MODEL: "invalid_model"}
        # The message names the field of the definition, no reading and no key.
        _LOGGER.warning("The device rejected the custom profile: %s", err)
        return {"base": "custom_rejected"}
    if isinstance(err, ConfigConflict):
        return {"base": "busy"}
    if isinstance(err, CannotConnect | SessionLost):
        return {"base": "cannot_connect"}
    if isinstance(err, GridyardError):
        return {"base": "not_applied"}
    _LOGGER.error("Unexpected exception", exc_info=err)
    return {"base": "unknown"}


def _label(names: dict[str, str], value: ProfileValue, code: TelegramCode) -> str:
    """Return name, reading and code, such as Power L1: 150 W (1-0:36.7.0)."""
    key, placeholders = value_translation(value.quantity, value.tariff, value.phase)
    name = names.get(f"component.{DOMAIN}.entity.sensor.{key}.name", value.quantity)
    return f"{name.format(**placeholders)}: {_reading(code)} ({code.obis})"


def _reading(code: TelegramCode) -> str:
    """Return the value with its unit; energy in kWh, as the meter shows it."""
    value, unit = code.value, code.unit
    if unit == "Wh":
        value, unit = value / 1000, "kWh"
    text = f"{value.normalize():f}"
    return text if unit is None else f"{text} {unit}"
