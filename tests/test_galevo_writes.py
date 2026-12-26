"""Tests for GALEVO thermostat writes and the background read-back."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from freezegun import freeze_time
from pytest_homeassistant.common import async_fire_time_changed

from ariston.ariston_api import AristonAPI, ConnectionException
from ariston.galevo_device import AristonGalevoDevice
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from custom_components.ariston.climate import AristonThermostat
from custom_components.ariston.const import ARISTON_CLIMATE_TYPES
from custom_components.ariston.coordinator import DeviceDataUpdateCoordinator


def items(mode=3, desired=20.0, comfort=21.5, override=0.0):
    """Return fresh cloud data for zone 1, with zone 2 beside it."""
    return {
        "items": [
            {"id": "PlantMode", "zone": 0, "value": 1, "options": [0, 1]},
            *(
                {"id": id_, "zone": zone, "value": value}
                for zone in (1, 2)
                for id_, value in (
                    ("ZoneMode", mode),
                    ("ZoneDesiredTemp", desired),
                    ("ZoneComfortTemp", comfort),
                    ("ZoneDeroga", override),
                )
            ),
        ]
    }


@pytest.fixture
async def setup(hass):
    """Build a thermostat on the real client library with a fake network."""
    await hass.config.async_set_time_zone("Europe/Rome")
    api = AristonAPI("user", "pass", "https://cloud/api/v2/", "test")
    api._async_post = AsyncMock(return_value={"success": True})
    device = AristonGalevoDevice(api, {"gw": "GW", "name": "Boiler", "sys": 3, "zones": []})
    device.features = {"zones": []}
    device.data = items()
    device.menu_items = []
    coordinator = DeviceDataUpdateCoordinator(hass, device, 1800, "test", AsyncMock())
    entity = AristonThermostat(1, coordinator, ARISTON_CLIMATE_TYPES[0])
    entity.async_write_ha_state = Mock()
    yield entity, device, coordinator, api
    await coordinator.async_shutdown()


@pytest.mark.parametrize(
    ("now", "expires"),
    [
        ("2026-12-25 18:31:09+00:00", "2026-12-25T22:30:00"),
        ("2026-12-25 21:59:59+00:00", "2026-12-26T01:45:00"),
        ("2026-07-01 18:15:00+00:00", "2026-07-01T23:15:00"),
    ],
)
async def test_schedule_mode_writes_an_override(setup, now, expires):
    """A change in Time program needs ZoneDeroga with a local expiry time."""
    entity, _, _, api = setup
    with freeze_time(now):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})

    path, body = api._async_post.await_args.args
    assert path == "https://cloud/api/v2/remote/dataItems/GW/set?umsys=si"
    assert body["items"] == [
        {"id": "ZoneDeroga", "prevValue": 0.0, "value": 22.0, "zone": 1, "expiresOn": expires}
    ]
    assert entity.native_target_temperature == 22.0
    assert entity._get_zone_item("ZoneComfortTemp")["value"] == 21.5


async def test_manual_mode_writes_comfort(setup):
    """A change in Manual still sets the comfort temperature."""
    entity, device, _, api = setup
    device.data = items(mode=2)
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    assert api._async_post.await_args.args[1]["items"][0]["id"] == "ZoneComfortTemp"
    assert entity.native_target_temperature == 22.0


async def test_other_zone_is_untouched(setup):
    """Changing zone 1 leaves zone 2 as it was."""
    entity, device, _, _ = setup
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    assert [i["value"] for i in device.data["items"] if i["zone"] == 2] == [3, 20.0, 21.5, 0.0]


async def test_write_returns_before_one_shared_read_back(hass, setup):
    """Two quick changes answer immediately and cause a single poll."""
    entity, _, coordinator, _ = setup
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.5})
    coordinator.update_method.assert_not_awaited()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=21))
    await hass.async_block_till_done()
    coordinator.update_method.assert_awaited_once()


async def test_running_poll_does_not_undo_a_write(hass, setup):
    """A poll that started before the write can't bring back the old target."""
    entity, device, coordinator, _ = setup
    started, release = asyncio.Event(), asyncio.Event()

    async def poll():
        started.set()
        await release.wait()
        device.data = items()

    coordinator.update_method = poll
    task = hass.async_create_task(coordinator.async_refresh())
    await started.wait()
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    release.set()
    await task
    assert entity.native_target_temperature == 22.0

    await coordinator.async_refresh()
    assert entity.native_target_temperature == 20.0


async def test_failed_write_is_reported(setup):
    """A cloud error reaches the user and leaves the old target."""
    entity, _, coordinator, api = setup
    api._async_post.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    assert entity.native_target_temperature == 20.0
    assert coordinator._cancel_refresh_after_set is None


@pytest.mark.parametrize("error", [ConnectionException(500), TimeoutError()])
async def test_failed_setup_waits_a_full_interval(setup, error):
    """Setup isn't retried sooner than a normal poll would come."""
    _, _, coordinator, _ = setup
    coordinator.update_method = AsyncMock(side_effect=error)
    coordinator._in_first_refresh = True
    with pytest.raises(UpdateFailed) as failure:
        await coordinator._async_update_data()
    assert failure.value.retry_after == 1800


async def test_failed_poll_is_not_retried_early(hass, setup):
    """After a server error the next request comes at the normal interval."""
    _, _, coordinator, _ = setup
    coordinator.update_method = AsyncMock(side_effect=ConnectionException(500))
    unsubscribe = coordinator.async_add_listener(Mock())
    await coordinator.async_refresh()
    assert not coordinator.last_update_success

    coordinator.update_method = AsyncMock()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1700))
    await hass.async_block_till_done()
    coordinator.update_method.assert_not_awaited()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1802))
    await hass.async_block_till_done()
    assert coordinator.last_update_success
    unsubscribe()


async def test_writes_during_a_read_back_share_one_follow_up(hass, setup):
    """Later changes add one poll at most, however many there are."""
    entity, _, coordinator, _ = setup
    release = asyncio.Event()
    coordinator.update_method = AsyncMock(side_effect=release.wait)
    now = dt_util.utcnow()
    for number, temperature in enumerate((22.0, 22.5, 23.0), start=1):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: temperature})
        async_fire_time_changed(hass, now + timedelta(seconds=21 * number))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert coordinator.update_method.await_count == 1

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.update_method.await_count == 2


async def test_restored_values_do_not_confirm_a_water_heater_write(setup):
    """Only a value reported by the boiler confirms a hot water command."""
    entity, device, coordinator, _ = setup
    coordinator._pending_water_heater_writes["temperature"] = Mock(
        value=55.0, after_update_sequence=0, retries=0
    )
    coordinator._water_heater_readback = Mock(return_value=55.0)

    async def poll():
        device.data = items()
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})

    coordinator.update_method = poll
    await coordinator.async_refresh()
    assert "temperature" in coordinator._pending_water_heater_writes
