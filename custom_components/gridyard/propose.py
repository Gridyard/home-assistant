"""Suggest the meter of a custom profile for the list of the firmware.

Home Assistant sends nothing: it fills in a public form on GitHub and shows its content,
and the user submits it. The content has no reading, no meter number and nothing about
the device; the library decides what is in there.
"""

import json
from typing import Any
from urllib.parse import quote

import probatio
from gridyard import GridyardError, proposal_name_valid
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.selector import TextSelector

from .const import CONF_MANUFACTURER, CONF_MODEL, PROPOSAL_URL
from .custom import CustomFlowMixin

STEP_PROPOSE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_MANUFACTURER): TextSelector(),
        probatio.Required(CONF_MODEL): TextSelector(),
    }
)
# GitHub answers a longer address with an error; signing in first makes it longer still.
LINK_MAX = 4000


class ProposeFlowMixin(CustomFlowMixin):
    """Steps to suggest the meter, for the custom profile the device reads with."""

    _proposal: dict[str, str]

    async def async_step_custom_propose(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for manufacturer and model; the name of the profile stays private."""
        errors = {}
        if user_input is None:
            if (failed := await self._async_read_proposed()) is not None:
                return failed
        else:
            errors = {
                field: "invalid_plate"
                for field, name in user_input.items()
                if not proposal_name_valid(name.strip())
            }
            if not errors:
                return await self._async_link(**user_input)
        return self.async_show_form(
            step_id="custom_propose",
            data_schema=self.add_suggested_values_to_schema(
                STEP_PROPOSE_DATA_SCHEMA, user_input or {}
            ),
            errors=errors,
        )

    async def _async_read_proposed(self) -> ConfigFlowResult | None:
        """Read the profile and the codes; return the step if they do not suffice."""
        if (failed := await self._async_read_base()) is not None:
            return failed
        try:
            async with self._client() as client:
                telegram = await client.telegram()
        except GridyardError:
            return await self.async_step_detect_offline()
        if telegram is not None and telegram.family != self._custom_base.family:
            telegram = None  # another meter
        self._telegram = telegram
        if missing := self._custom_base.missing(telegram):
            return self.async_abort(
                reason="custom_propose_incomplete",
                description_placeholders={"codes": ", ".join(missing)},
            )
        return None

    async def _async_link(self, manufacturer: str, model: str) -> ConfigFlowResult:
        """Fill in the form; a proposal too long for a link is there to copy."""
        proposal = self._custom_base.proposal(manufacturer, model, self._telegram)
        text = proposal_text(proposal)
        title = f"Meter: {proposal['manufacturer']} {proposal['model']}"
        empty = f"{PROPOSAL_URL}&title={_quote(title)}"
        filled = f"{empty}&proposal={_quote(text)}"
        if len(filled) > LINK_MAX:
            self._proposal = {"proposal": text, "url": empty}
            return await self.async_step_custom_propose_copy()
        self._proposal = {"proposal": text, "url": filled}
        return await self.async_step_custom_propose_link()

    async def async_step_custom_propose_link(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show what the form contains, and the link that opens it filled in."""
        return self._show_proposal("custom_propose_link")

    async def async_step_custom_propose_copy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the proposal to copy, and the link to the form without it."""
        return self._show_proposal("custom_propose_copy")

    def _show_proposal(self, step_id: str) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id=step_id,
            menu_options=["save"],
            description_placeholders=self._proposal,
        )


def proposal_text(proposal: dict[str, Any]) -> str:
    """Return the proposal as JSON with a line per code, to read it before sending."""
    head = _dump({key: part for key, part in proposal.items() if key != "codes"})
    codes = ",\n".join(_dump(code) for code in proposal["codes"])
    return f'{head[:-1]},\n"codes":[\n{codes}\n]}}'


def _dump(part: dict[str, Any]) -> str:
    return json.dumps(part, ensure_ascii=False, separators=(",", ":"))


def _quote(text: str) -> str:
    """Return the text for the link; parentheses would end it in Markdown."""
    return quote(text, safe=":,*-._~")
