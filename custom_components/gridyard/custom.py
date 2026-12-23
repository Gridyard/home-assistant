"""Custom meter profile in the config and options flow, for a meter not in the list.

The device reports every code of the latest telegram. The user chooses the values, names
the meter, and the device stores the profile and reads with it.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import timedelta
from typing import Any

import probatio
from gridyard import (
    PROFILE_VALUES_MAX,
    CannotConnect,
    Catalog,
    ConfigConflict,
    ConfigInvalid,
    CustomProfile,
    CustomProfileChanged,
    Direction,
    GridyardClient,
    GridyardError,
    Profile,
    ProfileDefinition,
    ProfileUnknown,
    ProfileValue,
    SessionLost,
    Telegram,
    TelegramCode,
    custom_model_valid,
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

from .const import (
    CONF_MODEL,
    CONF_VALUES,
    CUSTOM_TELEGRAM_FRESH,
    DOMAIN,
    ISSUE_URL,
)
from .entity import value_translation

_LOGGER = logging.getLogger(__name__)

type StepResult = Awaitable[ConfigFlowResult]


class CustomFlowMixin:
    """Steps to create and edit a custom profile, for the config and the options flow.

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
    # The stored profile while the user edits it, None for a new one.
    _custom_base: ProfileDefinition | None = None
    # Direction bit to store with the edit, None to keep that of the profile.
    _custom_direction: Direction | None = None
    _telegram: Telegram | None = None
    _custom_input: dict[str, Any]
    _custom_errors: dict[str, str]
    # The form that asked for name and values; it comes back with an error.
    _custom_form = ""

    # Provided by the flow and by DetectFlowMixin.
    _client: Callable[[], AbstractAsyncContextManager[GridyardClient]]
    async_step_detect_meter_key: Callable[[], StepResult]
    async_step_detect_offline: Callable[[], StepResult]
    # Provided by FlowHandler.
    add_suggested_values_to_schema: Callable[..., probatio.Schema]
    async_abort: Callable[..., ConfigFlowResult]
    async_show_form: Callable[..., ConfigFlowResult]
    async_show_menu: Callable[..., ConfigFlowResult]
    async_show_progress: Callable[..., ConfigFlowResult]
    async_show_progress_done: Callable[..., ConfigFlowResult]

    async def _async_read_catalog(self, client: GridyardClient) -> None:
        """Read the profiles to choose from; the custom one joins those of the list."""
        self._catalog = await client.profiles()
        try:
            supported = await client.supports_custom_profiles()
            self._custom = await client.custom_profile() if supported else None
        except GridyardError as err:
            # Everything else works without it. The text of the error can have the host.
            _LOGGER.warning(
                "Cannot read the custom profile of the device: %s", type(err).__name__
            )
            return
        self._custom_supported = supported
        if self._custom is not None:
            profile_id, model = self._custom.id, self._custom.model
            custom = Profile(profile_id, model, rev=1, encrypted=False)
            profiles = (custom, *self._catalog.profiles)
            self._catalog = replace(self._catalog, profiles=profiles)

    def _custom_menu(self) -> list[str]:
        """Return the menu entries to edit the stored profile and to create one."""
        if not self._custom_supported:
            return []
        return ["custom"] if self._custom is None else ["custom_edit", "custom"]

    async def async_step_custom(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a profile from the codes of the latest telegram."""
        self._custom_base = None
        self._custom_input = {}
        return await self._async_read_telegram()

    async def async_step_custom_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the stored profile.

        It starts from the definition on the device: the telegram lacks what the meter
        does not send right now, and how the device reads it.
        """
        if (failed := await self._async_read_base()) is not None:
            return failed
        self._custom_input = {
            CONF_MODEL: self._custom.model,
            CONF_VALUES: [value_key(value) for value in self._custom_base.values],
        }
        return await self._async_read_telegram()

    async def _async_read_base(self) -> ConfigFlowResult | None:
        """Read the definition of the stored profile; return the step of a failure.

        A direction bit from an earlier check in the same dialog is gone: the user did
        not confirm it, or it is stored already.
        """
        self._custom_direction = None
        try:
            async with self._client() as client:
                self._custom_base = await client.profile_definition(self._custom.id)
        except ProfileUnknown:
            return self.async_abort(reason="custom_changed")
        except GridyardError:
            return await self.async_step_detect_offline()
        return None

    async def _async_read_telegram(self) -> ConfigFlowResult:
        """Read the latest telegram; a new profile needs one with clear values."""
        try:
            async with self._client() as client:
                telegram = await client.telegram()
        except GridyardError:
            return await self.async_step_detect_offline()
        self._telegram = telegram
        self._custom_errors = {}
        if self._custom_base is None:
            if telegram is None:
                return await self.async_step_custom_no_telegram()
            if telegram.locked:
                return await self.async_step_detect_meter_key()
            if not telegram.suggestions:
                return await self.async_step_custom_no_values()
            self._custom_input[CONF_VALUES] = list(self._choices())[:PROFILE_VALUES_MAX]
        elif telegram is not None and telegram.family != self._custom_base.family:
            self._telegram = None  # another meter
        if self._telegram_minutes():
            return self._show_old()
        return await self.async_step_custom_continue()

    def _telegram_minutes(self) -> int:
        """Return the age of the telegram in minutes, 0 for a recent one."""
        if self._telegram is None:
            return 0
        base = self._custom_base
        fresh = CUSTOM_TELEGRAM_FRESH
        if base is not None:
            fresh += timedelta(seconds=base.interval_s)
        age = timedelta(milliseconds=self._telegram.age_ms)
        return age // timedelta(minutes=1) if age >= fresh else 0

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
            description_placeholders={
                "codes": self._other_codes(),
                "issue_url": ISSUE_URL,
            },
        )

    async def async_step_custom_old(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say how old the telegram is and offer a new detection."""
        return self._show_old()

    async def async_step_custom_edit_old(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say so for an edit too, and that a detection can select another profile."""
        return self._show_old()

    def _show_old(self) -> ConfigFlowResult:
        new = self._custom_base is None
        return self.async_show_menu(
            step_id="custom_old" if new else "custom_edit_old",
            menu_options=["detect", "custom_continue"],
            description_placeholders={"minutes": str(self._telegram_minutes())},
        )

    async def async_step_custom_continue(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the form, or first a hint for a new profile without power."""
        if self._custom_base is not None:
            if self._custom_base.reads_direction:
                return await self.async_step_custom_edit_direction()
            return await self.async_step_custom_edit_values()
        if not self._telegram.sends_power:
            return await self.async_step_custom_no_power()
        return await self.async_step_custom_values()

    async def async_step_custom_no_power(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the PIN before the user creates a profile without power.

        It would never read power, and nothing would tell the user: the issue about
        missing power needs a profile that reads it.
        """
        return self.async_show_menu(
            step_id="custom_no_power",
            menu_options=["detect", "custom_values", self.LIST_STEP],
        )

    async def async_step_custom_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the name of the meter and the values of a new profile."""
        return await self._async_values_form("custom_values", user_input)

    async def async_step_custom_edit_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the name of the meter and the values of the stored profile."""
        return await self._async_values_form("custom_edit_values", user_input)

    async def async_step_custom_edit_direction(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the same for a profile that reads the direction of the power as a bit.

        The meter sends its power without a sign then, and the bit goes with the power.
        """
        return await self._async_values_form("custom_edit_direction", user_input)

    async def _async_values_form(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        self._custom_form = step_id
        errors, self._custom_errors = self._custom_errors, {}
        if user_input is not None:
            self._custom_input = user_input
            errors = _input_errors(user_input)
            if not errors:
                return await self.async_step_custom_send()
        language = self.hass.config.language
        names = await async_get_translations(self.hass, language, "entity", {DOMAIN})
        options = [
            SelectOptionDict(value=key, label=self._label(names, value, code))
            for key, (value, code) in self._choices().items()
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
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, self._custom_input),
            errors=errors,
            description_placeholders={"codes": self._other_codes()},
        )

    def _choices(self) -> dict[str, tuple[ProfileValue, TelegramCode | None]]:
        """Return the values to choose from, each with its code in the telegram.

        First those the edited profile reads, also if the meter does not send them right
        now, then what else the telegram has.
        """
        choices: dict[str, tuple[ProfileValue, TelegramCode | None]] = {}
        telegram = self._telegram
        if self._custom_base is not None:
            for value in self._custom_base.values:
                code = None if telegram is None else telegram.find(value)
                choices[value_key(value)] = (value, code)
        if telegram is not None:
            for value, code in telegram.suggestions:
                choices.setdefault(value_key(value), (value, code))
        return choices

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
        except CustomProfileChanged:
            return self.async_show_progress_done(next_step_id="custom_changed")
        except Exception as err:  # noqa: BLE001
            self._custom_errors = _store_errors(err)
            return self.async_show_progress_done(next_step_id=self._custom_form)
        return self.async_show_progress_done(next_step_id=self.FINISH_STEP)

    async def async_step_custom_changed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """End the flow: the edit started from a profile the device no longer has."""
        return self.async_abort(reason="custom_changed")

    async def _async_store(self) -> CustomProfile:
        chosen = set(self._custom_input[CONF_VALUES])
        values = [value for key, (value, _) in self._choices().items() if key in chosen]
        model = self._custom_input[CONF_MODEL].strip()
        if self._custom_base is not None:
            definition = self._custom_base.edit(
                model, values, direction=self._custom_direction
            )
            replaces = self._custom_base.profile_id
        else:
            definition = self._telegram.definition(model, values)
            replaces = None
        async with self._client() as client:
            return await client.set_custom_profile(definition, replaces=replaces)

    def _other_codes(self) -> str:
        """Return a list of the codes that cannot be chosen, as Markdown.

        It ends with … if the meter sends more codes than the device reads.
        """
        if self._telegram is None:
            return "–"  # noqa: RUF001
        used = {code for _, code in self._choices().values()}
        lines = [
            f"- {code.obis or f'#{code.position}'}: {self._reading(code)}"
            for code in self._telegram.codes
            if code not in used
        ]
        if self._telegram.truncated:
            lines.append("- …")
        return "\n".join(lines) or "–"  # noqa: RUF001

    def _label(
        self, names: dict[str, str], value: ProfileValue, code: TelegramCode | None
    ) -> str:
        """Return name, reading and code, such as Power L1: 150 W (1-0:36.7.0).

        The reading is a dash if the telegram lacks the value.
        """
        key, placeholders = value_translation(value.quantity, value.tariff, value.phase)
        name = names.get(f"component.{DOMAIN}.entity.sensor.{key}.name", value.quantity)
        reading = "–" if code is None else self._reading(code)  # noqa: RUF001
        where = value.obis or f"#{value.position}"
        return f"{name.format(**placeholders)}: {reading} ({where})"

    def _reading(self, code: TelegramCode) -> str:
        """Return the value with its unit; energy in kWh, as the meter shows it."""
        value, unit = code.value, code.unit
        if unit == "Wh":
            value, unit = value / 1000, "kWh"
        text = f"{value.normalize():f}"
        if self.hass.config.language.startswith("de"):
            text = text.replace(".", ",")
        return text if unit is None else f"{text} {unit}"


def value_key(value: ProfileValue) -> str:
    """Return the key of a value in the form; a profile has each only once."""
    return f"{value.quantity}-{value.tariff}-{value.phase}"


def _input_errors(user_input: dict[str, Any]) -> dict[str, str]:
    """Return the form errors the device need not check."""
    errors = {}
    if not custom_model_valid(user_input[CONF_MODEL].strip()):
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
