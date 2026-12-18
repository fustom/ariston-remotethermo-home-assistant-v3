"""Tests for power commands that the cloud reports late."""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from ariston.const import VelisDeviceProperties
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.ariston.const import (
    ARISTON_SWITCH_TYPES,
    ARISTON_WATER_HEATER_TYPES,
)
from custom_components.ariston.switch import AristonSwitch
from custom_components.ariston.water_heater import AristonWaterHeater

POWER_SWITCH = next(
    description
    for description in ARISTON_SWITCH_TYPES
    if description.key == VelisDeviceProperties.ON
)


@pytest.fixture
async def power_switch(coordinator, ariston_device):
    """Make a power switch whose device keeps reporting the old state."""
    ariston_device.water_heater_power_value = False
    ariston_device.async_set_power = AsyncMock()
    entity = AristonSwitch(coordinator, POWER_SWITCH)
    entity.async_write_ha_state = Mock()
    yield entity
    # Cancel the extra polls a test left scheduled.
    await coordinator.async_shutdown()


async def test_stale_poll_keeps_the_commanded_power(
    coordinator, ariston_device, power_switch
):
    """A poll that still reports the old value does not undo the command."""
    listener = Mock()
    coordinator.async_add_listener(listener)

    await power_switch.async_turn_on()

    ariston_device.async_set_power.assert_awaited_once_with(True)
    # No immediate poll: it would only read the old value.
    coordinator.async_request_refresh.assert_not_awaited()
    listener.assert_called_once()
    assert power_switch.is_on is True

    await coordinator.async_refresh()
    assert power_switch.is_on is True

    ariston_device.water_heater_power_value = True
    await coordinator.async_refresh()
    assert power_switch.is_on is True

    # Once confirmed, later changes reported by the cloud are shown.
    ariston_device.water_heater_power_value = False
    await coordinator.async_refresh()
    assert power_switch.is_on is False


async def test_power_polls_again_until_confirmed(
    hass, coordinator, ariston_device, power_switch
):
    """Poll 30 s and 90 s after the command while the cloud lags behind."""
    await power_switch.async_turn_on()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1

    ariston_device.water_heater_power_value = True
    await coordinator.async_refresh()

    # Confirmed: the 90 s poll is cancelled.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=91))
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1


async def test_unconfirmed_power_shows_the_cloud_after_the_hold(
    hass, coordinator, ariston_device, power_switch, freezer, caplog
):
    """Show the reported value once the hold ends, as the command may be lost."""
    await power_switch.async_turn_on()

    freezer.tick(timedelta(seconds=91))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2
    await coordinator.async_refresh()
    assert power_switch.is_on is True

    freezer.tick(timedelta(minutes=4))
    assert power_switch.is_on is False

    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()
    assert "Power True not confirmed by the cloud after 331 s" in caplog.text

    # The command is no longer pending, so the next poll logs nothing.
    caplog.clear()
    await coordinator.async_refresh()
    assert "not confirmed" not in caplog.text


async def test_new_power_command_replaces_the_pending_one(
    hass, coordinator, ariston_device, power_switch, freezer
):
    """A second command restarts the hold and the extra polls."""
    await power_switch.async_turn_on()
    freezer.tick(timedelta(seconds=20))
    await power_switch.async_turn_off()
    assert power_switch.is_on is False

    ariston_device.water_heater_power_value = True
    await coordinator.async_refresh()
    assert power_switch.is_on is False

    # The polls of the first command were cancelled: 31 s after it, none runs.
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    coordinator.async_request_refresh.assert_not_awaited()

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1


async def test_failed_power_command_is_not_held(
    hass, coordinator, ariston_device, power_switch
):
    """A command the cloud refused leaves the reported value and no polls."""
    ariston_device.async_set_power.side_effect = RuntimeError("refused")

    with pytest.raises(RuntimeError):
        await power_switch.async_turn_on()

    assert power_switch.is_on is False
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=91))
    await hass.async_block_till_done()
    coordinator.async_request_refresh.assert_not_awaited()


async def test_failed_poll_keeps_the_commanded_power(
    coordinator, ariston_device, power_switch
):
    """A failed poll neither confirms nor drops the command."""
    await power_switch.async_turn_on()
    coordinator.update_method.side_effect = UpdateFailed("offline")

    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert power_switch.is_on is True


async def test_shutdown_cancels_the_extra_power_polls(
    hass, coordinator, power_switch
):
    """Unloading the entry cancels the polls scheduled for a command."""
    await power_switch.async_turn_on()
    await coordinator.async_shutdown()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=91))
    await hass.async_block_till_done()
    coordinator.async_request_refresh.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "power"),
    [("async_turn_on", True), ("async_turn_off", False)],
)
async def test_water_heater_power_updates_the_switch(
    coordinator, ariston_device, power_switch, method, power
):
    """The water heater on/off uses the same hold as the power switch."""
    ariston_device.water_heater_power_value = not power
    water_heater = AristonWaterHeater(coordinator, ARISTON_WATER_HEATER_TYPES[0])

    await getattr(water_heater, method)()

    ariston_device.async_set_power.assert_awaited_once_with(power)
    coordinator.async_request_refresh.assert_not_awaited()
    assert power_switch.is_on is power
