"""Constants for the gridyard integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "gridyard"
CONF_SETUP_CODE: Final = "setup_code"
# Fixed polling interval of state; Home Assistant does not allow a configurable one.
UPDATE_INTERVAL: Final = timedelta(seconds=5)
# Waits after the device rejected the stored setup code, one per rejection in a row; the
# next one asks for the code. The code was right before, and another client that logs in
# at the same moment makes a login fail too. Longer than the pause of the device, which
# starts at 1 s and doubles.
REJECTED_RETRY_DELAYS: Final = (
    timedelta(seconds=10),
    timedelta(seconds=30),
    timedelta(minutes=1),
    timedelta(minutes=2),
)
CONF_PROFILE: Final = "profile"
CONF_METER_KEY: Final = "meter_key"
# Name and values of a custom profile.
CONF_MODEL: Final = "model"
CONF_VALUES: Final = "values"
# IDs of custom profiles start with this, those of the catalog never do.
CUSTOM_PROFILE_PREFIX: Final = "custom-"
CONF_UPDATE_CHECK: Final = "update_check"
# Manifest of the device variant in the latest firmware release, read at most every
# 6 h (assumption).
FIRMWARE_CHECK_INTERVAL: Final = timedelta(hours=6)
# Development only: a test instance reads the manifest from this address instead;
# {variant} in it stands for the variant, as in gridyard.MANIFEST_URL.
MANIFEST_URL_ENV: Final = "GRIDYARD_MANIFEST_URL"
# Repair issue about missing power: how long the meter sends valid records without power
# although its profile reads it. A longer gap between two of them starts the time anew;
# one failed poll does not.
NO_POWER_AFTER: Final = timedelta(minutes=5)
NO_POWER_MAX_GAP: Final = timedelta(minutes=1)
# Help page of the gridyard shop, also linked by the app for the PIN of the meter.
HELP_URL: Final = "https://gridyard.de/pages/hilfe"
