"""Common fixtures for the gridyard tests."""

from collections.abc import Generator
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from gridyard import (
    Catalog,
    CustomProfile,
    DetectPhase,
    DetectResult,
    DetectStatus,
    DeviceInfo,
    FirmwareRelease,
    Profile,
    ProfileValue,
    ProfileValues,
    State,
)
from homeassistant.const import CONF_HOST
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    load_json_object_fixture,
)
from pytest_homeassistant_custom_component.syrupy import HomeAssistantSnapshotExtension
from syrupy.assertion import SnapshotAssertion

from custom_components.gridyard.const import CONF_SETUP_CODE, DOMAIN

DEVICE_ID = "sm-0123456789ab"
HOST = "192.0.2.10"
SETUP_CODE = "AAAABBBBCCCC"
# Case, space and hyphen would not survive the normalization of a setup code.
PHRASE = "Ein-langes Wort 1"
IMAGE = b"synthetic firmware image"
# Synthetic release; the address never leaves the test.
RELEASE = FirmwareRelease(
    version="v0.6.0",
    variant="smartmeter-8mb",
    url="https://example.invalid/image.bin",
    sha256="0" * 64,
    size=len(IMAGE),
    min_api=1,
    notes="Synthetic release notes",
)
# Synthetic catalog with the profile of the state example.
CATALOG = Catalog(
    catalog="caf9acc67c01abf6",
    profiles=(
        Profile(id="iec-apator-12ec3", model="Apator 12EC3", rev=1, encrypted=False),
        Profile(id="dlms-iskra-am550", model="Iskra AM550", rev=1, encrypted=True),
        Profile(id="sml-ebz-dd3", model="eBZ DD3", rev=1, encrypted=False),
    ),
)

# Custom profile of a device; the user chose the name.
CUSTOM = CustomProfile("custom-7f4a2e00af0915a5", "Keller")


def detect_result(result: DetectResult | None, **changes: Any) -> DetectStatus:
    """Return a detection with result, None while it runs; changes set the rest."""
    fields: dict[str, Any] = {
        "phase": DetectPhase.DONE,
        "signal": True,
        "result": result,
        "profile_id": None,
        "reduced": False,
        "candidates": (),
    }
    return DetectStatus(**{**fields, **changes})


def profile_values(state: State) -> ProfileValues:
    """Return a profile that reads exactly the values the meter sends in state."""
    values = () if state.record is None else state.record.values
    return ProfileValues(
        profile_id=state.profile_id,
        values=tuple(
            ProfileValue(value.quantity, value.tariff, value.phase, required=False)
            for value in values
        ),
    )


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load integrations from custom_components in every test."""


@pytest.fixture
def snapshot(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    """Use the Home Assistant snapshot extension.

    pytest-homeassistant-custom-component sets it in a plugin fixture, which the
    syrupy plugin overrides when pytest loads syrupy later.
    """
    return snapshot.use_extension(HomeAssistantSnapshotExtension)


def make_config_entry(options: dict[str, Any] | None = None) -> MockConfigEntry:
    """Return a gridyard config entry with options."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="SM-6789AB",
        unique_id=DEVICE_ID,
        data={CONF_HOST: HOST, CONF_SETUP_CODE: SETUP_CODE},
        options=options or {},
    )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a gridyard config entry."""
    return make_config_entry()


@pytest.fixture
def mock_gridyard_client() -> Generator[AsyncMock]:
    """Replace the gridyard client where the integration uses it."""
    with (
        patch(
            "custom_components.gridyard.config_flow.GridyardClient", autospec=True
        ) as client_class,
        patch("custom_components.gridyard.GridyardClient", new=client_class),
    ):
        client = client_class.return_value
        client.client_class = client_class
        client.device_info.return_value = DeviceInfo.from_json(
            load_json_object_fixture("device-info.json")
        )
        client.state.return_value = State.from_json(
            load_json_object_fixture("state.json")
        )
        client.profiles.return_value = CATALOG
        client.uses_local_password.return_value = False
        # Firmware without custom profiles, unless a test sets it.
        client.supports_custom_profiles.return_value = False
        client.profile_values.side_effect = lambda: profile_values(
            client.state.return_value
        )
        yield client


@pytest.fixture
def device_without_profile(mock_gridyard_client: AsyncMock) -> AsyncMock:
    """Return the mock client for a device without profile and without live record."""
    info = mock_gridyard_client.device_info.return_value
    mock_gridyard_client.device_info.return_value = replace(
        info, profile_id=None, model=None
    )
    state = State.from_json(load_json_object_fixture("state-without-record.json"))
    mock_gridyard_client.state.return_value = replace(state, profile_id=None)
    return mock_gridyard_client


@pytest.fixture
def device_with_custom_profile(mock_gridyard_client: AsyncMock) -> AsyncMock:
    """Return the mock client for a device that reads with its custom profile."""
    for read in (mock_gridyard_client.device_info, mock_gridyard_client.state):
        read.return_value = replace(read.return_value, profile_id=CUSTOM.id)
    mock_gridyard_client.supports_custom_profiles.return_value = True
    mock_gridyard_client.custom_profile.return_value = CUSTOM
    return mock_gridyard_client


@pytest.fixture(autouse=True)
def mock_fetch_release() -> Generator[AsyncMock]:
    """Replace reading the manifest of a variant; no test talks to GitHub."""
    with patch(
        "custom_components.gridyard.coordinator.fetch_release", return_value=RELEASE
    ) as fetch_release:
        yield fetch_release


@pytest.fixture
def mock_fetch_image() -> Generator[AsyncMock]:
    """Replace downloading the image of a release."""
    with patch(
        "custom_components.gridyard.update.fetch_image", return_value=IMAGE
    ) as fetch_image:
        yield fetch_image


@pytest.fixture
def entity_registry_enabled_by_default() -> Generator[None]:
    """Enable entities that are disabled by default, as Home Assistant Core tests do."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        return_value=True,
        new_callable=PropertyMock,
    ):
        yield
