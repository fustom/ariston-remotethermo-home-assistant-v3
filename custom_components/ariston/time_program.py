"""Service that overrides a zone's weekly heating program for a while."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol

from ariston.const import (
    ARISTON_DATA_ITEMS,
    ARISTON_REMOTE,
    PropertyType,
    ThermostatProperties,
)
from ariston.galevo_device import AristonGalevoDevice
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.util import dt as dt_util

from .const import COORDINATOR, DOMAIN

SERVICE_OVERRIDE = "set_override"

OVERRIDE_ROUNDING_MINUTES = 15
OVERRIDE_LIMIT = timedelta(days=2)

OVERRIDE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required("zone"): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Required("temperature"): vol.All(vol.Coerce(float), vol.Range(min=5, max=30)),
        vol.Required("until"): cv.datetime,
    }
)


def _coordinator(hass: HomeAssistant, device_id: str):
    device = dr.async_get(hass).async_get(device_id)
    for entry_id in device.config_entries if device else ():
        entry = hass.config_entries.async_get_entry(entry_id)
        coordinators = hass.data.get(DOMAIN, {}).get(entry.unique_id) if entry else None
        if entry and entry.domain == DOMAIN and coordinators:
            coordinator = coordinators[COORDINATOR]
            if isinstance(coordinator.device, AristonGalevoDevice):
                return coordinator
    raise ServiceValidationError("Ariston is not connected")


def _zone_item(device: AristonGalevoDevice, item_id: str, zone: int) -> dict | None:
    return next(
        (
            item
            for item in (device.data or {}).get("items", [])
            if item.get("id") == item_id and item.get(PropertyType.ZONE) == zone
        ),
        None,
    )


async def async_set_override(
    device: AristonGalevoDevice, zone: int, temperature: float, until: datetime
) -> None:
    """Keep a temperature until a time, then let the program resume.

    In Time program the target comes from the program, so writing the comfort
    temperature doesn't move it. The cloud silently ignores an override without
    expiresOn, which is the plant's local time.
    """
    until = dt_util.as_local(until)
    expires_on = until.replace(
        minute=until.minute - until.minute % OVERRIDE_ROUNDING_MINUTES,
        second=0,
        microsecond=0,
    ).strftime("%Y-%m-%dT%H:%M:%S")
    override = _zone_item(device, ThermostatProperties.ZONE_DEROGA, zone) or {}
    api = device.api
    # The client's async_set_property can't send expiresOn.
    await api._async_post(
        f"{api._AristonAPI__api_url}{ARISTON_REMOTE}/{ARISTON_DATA_ITEMS}/"
        f"{device.gateway}/set?umsys={device.umsys}",
        {
            "items": [
                {
                    "id": ThermostatProperties.ZONE_DEROGA.value,
                    "prevValue": override.get(PropertyType.VALUE),
                    "value": temperature,
                    "zone": zone,
                    PropertyType.EXPIRES_ON: expires_on,
                }
            ],
            "features": device.features,
        },
    )
    # A poll can replace the cached items while the request is running.
    if (item := _zone_item(device, ThermostatProperties.ZONE_DEROGA, zone)) is not None:
        item[PropertyType.VALUE] = temperature
        item[PropertyType.EXPIRES_ON] = expires_on
    if (
        item := _zone_item(device, ThermostatProperties.ZONE_DESIRED_TEMP, zone)
    ) is not None:
        item[PropertyType.VALUE] = temperature


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the service once, whatever the number of boilers."""
    if hass.services.has_service(DOMAIN, SERVICE_OVERRIDE):
        return

    async def async_override(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data[ATTR_DEVICE_ID])
        device, zone = coordinator.device, call.data["zone"]
        until = dt_util.as_local(call.data["until"])
        ahead = until - dt_util.now()
        if not timedelta(minutes=OVERRIDE_ROUNDING_MINUTES) <= ahead <= OVERRIDE_LIMIT:
            raise ServiceValidationError("Choose an end within the next two days")
        if not device.is_zone_in_time_program_mode(zone):
            raise ServiceValidationError("This zone isn't following its program")
        await async_set_override(device, zone, call.data["temperature"], until)
        coordinator.async_update_listeners()
        coordinator.async_schedule_refresh_after_set()

    hass.services.async_register(
        DOMAIN, SERVICE_OVERRIDE, async_override, OVERRIDE_SCHEMA
    )
