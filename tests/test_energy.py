"""Tests for the energy/consumption helpers (issue #439).

"Today" is the calendar day in Home Assistant's time zone. These tests run
with Europe/Rome (UTC+1 in winter, UTC+2 in summer) so that local and UTC
days differ.
"""

import datetime as dt
import json
import zoneinfo
from types import SimpleNamespace

import pytest
from ariston.const import (
    ConsumptionTimeInterval,
    ConsumptionType,
    SystemType,
    WheType,
)
from homeassistant.util import dt as dt_util

from custom_components.ariston.energy import (
    _date_from_snapshot,
    export_bucket_snapshot,
    export_history,
    period_last_reset,
    period_total,
    previous_day_total,
    restore_history,
)

ROME = zoneinfo.ZoneInfo("Europe/Rome")
UTC = dt.timezone.utc
DAY = ConsumptionTimeInterval.LAST_DAY
DHW = ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY

# Nimbus FLEX M capture on PR #587 (Europe/Warsaw), fetched at 11:13 UTC on
# 5 December. The lists already end with the 09:00-11:00 UTC bucket.
FLEX_M_HEATING = [
    1.719, 1.955, 1.044, 1.883, 1.213, 1.211, 1.552, 0.347, 1.3, 1.394, 1.333, 1.405,
    1.777, 2.4, 1.161, 1.511, 2.005, 1.597, 0.805, 1.355, 0.0, 0.872, 1.383, 0.844,
]
FLEX_M_DHW = [
    0.197, 0.511, 1.563, 0.783, 0.797, 2.336, 0.0, 0.0, 0.608, 1.05, 0.013, 0.0,
    0.244, 0.455, 1.452, 0.738, 0.977, 0.28, 0.0, 0.0, 0.0, 1.575, 0.766, 1.541,
]


@pytest.fixture(autouse=True)
def rome_time_zone():
    """Run every test in Europe/Rome and restore the previous zone."""
    previous = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(ROME)
    yield
    dt_util.set_default_time_zone(previous)


def _device(sequences):
    return SimpleNamespace(consumptions_sequences=sequences)


def _day_sequence(values):
    return [{"k": DHW.value, "p": DAY.value, "v": values}]


def _total(values, now):
    return period_total(_device(_day_sequence(values)), DHW, DAY, now=now)


def test_velis_evo2_sample_across_dublin_midnight():
    """Issue #552 comment 7186292744: the 23:00–01:00 UTC bucket is today's."""
    dt_util.set_default_time_zone(zoneinfo.ZoneInfo("Europe/Dublin"))
    # The 23:55, 00:05 and 00:55 samples contained the same 24 values.
    before_shift = [
        0.0, 0.0, 1.175, 0.0, 0.225, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 1.275, 0.0, 0.175, 0.0, 0.0, 0.0, 1.1, 0.075, 0.0, 0.0,
    ]
    device = _device(_day_sequence(before_shift.copy()))
    device.system_type = SystemType.VELIS
    device.whe_type = WheType.Evo2
    device.whe_model_type = 4

    before_midnight = dt.datetime(2026, 11, 25, 23, 55, 3, tzinfo=UTC)
    assert period_total(device, DHW, DAY, now=before_midnight) == pytest.approx(2.625)
    after_midnight = dt.datetime(2026, 11, 26, 0, 5, 6, tzinfo=UTC)
    device.consumptions_sequences = _day_sequence(before_shift.copy())
    assert period_total(device, DHW, DAY, now=after_midnight) == 0.0
    assert previous_day_total(device, DHW, now=after_midnight) == pytest.approx(2.625)

    # The reporter's app assigned the new 01:05 sample to November 26.
    after_shift = [
        0.0, 1.175, 0.0, 0.225, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 1.275, 0.0, 0.175, 0.0, 0.0, 0.0, 1.1, 0.075, 0.0, 0.0, 1.425,
    ]
    device.consumptions_sequences = _day_sequence(after_shift.copy())
    after_boundary = dt.datetime(2026, 11, 26, 1, 5, 3, tzinfo=UTC)
    assert period_total(device, DHW, DAY, now=after_boundary) == pytest.approx(1.425)
    assert previous_day_total(device, DHW, now=after_boundary) == pytest.approx(2.625)

    # The 02:05 sample was also unchanged. A new poll must not retimestamp it.
    device.consumptions_sequences = _day_sequence(after_shift.copy())
    after_unchanged = dt.datetime(2026, 11, 26, 2, 5, 3, tzinfo=UTC)
    assert period_total(device, DHW, DAY, now=after_unchanged) == pytest.approx(1.425)
    assert previous_day_total(device, DHW, now=after_unchanged) == pytest.approx(2.625)


def test_velis_lydos_sample_across_madrid_midnight():
    """Issue #552 comment 7185186905: the bucket ending at midnight is yesterday's."""
    madrid = zoneinfo.ZoneInfo("Europe/Madrid")
    dt_util.set_default_time_zone(madrid)
    before_shift = [
        0.0, 0.0, 0.375, 0.0, 0.0, 0.45, 0.0, 1.45, 0.375, 0.425, 0.0, 0.0,
        0.0, 0.4, 0.0, 0.0, 0.475, 1.025, 0.575, 0.0, 0.0, 0.425, 0.0, 0.0,
    ]
    device = _device(_day_sequence(before_shift.copy()))
    device.system_type = SystemType.VELIS
    device.whe_type = WheType.Lydos
    device.whe_model_type = 21

    midnight = dt.datetime(2026, 11, 26, 0, 5, 38, tzinfo=madrid)
    assert period_total(device, DHW, DAY, now=midnight) == 0.0
    assert previous_day_total(device, DHW, now=midnight) == pytest.approx(2.9)
    device.consumptions_sequences = _day_sequence(before_shift.copy())
    one_am = dt.datetime(2026, 11, 26, 1, 5, 47, tzinfo=madrid)
    assert period_total(device, DHW, DAY, now=one_am) == 0.0
    assert previous_day_total(device, DHW, now=one_am) == pytest.approx(2.9)

    after_shift = [
        0.0, 0.375, 0.0, 0.0, 0.45, 0.0, 1.45, 0.375, 0.425, 0.0, 0.0, 0.0,
        0.4, 0.0, 0.0, 0.475, 1.025, 0.575, 0.0, 0.0, 0.425, 0.0, 0.0, 0.425,
    ]
    device.consumptions_sequences = _day_sequence(after_shift)
    two_am = dt.datetime(2026, 11, 26, 2, 5, 55, tzinfo=madrid)
    assert period_total(device, DHW, DAY, now=two_am) == pytest.approx(0.425)
    assert previous_day_total(device, DHW, now=two_am) == pytest.approx(2.9)


def test_velis_andris2_model_25_sample_across_brussels_midnight():
    """Issue #565 comment 7286529315: the midnight bucket closes yesterday."""
    brussels = zoneinfo.ZoneInfo("Europe/Brussels")
    dt_util.set_default_time_zone(brussels)
    midnight_buckets = [
        0.0, 0.058, 0.0, 0.08, 0.0, 0.061, 0.358, 0.0, 0.08, 0.08, 0.0, 0.058,
        0.0, 0.08, 0.0, 0.061, 0.0, 0.238, 0.119, 0.0, 0.4, 0.222, 0.0, 0.077,
    ]
    device = _device(_day_sequence(midnight_buckets))
    device.system_type = SystemType.VELIS
    device.whe_type = WheType.Andris2
    device.whe_model_type = 25

    midnight = dt.datetime(2026, 11, 30, 0, 18, 1, tzinfo=brussels)
    assert period_total(device, DHW, DAY, now=midnight) == 0.0
    assert previous_day_total(device, DHW, now=midnight) == pytest.approx(1.197)

    evening_buckets = [
        0.08, 0.0, 0.058, 0.0, 0.08, 0.0, 0.061, 0.0, 0.238, 0.119, 0.0, 0.4,
        0.222, 0.0, 0.077, 0.0, 0.061, 0.0, 0.08, 0.0, 0.058, 0.0, 0.061, 0.0,
    ]
    device.consumptions_sequences = _day_sequence(evening_buckets)
    evening = dt.datetime(2026, 11, 30, 18, 20, 55, tzinfo=brussels)
    assert period_total(device, DHW, DAY, now=evening) == pytest.approx(0.26)


def test_nuos_heat_pump_sample_across_amsterdam_midnight():
    """Issue #563: completed two-hour buckets roll at midnight and 02:00."""
    amsterdam = zoneinfo.ZoneInfo("Europe/Amsterdam")
    dt_util.set_default_time_zone(amsterdam)
    pump = ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY
    before_shift = [
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.288, 0.6, 0.597, 0.6, 0.6, 0.452,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.291, 0.6, 0.594, 0.6, 0.105, 0.0,
    ]
    sequence = {"k": pump.value, "p": DAY.value, "v": before_shift}
    device = _device([sequence])
    device.system_type = SystemType.VELIS
    device.whe_type = WheType.NuosSplit
    device.whe_model_type = 7

    before_midnight = dt.datetime(2026, 11, 27, 23, 55, tzinfo=amsterdam)
    assert period_total(device, pump, DAY, now=before_midnight) == pytest.approx(2.190)

    after_shift = [*before_shift[1:], 0.0]
    for hour in (0, 1, 2, 3):
        sequence["v"] = after_shift.copy() if hour < 2 else [*after_shift[1:], 0.0]
        now = dt.datetime(2026, 11, 28, hour, 56, tzinfo=amsterdam)
        assert period_total(device, pump, DAY, now=now) == 0.0
        assert previous_day_total(device, pump, now=now) == pytest.approx(2.190)


def test_nuos_model_6_pump_keeps_two_hour_velis_buckets():
    """Model 6 snapshots stay stable between rotations and use the VELIS grid."""
    brussels = zoneinfo.ZoneInfo("Europe/Brussels")
    dt_util.set_default_time_zone(brussels)
    pump = ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY
    buckets = [0.1] * 24
    device = _device([{"k": pump.value, "p": DAY.value, "v": buckets}])
    device.system_type = SystemType.VELIS
    device.whe_type = WheType.NuosSplit
    device.whe_model_type = 6

    for hour in (14, 15):
        device.consumptions_sequences = [
            {"k": pump.value, "p": DAY.value, "v": buckets.copy()}
        ]
        now = dt.datetime(2026, 11, 28, hour, 5, tzinfo=brussels)
        assert period_total(device, pump, DAY, now=now) == pytest.approx(0.7)

    # The cloud rotates one slot after 15:00 UTC; the newest value is 0.2.
    device.consumptions_sequences = [
        {"k": pump.value, "p": DAY.value, "v": [*buckets[1:], 0.2]}
    ]
    rotated = dt.datetime(2026, 11, 28, 17, 5, tzinfo=brussels)
    assert period_total(device, pump, DAY, now=rotated) == pytest.approx(0.9)


@pytest.mark.parametrize(
    ("consumption_type", "buckets", "oldest", "before_shift", "after_shift", "yesterday"),
    [
        (
            ConsumptionType.CENTRAL_HEATING_GAS,
            [
                6.502, 6.036, 5.955, 6.397, 7.047, 5.372, 7.316, 7.602,
                7.713, 7.741, 6.719, 7.558, 6.602, 6.138, 6.03, 6.58,
                7.061, 3.386, 8.236, 8.011, 8.125, 8.208, 6.858, 7.988,
            ],
            7.038, 31.202, 39.190, 81.366,
        ),
        (
            ConsumptionType.CENTRAL_HEATING_ELECTRICITY,
            [
                0.058, 0.058, 0.055, 0.052, 0.058, 0.038, 0.052, 0.058,
                0.055, 0.058, 0.047, 0.058, 0.055, 0.058, 0.058, 0.055,
                0.055, 0.025, 0.058, 0.058, 0.058, 0.055, 0.050, 0.055,
            ],
            0.058, 0.221, 0.276, 0.640,
        ),
        (
            ConsumptionType.DOMESTIC_HOT_WATER_GAS,
            [
                0.0, 0.0, 0.0, 0.155, 0.0, 1.952, 0.694, 0.0,
                0.0, 0.0, 0.872, 0.0, 0.0, 0.0, 0.0, 0.0,
                0.016, 3.736, 0.0, 0.0, 0.0, 0.0, 0.6, 0.047,
            ],
            None, None, 0.647, 4.624,
        ),
        (
            ConsumptionType.DOMESTIC_HOT_WATER_ELECTRICITY,
            [
                0.0, 0.0, 0.0, 0.0, 0.0, 0.011, 0.005, 0.0,
                0.0, 0.0, 0.005, 0.0, 0.0, 0.0, 0.0, 0.0,
                0.0, 0.022, 0.0, 0.0, 0.0, 0.0, 0.002, 0.0,
            ],
            None, None, 0.002, 0.027,
        ),
    ],
)
def test_galevo_uses_completed_two_hour_buckets(
    consumption_type, buckets, oldest, before_shift, after_shift, yesterday
):
    """Issue #553 comment 7189168481 records the roll at 10:19 in Bucharest."""
    bucharest = zoneinfo.ZoneInfo("Europe/Bucharest")
    dt_util.set_default_time_zone(bucharest)
    sequence = {"k": consumption_type.value, "p": DAY.value}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO

    if oldest is not None:  # Only the central heating arrays were captured at 09:18.
        sequence["v"] = [oldest, *buckets[:-1]]
        first = dt.datetime(2026, 11, 26, 9, 18, 51, tzinfo=bucharest)
        assert period_total(device, consumption_type, DAY, now=first) == pytest.approx(
            before_shift
        )

    for hour in (10, 11, 12):
        # The reporter's 11:19 fetch was unchanged. Also simulate a delayed
        # response at 12:19, after the next two-hour boundary.
        sequence["v"] = buckets.copy()
        now = dt.datetime(2026, 11, 26, hour, 19, tzinfo=bucharest)
        assert period_total(device, consumption_type, DAY, now=now) == pytest.approx(
            after_shift
        )
        assert previous_day_total(device, consumption_type, now=now) == pytest.approx(
            yesterday
        )

    sequence["v"] = [*buckets[1:], 0.1]
    rolled = dt.datetime(2026, 11, 26, 12, 24, tzinfo=bucharest)
    assert period_total(device, consumption_type, DAY, now=rolled) == pytest.approx(
        after_shift + 0.1
    )


@pytest.mark.parametrize(
    "consumption_type",
    [
        ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY,
        ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY,
        ConsumptionType.CENTRAL_COOLING_TOTAL_ENERGY,
    ],
)
def test_galevo_total_energy_counts_each_two_hour_bucket_once(consumption_type):
    """A GALEVO heat pump also reports total energy in two-hour buckets.

    Replays two days of hourly polls at hh:53 in Europe/Bucharest. As with
    the gas and electricity sequences in #553, the cloud returns the 24
    latest completed two-hour buckets (48 h) on even UTC hours, so `v[]`
    only advances on every second poll. Read as hourly buckets, each day
    also counted about half of the day before (79.7 kWh reported for a day
    whose buckets add up to about 33 kWh).
    """
    bucharest = zoneinfo.ZoneInfo("Europe/Bucharest")
    dt_util.set_default_time_zone(bucharest)
    sequence = {"k": consumption_type.value, "p": DAY.value}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO
    two_hours = dt.timedelta(hours=2)
    origin = dt.datetime(2026, 12, 1, tzinfo=UTC)

    def bucket_value(start):
        # A distinct value per bucket, so counting one twice changes the sum.
        return round(1 + (start - origin) / two_hours / 100, 3)

    def cloud_reply(now):
        hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        latest = hour - dt.timedelta(hours=hour.hour % 2) - two_hours
        return [bucket_value(latest - (23 - i) * two_hours) for i in range(24)], latest

    def day_total(day, latest):
        start = dt_util.as_utc(dt_util.start_of_local_day(day))
        starts = (start + i * two_hours for i in range(12))
        return sum(bucket_value(s) for s in starts if s <= latest)

    poll = dt.datetime(2026, 12, 3, 0, 53, tzinfo=bucharest)
    while poll <= dt.datetime(2026, 12, 5, 0, 53, tzinfo=bucharest):
        sequence["v"], latest = cloud_reply(poll)
        assert period_total(device, consumption_type, DAY, now=poll) == pytest.approx(
            day_total(poll.date(), latest)
        ), poll
        last_poll = poll
        poll += dt.timedelta(hours=1)

    # The 22:00-24:00 bucket of 4 December arrives after midnight.
    assert previous_day_total(device, consumption_type, now=last_poll) == pytest.approx(
        day_total(dt.date(2026, 12, 4), latest)
    )


@pytest.mark.parametrize(
    ("consumption_type", "buckets", "yesterday"),
    [
        (ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY, FLEX_M_HEATING, 17.782),
        (ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY, FLEX_M_DHW, 5.817),
    ],
)
def test_galevo_odd_utc_buckets_keep_their_day_after_a_missed_poll(
    consumption_type, buckets, yesterday
):
    """GALEVO buckets start at even local hours: odd UTC hours in Warsaw.

    Replays hourly polls at hh:13 UTC around the PR #587 capture. The 13:13
    poll is missed, so the next bucket first shows at 14:13, in the second
    hour of its window. Dated on the even-UTC grid, that list moved every
    bucket one slot later: yesterday's last bucket (v[17]) joined today's
    total, and the next update took it out again. The 10:13 poll, also in
    the second hour of its window, is the first one after a start.
    """
    dt_util.set_default_time_zone(zoneinfo.ZoneInfo("Europe/Warsaw"))
    sequence = {"k": consumption_type.value, "p": DAY.value}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO
    later = [0.5, 0.25]  # the 11:00-13:00 and 13:00-15:00 UTC buckets
    today = sum(buckets[18:])  # from the 00:00-02:00 local bucket

    for hour, values, expected in (
        (10, [1.0, *buckets[:-1]], today - buckets[-1]),
        (11, buckets, today),
        (12, buckets, today),
        (14, [*buckets[1:], later[0]], today + later[0]),
        (15, [*buckets[2:], *later], today + sum(later)),
        (16, [*buckets[2:], *later], today + sum(later)),
    ):
        sequence["v"] = values
        now = dt.datetime(2026, 12, 5, hour, 13, tzinfo=UTC)
        assert period_total(device, consumption_type, DAY, now=now) == pytest.approx(
            expected
        ), hour
        assert previous_day_total(device, consumption_type, now=now) == pytest.approx(
            yesterday
        ), hour


def test_galevo_list_seen_before_its_newest_bucket_is_listed_keeps_its_dates():
    """The cloud lists a bucket some minutes after it ends.

    Replays polls at hh:05 UTC in Europe/Warsaw, with each bucket listed
    10 minutes after it ends. The 12:05 poll is missed, so the 13:05 poll
    is the first to see the 09:00-11:00 UTC bucket, while the 11:00-13:00
    bucket that the clock expects is not listed yet. Dated from the clock,
    every bucket moved one slot later until the next fetch.
    """
    dt_util.set_default_time_zone(zoneinfo.ZoneInfo("Europe/Warsaw"))
    consumption_type = ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY
    sequence = {"k": consumption_type.value, "p": DAY.value}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO
    today = sum(FLEX_M_HEATING[18:])

    for hour, values, expected in (
        (10, [1.0, *FLEX_M_HEATING[:-1]], today - FLEX_M_HEATING[-1]),
        (11, [1.0, *FLEX_M_HEATING[:-1]], today - FLEX_M_HEATING[-1]),
        (13, FLEX_M_HEATING, today),
        (14, [*FLEX_M_HEATING[1:], 0.5], today + 0.5),
        (15, [*FLEX_M_HEATING[1:], 0.5], today + 0.5),
        (16, [*FLEX_M_HEATING[2:], 0.5, 0.25], today + 0.75),
    ):
        sequence["v"] = values
        now = dt.datetime(2026, 12, 5, hour, 5, tzinfo=UTC)
        assert period_total(device, consumption_type, DAY, now=now) == pytest.approx(
            expected
        ), hour
        assert previous_day_total(device, consumption_type, now=now) == pytest.approx(
            17.782
        ), hour


def test_galevo_dates_a_changed_list_from_the_previous_one():
    """A changed list keeps the dates of the buckets it shares with the last one.

    Home Assistant runs in UTC here, so the clock expects buckets at even
    UTC hours, but this plant adds them at odd ones. The 13:13 poll is
    missed, and the 14:13 poll comes before the bucket the clock expects.
    """
    dt_util.set_default_time_zone(dt_util.UTC)
    consumption_type = ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY
    sequence = {"k": consumption_type.value, "p": DAY.value}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO

    totals = []
    for hour, values in (
        (11, FLEX_M_HEATING),
        (12, FLEX_M_HEATING),
        (14, [*FLEX_M_HEATING[1:], 0.5]),
        (15, [*FLEX_M_HEATING[2:], 0.5, 0.25]),
    ):
        sequence["v"] = values
        now = dt.datetime(2026, 12, 5, hour, 13, tzinfo=UTC)
        totals.append(period_total(device, consumption_type, DAY, now=now))

    # Each new bucket adds its own value, and no other bucket changes day.
    assert totals == pytest.approx(
        [totals[0], totals[0], totals[0] + 0.5, totals[0] + 0.75]
    )


def test_galevo_first_fetch_dated_too_late_is_corrected_by_the_clock():
    """A list is never dated after the clock's latest bucket.

    The first fetch, at 13:05 UTC in Europe/Warsaw, comes before the cloud
    lists the 11:00-13:00 UTC bucket, so the clock dates the list a bucket
    too late. The next list, moved on by one, would be dated after the
    clock if dated from the first one, so the clock corrects the dates.
    They then stay correct, also over a restart.
    """
    dt_util.set_default_time_zone(zoneinfo.ZoneInfo("Europe/Warsaw"))
    consumption_type = ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY
    sequence = {"k": consumption_type.value, "p": DAY.value, "v": FLEX_M_HEATING}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO
    today = sum(FLEX_M_HEATING[18:])

    period_total(
        device, consumption_type, DAY, now=dt.datetime(2026, 12, 5, 13, 5, tzinfo=UTC)
    )
    sequence["v"] = [*FLEX_M_HEATING[1:], 0.5]
    now = dt.datetime(2026, 12, 5, 14, 5, tzinfo=UTC)
    assert period_total(device, consumption_type, DAY, now=now) == pytest.approx(
        today + 0.5
    )
    assert previous_day_total(device, consumption_type, now=now) == pytest.approx(
        17.782
    )

    saved = json.loads(
        json.dumps(
            (
                export_history(device, consumption_type),
                export_bucket_snapshot(device, consumption_type),
            )
        )
    )
    restarted = _device([sequence])
    restarted.system_type = SystemType.GALEVO
    now += dt.timedelta(minutes=30)
    restore_history(
        restarted, consumption_type, saved[0], saved_snapshot=saved[1], now=now
    )
    assert period_total(restarted, consumption_type, DAY, now=now) == pytest.approx(
        today + 0.5
    )
    sequence["v"] = [*FLEX_M_HEATING[2:], 0.5, 0.25]
    now = dt.datetime(2026, 12, 5, 16, 5, tzinfo=UTC)
    assert period_total(restarted, consumption_type, DAY, now=now) == pytest.approx(
        today + 0.75
    )


def test_galevo_restart_that_moves_the_poll_time_keeps_the_dates():
    """Issue #586: polls at hh:07 before a restart and at hh:31 after it.

    In Europe/Rome the buckets start at odd UTC hours. 0.283 is the last
    bucket of 4 December (22:00-24:00 local) and must not count on the 5th.
    """
    consumption_type = ConsumptionType.CENTRAL_HEATING_GAS
    series = [round(0.1 + 0.01 * i, 3) for i in range(23)] + [0.283, 0.022, 0.047, 0.18]
    sequence = {"k": consumption_type.value, "p": DAY.value}
    device = _device([sequence])
    device.system_type = SystemType.GALEVO

    totals = []
    for offset, hour, minute in ((0, 0, 7), (1, 2, 7), (2, 3, 31), (3, 5, 31)):
        if offset == 2:  # Restart: a new device restores the saved data.
            saved = json.loads(
                json.dumps(
                    (
                        export_history(device, consumption_type),
                        export_bucket_snapshot(device, consumption_type),
                    )
                )
            )
            device = _device([sequence])
            device.system_type = SystemType.GALEVO
        sequence["v"] = series[offset : offset + 24]
        now = dt.datetime(2026, 12, 5, hour, minute, tzinfo=UTC)
        if offset == 2:
            restore_history(
                device, consumption_type, saved[0], saved_snapshot=saved[1], now=now
            )
        totals.append(period_total(device, consumption_type, DAY, now=now))

    assert totals == pytest.approx([0.0, 0.022, 0.069, 0.249])
    assert previous_day_total(device, consumption_type, now=now) == pytest.approx(
        sum(series[12:24])
    )


def test_date_from_snapshot_needs_a_single_matching_shift():
    step = dt.timedelta(hours=2)
    latest = dt.datetime(2026, 12, 5, 8, tzinfo=UTC)
    clock = latest + 2 * step
    previous = tuple(round(0.1 * i, 3) for i in range(1, 25))
    zeros = (0.0,) * 24
    cases = [
        ("moved on by one", previous, (*previous[1:], 9.0), latest + step),
        ("missed poll", previous, (*previous[2:], 8.0, 9.0), latest + 2 * step),
        ("newest revised", previous, (*previous[:-1], 9.0), latest),
        ("moved on, newest revised", previous, (*previous[1:-1], 8.0, 9.0), latest + step),
        ("null matches anything", previous, (None, *previous[2:-1], None, 9.0), latest + step),
        ("text of a number matches it", previous, (*map(str, previous[1:]), 9.0), latest + step),
        ("other text matches nothing", previous, ("x", *previous[2:], 9.0), clock),
        ("all zeros: the clock decides", zeros, (*zeros[1:], 0.5), clock),
        ("no match: the clock decides", previous, tuple(reversed(previous)), clock),
        ("other length: the clock decides", previous, previous[1:], clock),
        ("past the clock: the clock decides", previous, (*previous[3:], 7.0, 8.0, 9.0), clock),
    ]
    for name, old, new, expected in cases:
        assert _date_from_snapshot((latest, old), new, clock, step) == expected, name
    # A previous list dated after the clock (the clock moved back) is not used.
    moved_on = (*previous[1:], 9.0)
    assert _date_from_snapshot((clock + step, previous), moved_on, clock, step) == clock


def test_hourly_buckets_advance_on_equal_snapshots():
    device = _device(_day_sequence([0.1] * 24))
    device.system_type = SystemType.BSB
    now = dt.datetime(2026, 11, 26, 9, 18, tzinfo=ROME)
    assert period_total(device, DHW, DAY, now=now) == pytest.approx(1.0)

    device.consumptions_sequences = _day_sequence([0.1] * 24)
    assert period_total(device, DHW, DAY, now=now + dt.timedelta(hours=1)) == pytest.approx(
        1.1
    )


@pytest.mark.parametrize(
    "start",
    [
        "2026-11-31T08:00:00+00:00",
        "2026-11-25T23:00:00+00:00",
        "2026-11-26T02:00:00+00:00",
    ],
    ids=["invalid-date", "odd-hour", "future-hour"],
)
def test_galevo_ignores_a_saved_snapshot_with_an_invalid_bucket_start(start):
    consumption_type = ConsumptionType.CENTRAL_HEATING_GAS
    buckets = [1.0] * 23 + [2.0]
    device = _device([{"k": consumption_type.value, "p": DAY.value, "v": buckets}])
    device.system_type = SystemType.GALEVO
    now = dt.datetime(2026, 11, 26, 3, 5, tzinfo=ROME)

    restore_history(
        device, consumption_type, {}, saved_snapshot=[start, buckets], now=now
    )

    # Only the 00:00-02:00 local bucket of the day has ended (v[23]).
    assert period_total(device, consumption_type, DAY, now=now) == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("system_type", "whe_type", "model", "consumption_type", "expected"),
    [
        (SystemType.VELIS, WheType.Evo2, 4, DHW, 0.1),
        (
            SystemType.VELIS,
            WheType.NuosSplit,
            6,
            ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY,
            0.1,
        ),
        (
            SystemType.VELIS,
            WheType.NuosSplit,
            5,
            ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY,
            0.3,
        ),
        (SystemType.BSB, WheType.Evo2, 4, DHW, 0.3),
        (
            SystemType.GALEVO,
            WheType.Evo2,
            4,
            ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY,
            0.3,
        ),
        (SystemType.VELIS, WheType.Evo, 4, DHW, 0.3),
        (SystemType.VELIS, WheType.Evo2, 5, DHW, 0.3),
        (SystemType.VELIS, WheType.Evo2, 4, ConsumptionType.DOMESTIC_HOT_WATER_ELECTRICITY, 0.3),
        (
            SystemType.VELIS,
            WheType.NuosSplit,
            7,
            ConsumptionType.DOMESTIC_HOT_WATER_RESISTOR_ELECTRICITY,
            0.3,
        ),
        (
            SystemType.VELIS,
            WheType.LydosHybrid,
            7,
            ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY,
            0.3,
        ),
    ],
)
def test_two_hour_buckets_apply_only_to_confirmed_model_and_consumption_type(
    system_type, whe_type, model, consumption_type, expected
):
    device = _device([{"k": consumption_type.value, "p": DAY.value, "v": [0.1] * 24}])
    device.system_type = system_type
    device.whe_type = whe_type
    device.whe_model_type = model
    now = dt.datetime(2026, 11, 26, 2, 5, tzinfo=ROME)

    assert period_total(device, consumption_type, DAY, now=now) == pytest.approx(expected)


def test_period_total_last_day_slices_to_local_today_only():
    """v[23] is the current hour; only buckets since LOCAL midnight are summed.

    At 14:05 Rome (CEST, 12:05 UTC) today's slice is the last 15 buckets
    (00:00..14:00 local), i.e. v[9:]. A reading from yesterday evening
    (v[8], 23:00 local) must not be included.
    """
    v = [0.0] * 24
    v[8] = 0.45   # yesterday 23:00 local
    v[9] = 0.20   # today 00:00 local (first hour of today)
    v[19] = 0.45  # today 10:00 local
    now = dt.datetime(2026, 5, 6, 14, 5, tzinfo=ROME)
    assert _total(v, now) == pytest.approx(0.65)


def test_period_total_includes_local_night_hours_before_utc_midnight():
    """00:30 Rome in summer is 22:30 UTC the previous day.

    Today (local) has only 1 bucket so far, even though the UTC day started
    22 hours ago. A UTC-based cut would include yesterday's evening.
    """
    v = [0.1] * 24
    v[23] = 0.05
    now = dt.datetime(2026, 5, 6, 22, 30, tzinfo=UTC)  # 00:30 local, 6 May -> 7 May
    assert _total(v, now) == pytest.approx(0.05)


def test_period_total_last_day_at_local_midnight_returns_only_current_hour():
    v = [0.1] * 24
    v[23] = 0.05
    now = dt.datetime(2026, 5, 6, 0, 5, tzinfo=ROME)
    assert _total(v, now) == pytest.approx(0.05)


def test_period_total_last_day_at_2300_local_sums_full_array():
    now = dt.datetime(2026, 5, 6, 23, 59, tzinfo=ROME)
    assert _total([0.1] * 24, now) == pytest.approx(2.4)


def test_period_total_handles_spring_forward_day():
    """On 2026-03-29 Rome skips 02:00->03:00, so the day has 23 hours.

    At 12:30 CEST (10:30 UTC) 11 local hours have elapsed since midnight
    (00:00 CET = 23:00 UTC), so 12 buckets belong to today.
    """
    v = [0.0] * 24
    v[12] = 1.0   # oldest of today's 12 buckets (v[12:])
    v[11] = 5.0   # one earlier -> yesterday
    now = dt.datetime(2026, 3, 29, 12, 30, tzinfo=ROME)
    assert _total(v, now) == pytest.approx(1.0)


def test_period_total_handles_fall_back_day():
    """On 2026-10-25 Rome repeats 02:00-03:00, so the day has 25 hours.

    At 12:30 CET (11:30 UTC) 13 hours have elapsed since midnight
    (00:00 CEST = 22:00 UTC), so 14 buckets belong to today.
    """
    v = [0.0] * 24
    v[10] = 1.0   # 14th bucket from the end -> still today
    v[9] = 5.0    # one earlier -> yesterday
    now = dt.datetime(2026, 10, 25, 12, 30, tzinfo=ROME)
    assert _total(v, now) == pytest.approx(1.0)


def test_total_does_not_drop_in_last_hour_of_fall_back_day():
    """The 25th bucket of a fall-back day is kept after it leaves v[].

    2026-10-25 in Rome has 25 hours. At 22:30 CET the cloud's 24 buckets
    start exactly at local midnight (v[0]). At 23:30 CET the window has
    rolled: the midnight bucket is gone from v[], but it still belongs to
    today and last_reset has not moved, so the total must not decrease.
    """
    v_2230 = [0.7] + [0.1] * 23  # v[0] = 00:00-01:00 CEST
    v_2330 = v_2230[1:] + [0.05]  # rolled by one hour
    at_2230 = dt.datetime(2026, 10, 25, 22, 30, tzinfo=ROME)
    at_2330 = dt.datetime(2026, 10, 25, 23, 30, tzinfo=ROME)
    device = _device(_day_sequence(v_2230))

    before = period_total(device, DHW, DAY, now=at_2230)
    device.consumptions_sequences = _day_sequence(v_2330)
    after = period_total(device, DHW, DAY, now=at_2330)

    assert before == pytest.approx(3.0)
    assert after == pytest.approx(3.05)
    assert period_last_reset(DAY, now=at_2230) == period_last_reset(DAY, now=at_2330)


def test_fall_back_last_hour_without_history_sums_the_24_available_buckets():
    """After a restart only the cloud's 24 buckets are known."""
    v = [0.1] * 23 + [0.05]
    now = dt.datetime(2026, 10, 25, 23, 30, tzinfo=ROME)
    assert _total(v, now) == pytest.approx(2.35)


def test_old_bucket_is_not_counted_on_a_normal_day():
    """The 25-hour history must not leak yesterday into a 24-hour day."""
    v_before = [0.7] + [0.1] * 23
    v_after = v_before[1:] + [0.05]
    device = _device(_day_sequence(v_before))

    period_total(device, DHW, DAY, now=dt.datetime(2026, 5, 6, 22, 30, tzinfo=ROME))
    device.consumptions_sequences = _day_sequence(v_after)
    total = period_total(
        device, DHW, DAY, now=dt.datetime(2026, 5, 6, 23, 30, tzinfo=ROME)
    )

    assert total == pytest.approx(2.35)


def test_data_fetched_before_midnight_is_not_counted_as_today():
    """Until the next fetch, yesterday's last bucket stays in yesterday."""
    device = _device(_day_sequence([0.1] * 24))

    before = period_total(
        device, DHW, DAY, now=dt.datetime(2026, 5, 6, 23, 40, tzinfo=ROME)
    )
    after = period_total(
        device, DHW, DAY, now=dt.datetime(2026, 5, 7, 0, 10, tzinfo=ROME)
    )

    assert before == pytest.approx(2.4)
    assert after == pytest.approx(0.0)


def test_value_and_last_reset_change_together_at_local_midnight():
    """HA needs the value to restart exactly when last_reset moves."""
    before = dt.datetime(2026, 5, 6, 23, 59, tzinfo=ROME)
    after = dt.datetime(2026, 5, 7, 0, 1, tzinfo=ROME)
    v_before = [0.1] * 24
    v_after = [0.1] * 23 + [0.02]  # buckets rolled by one hour
    assert _total(v_before, before) == pytest.approx(2.4)
    assert _total(v_after, after) == pytest.approx(0.02)
    assert period_last_reset(DAY, now=before) != period_last_reset(DAY, now=after)


def test_period_total_non_last_day_sums_full_array():
    """Week/month/year intervals are summed in full (no slicing yet)."""
    sequences = [
        {
            "k": ConsumptionType.DOMESTIC_HOT_WATER_ELECTRICITY.value,
            "p": ConsumptionTimeInterval.LAST_WEEK.value,
            "v": [None, 1.2, None, 0.8],
        }
    ]
    total = period_total(
        _device(sequences),
        ConsumptionType.DOMESTIC_HOT_WATER_ELECTRICITY,
        ConsumptionTimeInterval.LAST_WEEK,
    )
    assert total == pytest.approx(2.0)


def test_period_total_last_day_short_array_falls_back_to_full_sum():
    """If for some reason v[] isn't 24 elements, do not slice (defensive)."""
    sequences = [
        {
            "k": ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY.value,
            "p": ConsumptionTimeInterval.LAST_DAY.value,
            "v": [0.1, 0.2, 0.3],
        }
    ]
    now = dt.datetime(2026, 5, 6, 14, 0, 0, tzinfo=dt.timezone.utc)
    total = period_total(
        _device(sequences),
        ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY,
        ConsumptionTimeInterval.LAST_DAY,
        now=now,
    )
    assert total == pytest.approx(0.6)


def test_period_total_returns_none_when_no_sequences():
    assert (
        period_total(
            _device([]),
            ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY,
            ConsumptionTimeInterval.LAST_DAY,
        )
        is None
    )


def test_period_total_returns_none_when_no_match():
    sequences = [
        {
            "k": ConsumptionType.CENTRAL_HEATING_GAS.value,
            "p": ConsumptionTimeInterval.LAST_DAY.value,
            "v": [1.0, 2.0],
        }
    ]
    assert (
        period_total(
            _device(sequences),
            ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY,
            ConsumptionTimeInterval.LAST_DAY,
        )
        is None
    )


def test_period_total_returns_none_for_empty_buckets():
    sequences = [
        {
            "k": ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY.value,
            "p": ConsumptionTimeInterval.LAST_DAY.value,
            "v": [],
        }
    ]
    assert (
        period_total(
            _device(sequences),
            ConsumptionType.DOMESTIC_HOT_WATER_TOTAL_ENERGY,
            ConsumptionTimeInterval.LAST_DAY,
        )
        is None
    )


def test_last_reset_day_is_local_midnight():
    now = dt.datetime(2026, 5, 6, 14, 32, 17, tzinfo=ROME)
    reset = period_last_reset(DAY, now=now)
    assert reset == dt.datetime(2026, 5, 6, 0, 0, tzinfo=ROME)
    assert dt_util.as_utc(reset) == dt.datetime(2026, 5, 5, 22, 0, tzinfo=UTC)


def test_last_reset_day_follows_local_date_not_utc_date():
    """23:30 UTC on 6 May is already 7 May in Rome."""
    now = dt.datetime(2026, 5, 6, 23, 30, tzinfo=UTC)
    assert period_last_reset(DAY, now=now) == dt.datetime(2026, 5, 7, 0, 0, tzinfo=ROME)


def test_last_reset_is_stable_within_the_day():
    a = period_last_reset(DAY, now=dt.datetime(2026, 5, 6, 0, 1, tzinfo=ROME))
    b = period_last_reset(DAY, now=dt.datetime(2026, 5, 6, 23, 59, tzinfo=ROME))
    assert a == b


def test_last_reset_week_is_monday_local_midnight():
    # 2026-05-06 is a Wednesday -> Monday is 2026-05-04
    now = dt.datetime(2026, 5, 6, 14, 32, 17, tzinfo=ROME)
    reset = period_last_reset(ConsumptionTimeInterval.LAST_WEEK, now=now)
    assert reset == dt.datetime(2026, 5, 4, 0, 0, tzinfo=ROME)


def test_last_reset_month_is_first_of_month_local_midnight():
    now = dt.datetime(2026, 5, 6, 14, 32, 17, tzinfo=ROME)
    reset = period_last_reset(ConsumptionTimeInterval.LAST_MONTH, now=now)
    assert reset == dt.datetime(2026, 5, 1, 0, 0, tzinfo=ROME)


def test_last_reset_year_is_first_of_year_local_midnight():
    now = dt.datetime(2026, 5, 6, 14, 32, 17, tzinfo=ROME)
    reset = period_last_reset(ConsumptionTimeInterval.LAST_YEAR, now=now)
    assert reset == dt.datetime(2026, 1, 1, 0, 0, tzinfo=ROME)


def test_last_reset_normalizes_naive_input_as_utc():
    # 23:30 UTC naive -> 01:30 on 7 May in Rome
    now = dt.datetime(2026, 5, 6, 23, 30)
    reset = period_last_reset(DAY, now=now)
    assert reset == dt.datetime(2026, 5, 7, 0, 0, tzinfo=ROME)
    assert reset.tzinfo is not None


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "Asia/Kathmandu"])
def test_fractional_offset_days_split_the_buckets_without_gaps(zone):
    """Local midnight at :30 / :45 UTC: the bucket spanning it is the new day's.

    History keys are whole UTC hours. Storing and lookup use the same
    alignment, so yesterday can be closed and no bucket is counted twice.
    """
    tz = zoneinfo.ZoneInfo(zone)
    dt_util.set_default_time_zone(tz)
    device = _device(_day_sequence([0.1] * 23 + [0.2]))
    # 23:10 local: v[23] is the 17:00 UTC bucket, today's last one.
    assert period_total(
        device, DHW, DAY, now=dt.datetime(2026, 5, 6, 23, 10, tzinfo=tz)
    ) == pytest.approx(2.5)

    # 23:50 local: the current 18:00 UTC bucket spans midnight -> tomorrow.
    device.consumptions_sequences = _day_sequence([0.1] * 22 + [0.8, 0.05])
    before_midnight = dt.datetime(2026, 5, 6, 23, 50, tzinfo=tz)
    assert period_total(device, DHW, DAY, now=before_midnight) == pytest.approx(3.1)

    after_midnight = dt.datetime(2026, 5, 7, 0, 10, tzinfo=tz)
    assert previous_day_total(device, DHW, now=after_midnight) == pytest.approx(3.1)
    assert period_total(device, DHW, DAY, now=after_midnight) == pytest.approx(0.05)


def test_fractional_offset_fall_back_day_keeps_25_buckets():
    """Australia/Adelaide falls back from +10:30 to +9:30 on 2026-04-05."""
    tz = zoneinfo.ZoneInfo("Australia/Adelaide")
    dt_util.set_default_time_zone(tz)
    device = _device(_day_sequence([0.1] * 24))
    period_total(device, DHW, DAY, now=dt.datetime(2026, 4, 5, 21, 10, tzinfo=tz))

    device.consumptions_sequences = _day_sequence([0.1] * 24)
    last_hour = dt.datetime(2026, 4, 5, 23, 10, tzinfo=tz)
    assert period_total(device, DHW, DAY, now=last_hour) == pytest.approx(2.5)
    assert previous_day_total(
        device, DHW, now=dt.datetime(2026, 4, 6, 0, 10, tzinfo=tz)
    ) == pytest.approx(2.5)


def test_fall_back_day_can_be_closed_after_hours_of_failed_polls():
    """Europe/Rome, 2026-10-25 lasts 25 hours; the next fetch is at 03:10."""
    device = _device(_day_sequence([0.1] * 24))
    for hour in (4, 12, 20):
        device.consumptions_sequences = _day_sequence([0.1] * 24)
        period_total(
            device, DHW, DAY, now=dt.datetime(2026, 10, 25, hour, 10, tzinfo=ROME)
        )
    device.consumptions_sequences = _day_sequence([0.1] * 24)
    total = previous_day_total(
        device, DHW, now=dt.datetime(2026, 10, 26, 3, 10, tzinfo=ROME)
    )
    assert total == pytest.approx(2.5)


def test_history_round_trip_keeps_fresh_buckets_and_drops_bad_ones():
    from custom_components.ariston.energy import export_history

    now = dt.datetime(2026, 5, 7, 0, 5, tzinfo=ROME)
    assert export_history(_device([]), DHW) == {}

    device = _device(_day_sequence([0.1] * 23 + [0.2]))
    period_total(device, DHW, DAY, now=dt.datetime(2026, 5, 6, 23, 5, tzinfo=ROME))
    saved = export_history(device, DHW)
    assert len(saved) == 24

    restored = _device(_day_sequence([0.1] * 22 + [0.8, 0.0]))
    period_total(restored, DHW, DAY, now=now)  # fresh fetch first
    restore_history(
        restored,
        DHW,
        {
            **saved,
            "2026-05-04T00:00:00+00:00": 9.0,  # older than the retained window
            "2026-05-06T21:00:00": 9.0,  # naive
            "not a date": 9.0,
            "2026-05-06T03:00:00+00:00": None,
            "2026-05-06T04:00:00+00:00": "x",
        },
        now=now,
    )
    restore_history(restored, DHW, "not a dict", now=now)

    # 00:00 bucket from the saved history, 23:00 bucket from the fresh fetch.
    assert previous_day_total(restored, DHW, now=now) == pytest.approx(3.1)
    assert "2026-05-04T00:00:00+00:00" not in export_history(restored, DHW)


def test_all_null_reply_is_missing_data():
    """A 24-slot reply of nulls neither counts as zero nor erases history."""
    device = _device(_day_sequence([0.1] * 23 + [0.2]))
    period_total(device, DHW, DAY, now=dt.datetime(2026, 5, 6, 23, 5, tzinfo=ROME))

    device.consumptions_sequences = _day_sequence([None] * 24)
    now = dt.datetime(2026, 5, 7, 0, 5, tzinfo=ROME)
    assert period_total(device, DHW, DAY, now=now) is None
    assert previous_day_total(device, DHW, now=now) is None

    device.consumptions_sequences = _day_sequence([0.1] * 22 + [0.8, 0.0])
    assert previous_day_total(device, DHW, now=now) == pytest.approx(3.1)


def test_null_buckets_keep_known_values():
    device = _device(_day_sequence([0.1] * 23 + [0.2]))
    period_total(device, DHW, DAY, now=dt.datetime(2026, 5, 6, 23, 5, tzinfo=ROME))

    # Only the new hour is reported; the overlapping hours come back null.
    device.consumptions_sequences = _day_sequence([None] * 23 + [0.05])
    now = dt.datetime(2026, 5, 7, 0, 5, tzinfo=ROME)
    assert period_total(device, DHW, DAY, now=now) == pytest.approx(0.05)
    assert previous_day_total(device, DHW, now=now) == pytest.approx(2.5)


def test_all_null_reply_for_other_intervals_is_missing_data():
    sequences = [{"k": DHW.value, "p": ConsumptionTimeInterval.LAST_WEEK.value,
                  "v": [None] * 7}]
    assert period_total(
        _device(sequences), DHW, ConsumptionTimeInterval.LAST_WEEK
    ) is None
