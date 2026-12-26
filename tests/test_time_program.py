"""Tests for the service that overrides a weekly heating program."""

from unittest.mock import AsyncMock, Mock

import pytest

from ariston.ariston_api import AristonAPI
from ariston.galevo_device import AristonGalevoDevice
from homeassistant.exceptions import ServiceValidationError

from custom_components.ariston import time_program


@pytest.fixture
def cloud(hass, monkeypatch):
    """Register the service over a fake cloud."""
    api = AristonAPI("user", "pass", "https://cloud/api/v2/", "test")
    api._async_post = AsyncMock()
    device = AristonGalevoDevice(api, {"gw": "GW", "name": "Boiler", "sys": 3, "zones": []})
    device.data = {
        "items": [
            {"id": "ZoneDeroga", "zone": 1, "value": 22.0, "expiresOn": "2026-12-26T20:45:00"},
            {"id": "ZoneMode", "zone": 1, "value": 3},
            {"id": "ZoneDesiredTemp", "zone": 1, "value": 21.5},
        ]
    }
    api.coordinator = Mock(device=device)
    monkeypatch.setattr(time_program, "_coordinator", lambda *_: api.coordinator)
    time_program.async_register(hass)
    return api


async def test_override_until_a_chosen_time(hass, cloud, freezer):
    """The end time goes out in local time and shows at once."""
    await hass.config.async_set_time_zone("Europe/Rome")
    freezer.move_to("2026-12-26 21:50:00+00:00")
    data = {"device_id": "x", "zone": 1, "temperature": 19.5}
    await hass.services.async_call(
        "ariston", "set_override", {**data, "until": "2026-12-27T06:40:00"}, blocking=True
    )
    item = cloud._async_post.await_args.args[1]["items"][0]
    assert (item["value"], item["prevValue"]) == (19.5, 22.0)
    assert item["expiresOn"] == "2026-12-27T06:30:00"
    cloud.coordinator.async_schedule_refresh_after_set.assert_called_once()
    assert cloud.coordinator.device.data["items"][0]["value"] == 19.5

    for until in ("2026-12-26T22:00:00", "2027-01-10T06:30:00"):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "ariston", "set_override", {**data, "until": until}, blocking=True
            )
    cloud.coordinator.device.data["items"][1]["value"] = 2
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "ariston", "set_override", {**data, "until": "2026-12-27T06:40:00"}, blocking=True
        )
    assert cloud._async_post.await_count == 1
