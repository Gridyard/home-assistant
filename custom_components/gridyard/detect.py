"""Meter detection in the config and options flow: start, progress and result."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from functools import partial
from typing import Any

import probatio
from gridyard import (
    CannotConnect,
    Catalog,
    ConfigConflict,
    ConfigInvalid,
    DetectPhase,
    DetectStatus,
    FirmwareTooOld,
    GridyardClient,
    GridyardError,
    SessionLost,
)
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import CONF_METER_KEY, CONF_PROFILE
from .issues import async_create_no_power_issue
from .settings import METER_KEY_SELECTOR, meter_key_valid, normalize_meter_key

_LOGGER = logging.getLogger(__name__)

# Share of the progress bar per step of the detection on the device.
PHASE_PROGRESS = {
    DetectPhase.SIGNAL: 0.1,
    DetectPhase.LISTEN: 0.3,
    DetectPhase.QUERY: 0.3,
    DetectPhase.MATCH: 0.6,
    DetectPhase.VERIFY: 0.7,
    DetectPhase.DONE: 1.0,
}
# Errors of a detection, as outcomes next to the results of the device.
ERROR_OUTCOMES: tuple[tuple[type[Exception], str], ...] = (
    (ConfigInvalid, "invalid_meter_key"),
    (ConfigConflict, "busy"),
    (FirmwareTooOld, "firmware_too_old"),
    (CannotConnect, "cannot_connect"),
    (SessionLost, "cannot_connect"),
    (GridyardError, "failed"),
)
# Outcomes that lead to the profile list, with the error shown there.
LIST_ERRORS = {
    "no_signal": "no_signal",
    "unknown": "unknown_meter",
    "firmware_too_old": "detect_unsupported",
}
STEP_METER_KEY_DATA_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_METER_KEY): METER_KEY_SELECTOR}
)

type StepResult = Awaitable[ConfigFlowResult]


class DetectFlowMixin:
    """Steps of the meter detection, shared by the config and the options flow.

    The flow sets _catalog, _profile_id and _send_error, and provides the steps
    send (sends _profile_id), FINISH_STEP (ends with the profile on the device) and
    LIST_STEP (the profile list, which shows _send_error), as well as a client
    (_client), ID and name of the device (_detect_device) and _async_step_list,
    which shows LIST_STEP.
    """

    FINISH_STEP: str
    LIST_STEP: str
    hass: HomeAssistant
    _catalog: Catalog
    _profile_id: str | None
    _send_error: str | None
    _detect_task: asyncio.Task[DetectStatus] | None = None
    _detect_meter_key: str | None = None
    _detect_key_sent = False
    # Set when a detection returns a result; read only for found, same, ambiguous.
    _detect_status: DetectStatus
    _detect_outcome = ""
    _detect_error: str | None = None
    # Profile the device took after a detection found it.
    _detected_profile: str | None = None

    # Provided by the flow and by CustomFlowMixin.
    _custom_menu: Callable[[], list[str]]
    _client: Callable[[], AbstractAsyncContextManager[GridyardClient]]
    _detect_device: Callable[[], tuple[str, str]]
    _async_step_list: Callable[[], StepResult]
    async_step_send: Callable[..., StepResult]
    # Provided by FlowHandler.
    async_show_form: Callable[..., ConfigFlowResult]
    async_show_menu: Callable[..., ConfigFlowResult]
    async_show_progress: Callable[..., ConfigFlowResult]
    async_show_progress_done: Callable[..., ConfigFlowResult]
    async_update_progress: Callable[[float], None]

    async def async_step_detect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Run the detection on the device; it takes up to 3 minutes."""
        if self._detect_task is None:
            self._detect_key_sent = self._detect_meter_key is not None
            # Not eager: the first call always shows the progress, as the flow expects.
            self._detect_task = self.hass.async_create_task(
                self._async_detect(), eager_start=False
            )
        if not self._detect_task.done():
            return self.async_show_progress(
                step_id="detect",
                progress_action="detect_meter",
                progress_task=self._detect_task,
            )
        task, self._detect_task = self._detect_task, None
        self._detect_outcome = self._outcome(task)
        return self.async_show_progress_done(next_step_id="detect_result")

    async def _async_detect(self) -> DetectStatus:
        """Send a new meter key if one was typed, start the detection, wait for it."""
        meter_key, self._detect_meter_key = self._detect_meter_key, None
        async with self._client() as client:
            if meter_key is not None:
                await client.set_meter_key(meter_key)
            await client.detect()
            return await client.wait_for_detect(self._on_detect_progress)

    @callback
    def _on_detect_progress(self, status: DetectStatus | None) -> None:
        if status is None or status.phase not in PHASE_PROGRESS:
            return
        self.async_update_progress(PHASE_PROGRESS[status.phase])

    def _outcome(self, task: asyncio.Task[DetectStatus]) -> str:
        """Return the result of the device, or the outcome of an error."""
        try:
            self._detect_status = task.result()
        except Exception as err:  # noqa: BLE001
            return _error_outcome(err)
        return str(self._detect_status.result)

    async def async_step_detect_result(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the step for the result of the detection."""
        if self._custom_menu():
            if self._detect_outcome == "unknown":
                return await self.async_step_detect_unknown()
            if self._detect_outcome == "ambiguous":
                return await self.async_step_detect_ambiguous()
        if self._detect_outcome in LIST_ERRORS:
            self._send_error = LIST_ERRORS[self._detect_outcome]
            return await self._async_step_list()
        handlers: dict[str, Callable[[], StepResult]] = {
            "found": self.async_step_detect_found,
            "same": self.async_step_detect_same,
            "encrypted": partial(self._async_meter_key, "wrong_meter_key"),
            "invalid_meter_key": partial(self._async_meter_key, "invalid_meter_key"),
            "ambiguous": self.async_step_detect_choose,
            "cancelled": self.async_step_detect_cancelled,
            "busy": self.async_step_detect_busy,
            "cannot_connect": self.async_step_detect_offline,
        }
        handler = handlers.get(self._detect_outcome, self.async_step_detect_failed)
        return await handler()

    async def async_step_detect_found(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the detected meter; the device already restarted with its profile."""
        status = self._detect_status
        if status.reduced:
            return await self.async_step_detect_found_reduced()
        self._detected_profile = status.profile_id
        return self._result_menu("detect_found", status)

    async def async_step_detect_found_reduced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the detected meter that sends only meter readings; raise the issue."""
        status = self._detect_status
        self._detected_profile = status.profile_id
        self._raise_no_power_issue(status)
        return self._result_menu("detect_found_reduced", status)

    async def async_step_detect_same(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show that the profile on the device fits; it keeps reading with it."""
        status = self._detect_status
        if status.reduced:
            self._raise_no_power_issue(status)
        return self._result_menu("detect_same", status)

    async def _async_meter_key(self, error_if_key_sent: str) -> ConfigFlowResult:
        """Ask for the key; show error_if_key_sent if this run sent one."""
        if self._detect_key_sent:
            self._detect_error = error_if_key_sent
        return await self.async_step_detect_meter_key()

    async def async_step_detect_meter_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the key of an encrypted meter, then detect again."""
        error, self._detect_error = self._detect_error, None
        errors = {} if error is None else {"base": error}
        if user_input is not None:
            meter_key = normalize_meter_key(user_input[CONF_METER_KEY])
            if meter_key_valid(meter_key):
                self._detect_meter_key = meter_key
                return await self.async_step_detect()
            errors = {CONF_METER_KEY: "invalid_meter_key"}
        return self.async_show_form(
            step_id="detect_meter_key",
            data_schema=STEP_METER_KEY_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_detect_choose(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose between the candidates of the detection."""
        candidates = self._detect_status.candidates
        if user_input is not None:
            self._profile_id = user_input[CONF_PROFILE]
            return await self.async_step_send()
        options = [
            SelectOptionDict(value=profile_id, label=self._model(profile_id))
            for profile_id in candidates
        ]
        selector = SelectSelector(
            SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
        )
        return self.async_show_form(
            step_id="detect_choose",
            data_schema=probatio.Schema({probatio.Required(CONF_PROFILE): selector}),
        )

    async def async_step_detect_unknown(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer a custom profile for a meter that sends, but is not in the list."""
        return self.async_show_menu(
            step_id="detect_unknown",
            menu_options=[*self._custom_menu(), self.LIST_STEP],
        )

    async def async_step_detect_ambiguous(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the candidates of the detection, or a custom profile if none fits."""
        return self.async_show_menu(
            step_id="detect_ambiguous",
            menu_options=["detect_choose", *self._custom_menu(), self.LIST_STEP],
        )

    async def async_step_detect_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to try again after the detection did not finish.

        The device keeps the telegram it heard, which is enough for a custom profile.
        """
        return self.async_show_menu(
            step_id="detect_failed",
            menu_options=["detect", self.LIST_STEP, *self._custom_menu()],
        )

    async def async_step_detect_cancelled(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to try again after a profile change cancelled the detection."""
        return self._retry_menu("detect_cancelled")

    async def async_step_detect_busy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to try again after the device refused while an update runs."""
        return self._retry_menu("detect_busy")

    async def async_step_detect_offline(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to try again after the device could not be reached."""
        return self._retry_menu("detect_offline")

    def _retry_menu(self, step_id: str) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id=step_id, menu_options=["detect", self.LIST_STEP]
        )

    def _result_menu(self, step_id: str, status: DetectStatus) -> ConfigFlowResult:
        model = self._model(str(status.profile_id))
        return self.async_show_menu(
            step_id=step_id,
            menu_options=[self.FINISH_STEP, self.LIST_STEP],
            description_placeholders={"model": model},
        )

    def _raise_no_power_issue(self, status: DetectStatus) -> None:
        device_id, name = self._detect_device()
        async_create_no_power_issue(self.hass, device_id, name, str(status.profile_id))

    def _model(self, profile_id: str) -> str:
        """Return model and profile ID as in the list, or the ID alone."""
        for profile in self._catalog.profiles:
            if profile.id == profile_id:
                return f"{profile.model} ({profile.id})"
        return profile_id


def _error_outcome(err: Exception) -> str:
    """Return the outcome of an error of the detection."""
    for error_type, outcome in ERROR_OUTCOMES:
        if isinstance(err, error_type):
            return outcome
    _LOGGER.error("Unexpected exception", exc_info=err)
    return "failed"
