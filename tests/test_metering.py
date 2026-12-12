"""Tests for the sensor values computed from the web app's metering data."""

from unittest.mock import Mock

import pytest

from ariston.const import DeviceAttribute, MeteringPeriod, MeteringSeries, MeteringTab
from ariston.galevo_device import AristonGalevoDevice

from custom_components.ariston.metering import efficiency_yesterday, start_of_yesterday

PRODUCED = MeteringTab.PRODUCED_ENERGY
CONSUMED = MeteringTab.CONSUMED_ELECTRICITY
YESTERDAY = MeteringPeriod.PREVIOUS_DAY


def _row(tab, series, period, *values):
    return {
        "tab": tab,
        "series": series,
        "period": period,
        "items": [{"x": str(index), "y": value} for index, value in enumerate(values)],
    }


def _device(*rows):
    device = AristonGalevoDevice(Mock(), {DeviceAttribute.GW: "gw-1"})
    device.metering_data = {"asKwhRaw": {"histogramData": list(rows)}}
    return device


def test_efficiency_divides_yesterdays_totals_of_the_same_use():
    device = _device(
        _row(PRODUCED, MeteringSeries.HEATING, YESTERDAY, 6.0, 4.0),
        _row(CONSUMED, MeteringSeries.HEATING, YESTERDAY, 2.0, 1.0),
        _row(CONSUMED, MeteringSeries.DHW, YESTERDAY, 9.0),
        _row(CONSUMED, MeteringSeries.HEATING, MeteringPeriod.CURRENT_DAY, 7.0),
    )

    assert efficiency_yesterday(device, MeteringSeries.HEATING) == 3.33


@pytest.mark.parametrize(
    "rows",
    [
        [_row(PRODUCED, MeteringSeries.DHW, YESTERDAY, 1.5)],
        [_row(CONSUMED, MeteringSeries.DHW, YESTERDAY, 1.5)],
        [
            _row(PRODUCED, MeteringSeries.DHW, YESTERDAY, 1.5),
            _row(CONSUMED, MeteringSeries.DHW, YESTERDAY, 0.25, 0.2),
        ],
    ],
    ids=["no electricity row", "no energy produced row", "under 0.5 kWh used"],
)
def test_efficiency_is_none_without_enough_data(rows):
    assert efficiency_yesterday(_device(*rows), MeteringSeries.DHW) is None


def test_efficiency_counts_half_a_kwh_of_electricity():
    device = _device(
        _row(PRODUCED, MeteringSeries.DHW, YESTERDAY, 1.2),
        _row(CONSUMED, MeteringSeries.DHW, YESTERDAY, 0.5),
    )

    assert efficiency_yesterday(device, MeteringSeries.DHW) == 2.4


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("2026-12-05T12:30:00+02:00", "2026-12-04T00:00:00+02:00"),
        ("2026-12-05T00:10:00+02:00", "2026-12-04T00:00:00+02:00"),
        # Summer time ended at 04:00 on 25 October.
        ("2026-10-26T12:00:00+02:00", "2026-10-25T00:00:00+03:00"),
    ],
)
async def test_start_of_yesterday_is_local_midnight(hass, freezer, now, expected):
    await hass.config.async_set_time_zone("Europe/Bucharest")
    freezer.move_to(now)

    assert start_of_yesterday().isoformat() == expected
