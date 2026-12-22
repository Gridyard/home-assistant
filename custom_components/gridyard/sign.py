"""Check of the sign of the power for a custom profile, in the options flow.

Some meters send their power without a sign, and the direction only as a bit in a status
word. The user reads the meter once while drawing power and once while feeding in; the
library compares both, and the user says if the readings with the bit are right.
"""

from dataclasses import replace
from typing import Any

from gridyard import Direction, GridyardError, Telegram, compare_power_sign
from homeassistant.config_entries import ConfigFlowResult

from .const import CONF_MODEL, CONF_VALUES
from .custom import CustomFlowMixin, value_key

DRAWING = "drawing"
FEEDING = "feeding"
READ_STEPS = ["custom_sign_drawing", "custom_sign_feeding"]
# Only SML has status words.
SIGN_FAMILY = "sml"


class SignFlowMixin(CustomFlowMixin):
    """Steps to find the direction bit; they start from the stored custom profile.

    Only for the profile the device reads with: the telegram of a detection stays the
    same, so there is nothing to compare before the profile is stored.
    """

    _samples: dict[str, Telegram]

    async def async_step_custom_sign(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the stored profile and ask for the first reading."""
        if (failed := await self._async_read_base()) is not None:
            return failed
        self._samples = {}
        if self._custom_base.total_power is None:
            return self.async_abort(reason="custom_sign_no_power")
        if self._custom_base.family != SIGN_FAMILY:
            return self.async_abort(reason="custom_sign_unsupported")
        return await self.async_step_custom_sign_read()

    async def async_step_custom_sign_read(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the readings that are still missing."""
        return self._show_samples("custom_sign_read", READ_STEPS)

    async def async_step_custom_sign_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say that nothing new came from the meter; the other reading stays."""
        return self._show_samples("custom_sign_failed", READ_STEPS)

    async def async_step_custom_sign_unclear(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say that there is no clear bit, and what that means."""
        return self._show_samples("custom_sign_unclear", [*READ_STEPS, "save"])

    async def async_step_custom_sign_found(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show both readings with the bit and ask if they are right."""
        return self._show_samples(
            "custom_sign_found",
            ["custom_sign_accept", "custom_sign"],
            self._custom_direction,
        )

    async def async_step_custom_sign_drawing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the meter while the household draws power."""
        return await self._async_sample(DRAWING)

    async def async_step_custom_sign_feeding(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the meter while the household feeds in."""
        return await self._async_sample(FEEDING)

    async def _async_read_now(self) -> Telegram | None:
        """Return the latest telegram, None if it does not show what flows right now."""
        try:
            async with self._client() as client:
                self._telegram = await client.telegram()
        except GridyardError:
            return None
        if (
            self._telegram is None
            or self._telegram.from_detection
            or self._telegram.family != self._custom_base.family
            or self._telegram_minutes()
        ):
            return None
        return self._telegram

    async def _async_sample(self, side: str) -> ConfigFlowResult:
        """Read one side; with both, suggest the bit or say why there is none."""
        telegram = await self._async_read_now()
        if telegram is None:
            return await self.async_step_custom_sign_failed()
        if all(code.status is None for code in telegram.codes):
            return self.async_abort(reason="custom_sign_unsupported")
        self._samples[side] = telegram
        drawing, feeding = self._samples.get(DRAWING), self._samples.get(FEEDING)
        # With only one of them it still shows a meter that sends the minus itself.
        sign = compare_power_sign(
            self._custom_base.total_power, drawing or feeding, feeding or drawing
        )
        if sign.signed:
            return self.async_abort(reason="custom_sign_signed")
        if drawing is None or feeding is None:
            return await self.async_step_custom_sign_read()
        self._custom_direction = sign.direction
        if sign.direction is None:
            return await self.async_step_custom_sign_unclear()
        return await self.async_step_custom_sign_found()

    def _show_samples(
        self, step_id: str, menu_options: list[str], direction: Direction | None = None
    ) -> ConfigFlowResult:
        """Show the menu with both readings, as the profile reads them with this bit."""
        return self.async_show_menu(
            step_id=step_id,
            menu_options=menu_options,
            description_placeholders={
                side: self._power(self._samples.get(side), direction)
                for side in (DRAWING, FEEDING)
            },
        )

    def _power(self, telegram: Telegram | None, direction: Direction | None) -> str:
        """Return the total power, a dash without a reading."""
        value = self._custom_base.total_power
        code = None if telegram is None else telegram.find(value)
        if code is None:
            return "–"  # noqa: RUF001
        return self._reading(replace(code, value=telegram.power(value, direction)))

    async def async_step_custom_sign_accept(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Store the profile with the bit; everything else in it stays."""
        self._custom_form = "custom_sign_store"
        self._custom_input = {
            CONF_MODEL: self._custom.model,
            CONF_VALUES: [value_key(value) for value in self._custom_base.values],
        }
        return await self.async_step_custom_send()

    async def async_step_custom_sign_store(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show why the device did not take the bit, and try again."""
        errors, self._custom_errors = self._custom_errors, {}
        if user_input is not None:
            return await self.async_step_custom_send()
        if errors.get("base") == "custom_rejected":
            errors = {"base": "sign_rejected"}
        return self.async_show_form(step_id="custom_sign_store", errors=errors)
