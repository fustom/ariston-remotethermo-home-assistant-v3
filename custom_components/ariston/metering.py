"""Sensor values from the metering data of the Ariston NET web app.

The web app only reports a day's energy in full after the day has ended,
so the sensors use yesterday's totals.
"""

from __future__ import annotations

import datetime as dt

from ariston.const import MeteringPeriod, MeteringSeries, MeteringTab
from homeassistant.util import dt as dt_util

# With less electricity used, small errors in Ariston's estimates swing the COP.
_MIN_ELECTRICITY_KWH = 0.5


def produced_yesterday(device, series: MeteringSeries) -> float | None:
    """Return the kWh the heat pump produced yesterday for one use."""
    return device.get_metering_total(
        MeteringTab.PRODUCED_ENERGY, series, MeteringPeriod.PREVIOUS_DAY
    )


def efficiency_yesterday(device, series: MeteringSeries) -> float | None:
    """Return yesterday's kWh produced per kWh of electricity (COP or EER)."""
    produced = produced_yesterday(device, series)
    consumed = device.get_metering_total(
        MeteringTab.CONSUMED_ELECTRICITY, series, MeteringPeriod.PREVIOUS_DAY
    )
    if produced is None or consumed is None or consumed < _MIN_ELECTRICITY_KWH:
        return None
    return round(produced / consumed, 2)


def start_of_yesterday() -> dt.datetime:
    """Return local midnight at the start of yesterday."""
    return dt_util.start_of_local_day(dt_util.now().date() - dt.timedelta(days=1))
