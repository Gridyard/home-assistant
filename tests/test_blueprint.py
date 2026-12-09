"""Tests for the usage report blueprint."""

import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.typing import (
    RecorderInstanceContextManager,
)

BLUEPRINT = Path(__file__).parents[1] / "blueprints/automation/gridyard"
TIME_ZONE = ZoneInfo("Europe/Berlin")
ENERGY_IMPORT = "sensor.sm_0123456789ab_energy_import"
ENERGY_EXPORT = "sensor.sm_0123456789ab_energy_export"
NOTIFY = "notify.phone"


@pytest.fixture
def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Set up the recorder before Home Assistant."""


@pytest.fixture
async def blueprint_hass(
    recorder_mock: Recorder, hass: HomeAssistant, tmp_path: Path
) -> HomeAssistant:
    """Return Home Assistant in Berlin with the blueprint in its configuration."""
    await hass.config.async_set_time_zone(str(TIME_ZONE))
    hass.config.config_dir = str(tmp_path)
    shutil.copytree(BLUEPRINT, tmp_path / "blueprints/automation/gridyard")
    return hass


def local_midnight(day: date) -> datetime:
    """Return the start of a day in Berlin."""
    return datetime.combine(day, time(), TIME_ZONE)


def import_days(
    hass: HomeAssistant,
    statistic_id: str,
    first: date,
    end: date,
    kwh_per_day: Callable[[date], float],
) -> None:
    """Import hourly statistics from first to end (exclusive), even per day.

    The reading differs from the sum, as after a replaced meter; the report has
    to use the sum.
    """
    rows: list[StatisticData] = []
    total = 0.0
    reading = 12345.0
    day = first
    while day < end:
        start = local_midnight(day).astimezone(UTC)
        hours = int(
            (local_midnight(day + timedelta(days=1)) - local_midnight(day))
            / timedelta(hours=1)
        )
        for hour in range(hours):
            total += kwh_per_day(day) / hours
            reading += kwh_per_day(day) / hours
            rows.append(
                StatisticData(
                    start=start + timedelta(hours=hour), state=reading, sum=total
                )
            )
        day += timedelta(days=1)
    metadata = StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=None,
        source="recorder",
        statistic_id=statistic_id,
        unit_class="energy",
        unit_of_measurement="kWh",
    )
    async_import_statistics(hass, metadata, rows)


async def run_report(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    today: date,
    inputs: dict[str, object],
) -> list[ServiceCall]:
    """Set up the automation and fire it at 08:00 on today."""
    await async_wait_recording_done(hass)
    calls = async_mock_service(hass, "notify", "send_message")
    freezer.move_to(datetime.combine(today, time(7, 59), TIME_ZONE))
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "use_blueprint": {
                    "path": "gridyard/verbrauchsbericht.yaml",
                    "input": {
                        "energy_import": ENERGY_IMPORT,
                        "notify_targets": [NOTIFY],
                        **inputs,
                    },
                }
            }
        },
    )
    report_time = datetime.combine(today, time(8), TIME_ZONE)
    freezer.move_to(report_time)
    async_fire_time_changed(hass, report_time)
    await hass.async_block_till_done()
    # Removes the timer of the time trigger before the test ends.
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "all"}, blocking=True
    )
    return calls


async def test_day_report(
    blueprint_hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Yesterday is compared with the average of the 7 days before."""
    today = date(2026, 12, 9)
    yesterday = date(2026, 12, 8)
    import_days(
        blueprint_hass,
        ENERGY_IMPORT,
        date(2026, 11, 30),
        today,
        lambda day: 8.4 if day == yesterday else 10.0,
    )
    import_days(blueprint_hass, ENERGY_EXPORT, yesterday, today, lambda _: 5.1)

    calls = await run_report(
        blueprint_hass, freezer, today, {"energy_export": ENERGY_EXPORT}
    )

    assert len(calls) == 1
    assert calls[0].data["entity_id"] == [NOTIFY]
    assert calls[0].data["title"] == "Gestern 8,4 kWh"
    assert calls[0].data["message"] == (
        "16 % weniger als im Schnitt der Woche davor. Eingespeist 5,1 kWh."
    )


async def test_week_report_in_english(
    blueprint_hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """On Mondays the week report replaces the day report and names yesterday."""
    today = date(2026, 12, 7)
    import_days(
        blueprint_hass,
        ENERGY_IMPORT,
        date(2026, 11, 23),
        today,
        lambda day: 8.0 if day >= date(2026, 11, 30) else 8.1,
    )

    calls = await run_report(blueprint_hass, freezer, today, {"language": "en"})

    assert len(calls) == 1
    assert calls[0].data["title"] == "Last week 56.0 kWh"
    assert calls[0].data["message"] == (
        "About the same as the week before. Yesterday 8.0 kWh."
    )


async def test_month_report_over_daylight_saving_change(
    blueprint_hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """October ends in winter time; the month counts its 25-hour day once."""
    today = date(2026, 11, 1)
    import_days(
        blueprint_hass,
        ENERGY_IMPORT,
        date(2026, 9, 1),
        today,
        lambda day: 40.0 if day.month == 10 else 30.0,
    )

    calls = await run_report(blueprint_hass, freezer, today, {})

    assert len(calls) == 1
    assert calls[0].data["title"] == "Oktober 1.240 kWh"
    assert calls[0].data["message"] == "38 % mehr als im Vormonat. Gestern 40,0 kWh."


async def test_day_report_without_history(
    blueprint_hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Without days to compare and without export the title is the message."""
    today = date(2026, 12, 9)
    import_days(blueprint_hass, ENERGY_IMPORT, date(2026, 12, 8), today, lambda _: 8.4)

    calls = await run_report(blueprint_hass, freezer, today, {"reports": ["day"]})

    assert len(calls) == 1
    assert calls[0].data == {"entity_id": [NOTIFY], "message": "Gestern 8,4 kWh"}


@pytest.mark.parametrize(
    ("today", "reports"),
    [
        # Yesterday has no statistics.
        (date(2026, 12, 10), ["day", "week", "month"]),
        # A Wednesday with only week and month reports.
        (date(2026, 12, 9), ["week", "month"]),
        # The week report misses the first day of the week.
        (date(2026, 12, 14), ["week"]),
    ],
)
async def test_no_report(
    blueprint_hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    today: date,
    reports: list[str],
) -> None:
    """Nothing is sent without a report due or without complete statistics."""
    import_days(
        blueprint_hass,
        ENERGY_IMPORT,
        date(2026, 12, 8),
        date(2026, 12, 9),
        lambda _: 8.4,
    )

    calls = await run_report(blueprint_hass, freezer, today, {"reports": reports})

    assert calls == []
