"""Tests for water heater write verification."""

import asyncio
from unittest.mock import AsyncMock, Mock, call

import pytest

from ariston.ariston_api import ConnectionException
from ariston.const import (
    EvoDeviceProperties,
    LuxPlantMode,
    MedDeviceSettings,
    NuosSplitProperties,
)
from ariston.lux_device import AristonLuxDevice
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.ariston.const import (
    ARISTON_NUMBER_TYPES,
    ARISTON_WATER_HEATER_TYPES,
)
from custom_components.ariston.coordinator import DeviceDataUpdateCoordinator
from custom_components.ariston.number import AristonNumber
from custom_components.ariston.water_heater import AristonWaterHeater


@pytest.fixture
def water_heater(coordinator, ariston_device):
    """Make an entity whose device keeps returning the old state."""
    ariston_device.water_heater_target_temperature = 50
    ariston_device.water_heater_temperature_step = 0.1
    ariston_device.water_heater_current_mode_text = "MANUAL"
    ariston_device.async_set_water_heater_temperature = AsyncMock()
    ariston_device.async_set_water_heater_operation_mode = AsyncMock()
    entity = AristonWaterHeater(coordinator, ARISTON_WATER_HEATER_TYPES[0])
    entity.async_write_ha_state = Mock()
    return entity


@pytest.mark.parametrize(
    ("reported", "attempts"),
    [(55, 1), (55.05, 1), (55.06, 2)],
)
async def test_temperature_verification_tolerance(
    coordinator, ariston_device, water_heater, reported, attempts
):
    """Accept rounding up to half of the device step."""
    await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    ariston_device.water_heater_target_temperature = reported

    await coordinator.async_refresh()

    assert ariston_device.async_set_water_heater_temperature.await_args_list == [
        call(55)
    ] * attempts

    if attempts == 1:
        # A later device change must not revive the command once confirmed.
        ariston_device.water_heater_target_temperature = 50
        await coordinator.async_refresh()
        ariston_device.async_set_water_heater_temperature.assert_awaited_once_with(55)


async def test_mode_verification_stops_after_three_retries(
    coordinator, ariston_device, water_heater, caplog
):
    """Stop after three retries even if the device still reports the old mode."""
    await water_heater.async_set_operation_mode("BOOST")
    for _ in range(5):
        await coordinator.async_refresh()

    assert ariston_device.async_set_water_heater_operation_mode.await_args_list == [
        call("BOOST")
    ] * 4
    assert "gave up after 3 retries" in caplog.text
    assert coordinator.update_method.await_count == 5


async def test_partial_poll_keeps_pending_temperature(
    coordinator, ariston_device, water_heater
):
    """Wait for a poll that includes the setting before retrying."""
    await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    setter = ariston_device.async_set_water_heater_temperature
    ariston_device.water_heater_target_temperature = None

    await coordinator.async_refresh()

    assert coordinator.last_update_success
    setter.assert_awaited_once_with(55)

    ariston_device.water_heater_target_temperature = 50
    await coordinator.async_refresh()

    assert setter.await_args_list == [call(55), call(55)]


@pytest.mark.parametrize("old_write_is_retry", [False, True])
async def test_newer_temperature_write_finishes_last(
    coordinator, ariston_device, water_heater, old_write_is_retry
):
    """Wait for an older command or retry before sending the newer command."""
    if old_write_is_retry:
        await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})

    started = asyncio.Event()
    release = asyncio.Event()
    applied = []

    async def write(temperature):
        if temperature == 55:
            started.set()
            await release.wait()
        applied.append(temperature)
        ariston_device.water_heater_target_temperature = temperature

    ariston_device.async_set_water_heater_temperature.side_effect = write
    old_task = asyncio.create_task(
        coordinator.async_refresh()
        if old_write_is_retry
        else water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    )
    try:
        async with asyncio.timeout(1):
            await started.wait()
        new_task = asyncio.create_task(
            water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 60})
        )
        await asyncio.sleep(0)
    finally:
        release.set()
        await old_task
    await new_task
    assert applied == [55, 60]

    ariston_device.water_heater_target_temperature = 55
    await coordinator.async_refresh()

    assert applied == [55, 60, 60]


async def test_reduced_temperature_write_waits_for_comfort_temperature_retry(
    coordinator, ariston_device, water_heater
):
    """The retry cannot restore a reduced temperature that it read before the write."""
    description = next(
        description
        for description in ARISTON_NUMBER_TYPES
        if description.key == NuosSplitProperties.REDUCED_TEMP
    )
    reduced_temperature = AristonNumber(coordinator, description)
    reduced_temperature.async_write_ha_state = Mock()
    ariston_device.water_heater_reduced_temperature = 45
    started = asyncio.Event()
    release = asyncio.Event()

    async def retry(temperature):
        reduced = ariston_device.water_heater_reduced_temperature
        started.set()
        await release.wait()
        ariston_device.water_heater_target_temperature = temperature
        ariston_device.water_heater_reduced_temperature = reduced

    async def set_reduced(temperature):
        ariston_device.water_heater_reduced_temperature = temperature

    reduced_setter = AsyncMock(side_effect=set_reduced)
    ariston_device.async_set_water_heater_reduced_temperature = reduced_setter
    await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    ariston_device.async_set_water_heater_temperature.side_effect = retry
    poll = asyncio.create_task(coordinator.async_refresh())
    try:
        async with asyncio.timeout(1):
            await started.wait()
        new_write = asyncio.create_task(reduced_temperature.async_set_native_value(48))
        await asyncio.sleep(0)
    finally:
        release.set()
        await poll
    await new_write

    assert ariston_device.water_heater_reduced_temperature == 48
    reduced_setter.assert_awaited_once_with(48)


@pytest.mark.parametrize("stale_target", [50, 55])
async def test_poll_started_before_write_cannot_verify_it(
    coordinator, ariston_device, water_heater, stale_target
):
    """A poll already in progress cannot confirm or retry a new write."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def stale_poll():
        started.set()
        await release.wait()
        ariston_device.water_heater_target_temperature = stale_target

    coordinator.update_method.side_effect = stale_poll
    poll = asyncio.create_task(coordinator.async_refresh())
    try:
        await started.wait()
        await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    finally:
        release.set()
        await poll

    setter = ariston_device.async_set_water_heater_temperature
    setter.assert_awaited_once_with(55)

    coordinator.update_method.side_effect = None
    ariston_device.water_heater_target_temperature = 50
    await coordinator.async_refresh()

    assert setter.await_args_list == [call(55), call(55)]


async def test_verification_recovers_from_failed_poll_and_retry(
    coordinator, ariston_device, water_heater, caplog
):
    """Only retry after a successful poll and keep ordinary retry failures local."""
    await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    setter = ariston_device.async_set_water_heater_temperature
    coordinator.update_method.side_effect = ConnectionException(503)
    await coordinator.async_refresh()
    setter.assert_awaited_once_with(55)

    coordinator.update_method.side_effect = None
    setter.side_effect = ConnectionException("private response body")
    caplog.clear()
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert "ConnectionException" in caplog.text
    assert "private response body" not in caplog.text

    setter.side_effect = None
    await coordinator.async_refresh()
    assert setter.await_args_list == [call(55)] * 3


async def test_retry_429_defers_poll_and_skips_other_writes(
    coordinator, ariston_device, water_heater
):
    """Respect the client block and keep the other write pending."""
    await water_heater.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    await water_heater.async_set_operation_mode("BOOST")
    temperature_setter = ariston_device.async_set_water_heater_temperature
    mode_setter = ariston_device.async_set_water_heater_operation_mode
    error = ConnectionException(429)
    error.retry_after = 900
    temperature_setter.side_effect = error

    await coordinator.async_refresh()

    mode_setter.assert_awaited_once_with("BOOST")
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.retry_after == 902

    temperature_setter.side_effect = None
    ariston_device.water_heater_target_temperature = 55
    await coordinator.async_refresh()
    assert mode_setter.await_args_list == [call("BOOST"), call("BOOST")]


async def test_lux_boost_verifies_configured_temperature(hass):
    """Verify the requested temperature when Lux shows the boost maximum."""
    api = Mock(
        async_set_evo_temperature=AsyncMock(),
        async_get_velis_plant_data=AsyncMock(),
    )
    device = AristonLuxDevice(api, {})
    device.plant_settings[MedDeviceSettings.MED_MAX_SETPOINT_TEMPERATURE_MAX] = 80
    api.async_get_velis_plant_data.return_value = {
        EvoDeviceProperties.MODE: LuxPlantMode.BOOST.value,
        EvoDeviceProperties.REQ_TEMP: 55,
    }
    coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, "test", device.async_update_state
    )
    coordinator.async_request_refresh = AsyncMock()
    entity = AristonWaterHeater(coordinator, ARISTON_WATER_HEATER_TYPES[0])
    entity.async_write_ha_state = Mock()

    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    await coordinator.async_refresh()

    assert device.water_heater_target_temperature == 80
    api.async_set_evo_temperature.assert_awaited_once_with(device.gw, 55)
