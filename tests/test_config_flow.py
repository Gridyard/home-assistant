"""Test the gridyard config flow."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from gridyard import (
    ApiUnsupported,
    CannotConnect,
    ConfigConflict,
    ConfigInvalid,
    DetectPhase,
    DetectResult,
    DetectStatus,
    FirmwareTooOld,
    GridyardError,
    InvalidAuth,
    LoginPaused,
    ProfileUnknown,
    SessionLost,
)
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import (
    EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
    FlowResultType,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.gridyard.const import (
    CONF_METER_KEY,
    CONF_PROFILE,
    CONF_SETUP_CODE,
    DOMAIN,
)

from .conftest import DEVICE_ID, HOST, SETUP_CODE, detect_result


async def start_flow(hass: HomeAssistant) -> str:
    """Start the user flow, enter the host and return the flow id."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "setup_code"
    assert result["errors"] == {}
    return result["flow_id"]


@pytest.mark.usefixtures("mock_gridyard_client")
@pytest.mark.parametrize(
    ("typed_code", "stored_code"),
    [
        (SETUP_CODE, SETUP_CODE),
        ("aaaa-bbbb cccc", SETUP_CODE),
        ("O1IL-oil0-2345", "011101102345"),
    ],
)
async def test_user_flow(
    hass: HomeAssistant, typed_code: str, stored_code: str
) -> None:
    """Test the flow creates an entry with the normalized setup code."""
    flow_id = await start_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: typed_code}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SM-6789AB"
    assert result["data"] == {CONF_HOST: HOST, CONF_SETUP_CODE: stored_code}
    assert result["result"].unique_id == DEVICE_ID


@pytest.mark.parametrize(
    "typed", ["http://192.0.2.10/", "192.0.2.10:80", "192.0.2.10/", " "]
)
async def test_user_flow_invalid_host(
    hass: HomeAssistant, mock_gridyard_client: AsyncMock, typed: str
) -> None:
    """Test an address copied from the browser is an error of the form."""
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    result = await flow.async_configure(result["flow_id"], {CONF_HOST: typed})
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    mock_gridyard_client.client_class.assert_not_called()

    result = await flow.async_configure(result["flow_id"], {CONF_HOST: f" {HOST} "})
    assert result["step_id"] == "setup_code"
    assert mock_gridyard_client.client_class.call_args.args[1] == HOST


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (CannotConnect("refused"), "cannot_connect"),
        (InvalidAuth("rejected"), "invalid_auth"),
        (LoginPaused("paused"), "login_paused"),
        (SessionLost("device-info: session lost again"), "cannot_connect"),
        (ApiUnsupported("proto-ver: local API None, expected 1"), "api_unsupported"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_gridyard_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    side_effect: Exception,
    error: str,
) -> None:
    """Test errors of the setup code step and recovery from them.

    Only an unexpected one is logged with its traceback.
    """
    flow_id = await start_flow(hass)
    mock_gridyard_client.device_info.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: SETUP_CODE}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert ("Traceback" in caplog.text) == (error == "unknown")

    mock_gridyard_client.device_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: SETUP_CODE}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    "key",
    [
        "config.error.invalid_host",
        "options.abort.wrong_device",
        "options.abort.not_loaded",
    ],
)
async def test_texts(hass: HomeAssistant, language: str, key: str) -> None:
    """Test errors that Home Assistant would otherwise show by their key."""
    section = key.partition(".")[0]
    texts = await async_get_translations(hass, language, section, {DOMAIN})

    assert texts[f"component.{DOMAIN}.{key}"]


async def test_user_flow_invalid_setup_code(
    hass: HomeAssistant, mock_gridyard_client: AsyncMock
) -> None:
    """Test a code with the wrong format is not sent to the device."""
    flow_id = await start_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: "AAAABBBBCCCU"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SETUP_CODE: "invalid_setup_code"}
    mock_gridyard_client.device_info.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: SETUP_CODE}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_gridyard_client")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the flow aborts for a device that is already set up."""
    mock_config_entry.add_to_hass(hass)
    flow_id = await start_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: SETUP_CODE}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def start_meter_step(hass: HomeAssistant) -> str:
    """Start the flow up to the choice between detection and list; return its id."""
    flow_id = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_SETUP_CODE: SETUP_CODE}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "meter"
    assert result["menu_options"] == ["detect", "profile"]
    return flow_id


async def start_profile_step(hass: HomeAssistant) -> str:
    """Start the flow up to the profile step and return the flow id."""
    flow_id = await start_meter_step(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": "profile"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "profile"
    return flow_id


async def finish_progress(hass: HomeAssistant, flow_id: str) -> ConfigFlowResult:
    """Wait for the sending task and return the step after the progress."""
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(flow_id)


async def test_profile_options_sorted_by_model(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test the profile list is sorted by model and searchable."""
    flow_id = await start_meter_step(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": "profile"}
    )

    selector = result["data_schema"].schema[CONF_PROFILE]
    assert selector.config["custom_value"] is True
    assert [option["value"] for option in selector.config["options"]] == [
        "iec-apator-12ec3",
        "sml-ebz-dd3",
        "dlms-iskra-am550",
    ]
    assert selector.config["options"][0]["label"] == "Apator 12EC3 (iec-apator-12ec3)"


async def test_profile_flow(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test a device without profile gets one before the entry is created."""
    flow_id = await start_profile_step(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "send_settings"

    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: HOST, CONF_SETUP_CODE: SETUP_CODE}
    # The mock still reports no profile and no live record; setup copes with that.
    assert result["result"].state is ConfigEntryState.LOADED
    device_without_profile.set_profile.assert_awaited_once_with("sml-ebz-dd3")
    device_without_profile.set_meter_key.assert_not_called()


async def test_profile_flow_with_meter_key(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test an encrypted meter asks for the key and sends it after the profile."""
    flow_id = await start_profile_step(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "dlms-iskra-am550"}
    )
    assert result["step_id"] == "meter_key"

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_METER_KEY: "0011 2233 4455 6677 8899 aabb ccdd eeff"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    device_without_profile.set_profile.assert_awaited_once_with("dlms-iskra-am550")
    device_without_profile.set_meter_key.assert_awaited_once_with(
        "00112233445566778899AABBCCDDEEFF"
    )


@pytest.mark.usefixtures("device_without_profile")
async def test_profile_not_in_catalog(hass: HomeAssistant) -> None:
    """Test a typed value that is not a profile."""
    flow_id = await start_profile_step(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "no-such-profile"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PROFILE: "invalid_profile"}


@pytest.mark.usefixtures("device_without_profile")
async def test_meter_key_format(hass: HomeAssistant) -> None:
    """Test a key with the wrong format is not sent."""
    flow_id = await start_profile_step(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "dlms-iskra-am550"}
    )

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_METER_KEY: "0011"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_METER_KEY: "invalid_meter_key"}


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (ProfileUnknown("profile: PROFILE_UNKNOWN"), "profile_unknown"),
        (GridyardError("device-info: expected state not reached"), "not_applied"),
        (CannotConnect("refused"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_profile_send_errors(
    hass: HomeAssistant,
    device_without_profile: AsyncMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Test a failed profile change returns to the profile step and recovers."""
    flow_id = await start_profile_step(hass)
    device_without_profile.set_profile.side_effect = side_effect
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3"}
    )

    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "profile"
    assert result["errors"] == {"base": error}

    device_without_profile.set_profile.side_effect = None
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3"}
    )
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_meter_key_rejected(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test a key the device rejects returns to the key step."""
    flow_id = await start_profile_step(hass)
    device_without_profile.set_meter_key.side_effect = ConfigInvalid(
        "meter-key: CONFIG_INVALID"
    )
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "dlms-iskra-am550"}
    )
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_METER_KEY: "00112233445566778899AABBCCDDEEFF"}
    )

    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "meter_key"
    assert result["errors"] == {"base": "invalid_meter_key"}


FOUND = detect_result(DetectResult.FOUND, profile_id="sml-ebz-dd3")
NO_POWER_ISSUE = f"no_power_{DEVICE_ID}"


async def detect_in_setup(hass: HomeAssistant, client: AsyncMock) -> tuple[str, dict]:
    """Choose detection in the setup, wait for it and return flow id and next step.

    client.wait_for_detect.side_effect holds the results (or errors) in order.
    """
    flow_id = await start_meter_step(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": "detect"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "detect_meter"
    return flow_id, await finish_progress(hass, flow_id)


async def choose(hass: HomeAssistant, flow_id: str, step: str) -> ConfigFlowResult:
    """Choose a menu entry."""
    return await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": step}
    )


@pytest.mark.parametrize(
    ("status", "step_id"),
    [
        (FOUND, "detect_found"),
        (
            detect_result(DetectResult.SAME, profile_id="sml-ebz-dd3"),
            "detect_same",
        ),
    ],
    ids=["found", "same"],
)
async def test_detect_found(
    hass: HomeAssistant,
    device_without_profile: AsyncMock,
    status: DetectStatus,
    step_id: str,
) -> None:
    """Test a detected meter: the device took it, Done creates the entry."""
    device_without_profile.wait_for_detect.side_effect = [status]

    flow_id, result = await detect_in_setup(hass, device_without_profile)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == step_id
    assert result["menu_options"] == ["finish", "profile"]
    assert result["description_placeholders"] == {"model": "eBZ DD3 (sml-ebz-dd3)"}
    device_without_profile.detect.assert_awaited_once()
    result = await choose(hass, flow_id, "finish")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    device_without_profile.set_profile.assert_not_called()
    assert ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE) is None


@pytest.mark.parametrize(
    ("result_type", "step_id"),
    [(DetectResult.FOUND, "detect_found_reduced"), (DetectResult.SAME, "detect_same")],
    ids=["found", "same"],
)
async def test_detect_reduced(
    hass: HomeAssistant,
    device_without_profile: AsyncMock,
    result_type: DetectResult,
    step_id: str,
) -> None:
    """Test a meter that sends only readings raises the PIN repair issue."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(result_type, profile_id="sml-ebz-dd3", reduced=True)
    ]
    # After the detection the device reads the profile, still without a record.
    state = device_without_profile.state.return_value
    device_without_profile.state.return_value = replace(state, profile_id="sml-ebz-dd3")

    flow_id, result = await detect_in_setup(hass, device_without_profile)
    assert result["step_id"] == step_id
    # Only an entry can delete the issue again, so it waits for the entry.
    assert ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE) is None

    result = await choose(hass, flow_id, "finish")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    issue = ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE)
    assert issue is not None
    assert issue.translation_key == "no_power"
    assert issue.translation_placeholders == {"name": "SM-6789AB"}
    assert issue.data == {"profile": "sml-ebz-dd3"}
    assert issue.learn_more_url == "https://gridyard.de/pages/hilfe"


async def test_detect_reduced_then_list(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test a meter chosen from the list after detection raises no PIN issue."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(DetectResult.FOUND, profile_id="sml-ebz-dd3", reduced=True)
    ]
    flow_id, _ = await detect_in_setup(hass, device_without_profile)
    await choose(hass, flow_id, "profile")
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "iec-apator-12ec3"}
    )

    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE) is None


async def test_detect_reduced_closed_by_user(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test closing the dialog at the result leaves no issue without an entry."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(DetectResult.FOUND, profile_id="sml-ebz-dd3", reduced=True)
    ]
    flow_id, _ = await detect_in_setup(hass, device_without_profile)

    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_entries(DOMAIN) == []
    assert ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE) is None


async def test_detect_found_not_right(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test choosing the meter from the list after a wrong detection."""
    device_without_profile.wait_for_detect.side_effect = [FOUND]
    flow_id, _ = await detect_in_setup(hass, device_without_profile)

    result = await choose(hass, flow_id, "profile")
    assert result["step_id"] == "profile"
    assert result["errors"] == {}
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "iec-apator-12ec3"}
    )
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    device_without_profile.set_profile.assert_awaited_once_with("iec-apator-12ec3")


async def test_detect_encrypted(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test an encrypted meter: key, then the device detects again."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(DetectResult.ENCRYPTED),
        detect_result(DetectResult.FOUND, profile_id="dlms-iskra-am550"),
    ]
    flow_id, result = await detect_in_setup(hass, device_without_profile)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "detect_meter_key"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_METER_KEY: "0011 2233 4455 6677 8899 aabb ccdd eeff"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    result = await finish_progress(hass, flow_id)

    assert result["step_id"] == "detect_found"
    device_without_profile.set_meter_key.assert_awaited_once_with(
        "00112233445566778899AABBCCDDEEFF"
    )
    assert device_without_profile.detect.await_count == 2
    result = await choose(hass, flow_id, "finish")
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("set_key_error", "second_result", "error"),
    [
        (None, detect_result(DetectResult.ENCRYPTED), "wrong_meter_key"),
        (ConfigInvalid("meter-key: CONFIG_INVALID"), None, "invalid_meter_key"),
    ],
    ids=["still-encrypted", "key-rejected"],
)
async def test_detect_encrypted_key_errors(
    hass: HomeAssistant,
    device_without_profile: AsyncMock,
    set_key_error: Exception | None,
    second_result: DetectStatus | None,
    error: str,
) -> None:
    """Test a key that does not open the meter, or that the device rejects."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(DetectResult.ENCRYPTED),
        second_result,
    ]
    device_without_profile.set_meter_key.side_effect = set_key_error
    flow_id, _ = await detect_in_setup(hass, device_without_profile)

    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_METER_KEY: "00112233445566778899AABBCCDDEEFF"}
    )
    result = await finish_progress(hass, flow_id)

    assert result["step_id"] == "detect_meter_key"
    assert result["errors"] == {"base": error}


async def test_detect_encrypted_key_format(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test a key with the wrong format is not sent."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(DetectResult.ENCRYPTED)
    ]
    flow_id, _ = await detect_in_setup(hass, device_without_profile)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_METER_KEY: "0011"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_METER_KEY: "invalid_meter_key"}
    device_without_profile.set_meter_key.assert_not_called()


async def test_detect_ambiguous(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test choosing between the candidates; the choice is sent as profile."""
    device_without_profile.wait_for_detect.side_effect = [
        detect_result(
            DetectResult.AMBIGUOUS,
            candidates=("sml-ebz-dd3", "sml-unknown-to-catalog"),
        )
    ]
    flow_id, result = await detect_in_setup(hass, device_without_profile)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "detect_choose"
    selector = result["data_schema"].schema[CONF_PROFILE]
    assert selector.config["options"] == [
        {"value": "sml-ebz-dd3", "label": "eBZ DD3 (sml-ebz-dd3)"},
        {"value": "sml-unknown-to-catalog", "label": "sml-unknown-to-catalog"},
    ]

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    result = await finish_progress(hass, flow_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    device_without_profile.set_profile.assert_awaited_once_with("sml-ebz-dd3")


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (detect_result(DetectResult.NO_SIGNAL, signal=False), "no_signal"),
        (detect_result(DetectResult.UNKNOWN), "unknown_meter"),
        (FirmwareTooOld("detect: HTTP 404"), "detect_unsupported"),
    ],
    ids=["no-signal", "unknown-meter", "firmware-too-old"],
)
async def test_detect_to_list(
    hass: HomeAssistant,
    device_without_profile: AsyncMock,
    outcome: DetectStatus | Exception,
    error: str,
) -> None:
    """Test results that lead to the profile list, with the reason."""
    device_without_profile.wait_for_detect.side_effect = [outcome]

    flow_id, result = await detect_in_setup(hass, device_without_profile)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "profile"
    assert result["errors"] == {"base": error}
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PROFILE: "sml-ebz-dd3"}
    )
    result = await finish_progress(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("outcome", "step_id"),
    [
        (detect_result(DetectResult.FAILED), "detect_failed"),
        (detect_result(DetectResult.OTHER), "detect_failed"),
        (detect_result(DetectResult.CANCELLED), "detect_cancelled"),
        (ConfigConflict("detect: CONFIG_CONFLICT"), "detect_busy"),
        (CannotConnect("refused"), "detect_offline"),
        (SessionLost("state: session lost"), "detect_offline"),
        (GridyardError("detect: no result within 200.0 s"), "detect_failed"),
        (RuntimeError("boom"), "detect_failed"),
    ],
    ids=[
        "failed",
        "unknown-result",
        "cancelled",
        "update-running",
        "offline",
        "session-lost",
        "timeout",
        "unexpected",
    ],
)
async def test_detect_retry(
    hass: HomeAssistant,
    device_without_profile: AsyncMock,
    outcome: DetectStatus | Exception,
    step_id: str,
) -> None:
    """Test results that offer to try again, and a second run that finds the meter."""
    device_without_profile.wait_for_detect.side_effect = [outcome, FOUND]
    flow_id, result = await detect_in_setup(hass, device_without_profile)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == step_id
    assert result["menu_options"] == ["detect", "profile"]

    result = await choose(hass, flow_id, "detect")
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    result = await finish_progress(hass, flow_id)

    assert result["step_id"] == "detect_found"


async def test_detect_start_refused(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test the device refusing to start: no waiting for a result."""
    device_without_profile.detect.side_effect = ConfigConflict(
        "detect: CONFIG_CONFLICT"
    )

    _, result = await detect_in_setup(hass, device_without_profile)

    assert result["step_id"] == "detect_busy"
    device_without_profile.wait_for_detect.assert_not_called()


async def test_detect_progress(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test the progress bar follows the steps the device reports."""
    events = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE)

    async def wait_for_detect(
        on_progress: Callable[[DetectStatus | None], None],
    ) -> DetectStatus:
        on_progress(None)
        for phase in (DetectPhase.SIGNAL, DetectPhase.VERIFY, DetectPhase.UNKNOWN):
            on_progress(detect_result(None, phase=phase))
        return FOUND

    device_without_profile.wait_for_detect.side_effect = wait_for_detect

    _, result = await detect_in_setup(hass, device_without_profile)

    assert result["step_id"] == "detect_found"
    assert [event.data["progress"] for event in events] == [0.1, 0.7]


async def test_detect_closed_by_user(
    hass: HomeAssistant, device_without_profile: AsyncMock
) -> None:
    """Test closing the dialog during the detection stops waiting for it."""
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def wait_forever(
        on_progress: Callable[[DetectStatus | None], None],
    ) -> DetectStatus:
        waiting.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return FOUND

    device_without_profile.wait_for_detect.side_effect = wait_forever
    flow_id = await start_meter_step(hass)
    result = await choose(hass, flow_id, "detect")
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await waiting.wait()

    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()

    assert cancelled.is_set()
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert ir.async_get(hass).async_get_issue(DOMAIN, NO_POWER_ISSUE) is None
