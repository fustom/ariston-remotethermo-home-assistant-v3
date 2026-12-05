"""The Ariston integration."""

from __future__ import annotations

from functools import partial
import logging
import time

import voluptuous as vol

from ariston import Ariston, DeviceAttribute, SystemType
from ariston.ariston_api import ConnectionException
from ariston.const import ARISTON_API_URL, ARISTON_USER_AGENT
from ariston.galevo_device import AristonGalevoDevice
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_DEVICE_ID,
    CONF_DEVICE,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util.unit_system import METRIC_SYSTEM

from .const import (
    API_URL_SETTING,
    API_USER_AGENT,
    BUS_ERRORS_COORDINATOR,
    BUS_ERRORS_SCAN_INTERVAL,
    COORDINATOR,
    DEFAULT_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
    DEFAULT_ENERGY_SCAN_INTERVAL_MINUTES,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    ENERGY_COORDINATOR,
    ENERGY_SCAN_INTERVAL,
    METERING_COORDINATOR,
    RATED_POWER_W,
)
from .coordinator import (
    DeviceDataUpdateCoordinator,
    pad_block_delay,
    rate_limit_retry_after,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.WATER_HEATER,
]

SERVICE_SET_ITEM_BY_ID = "set_item_by_id"
ATTR_ITEM_ID = "item_id"
ATTR_ZONE = "zone"
ATTR_VALUE = "value"

SET_ITEM_BY_ID_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_ITEM_ID): cv.string,
        vol.Required(ATTR_ZONE): vol.All(cv.positive_int, vol.Range(min=1)),
        vol.Required(ATTR_VALUE): vol.Coerce(float),
    }
)


# Keep the setup block owner, deadline and cooldown across failed setup attempts.
RATE_LIMIT_UNTIL = f"{DOMAIN}_rate_limit_until"
RATE_LIMIT_FALLBACK_SECONDS = 60
RATE_LIMIT_MAX_BACKOFF_SECONDS = 900


def _rate_limited(retry_after: float | None) -> ConfigEntryNotReady:
    """Build the ConfigEntryNotReady for an Ariston 429 block."""
    not_ready = ConfigEntryNotReady("Ariston cloud is rate limiting requests (HTTP 429)")
    # Set as an attribute: the retry_after keyword only exists on Home
    # Assistant 2026.11+, older versions ignore the attribute.
    not_ready.retry_after = pad_block_delay(retry_after) if retry_after else None
    return not_ready


def _reported_delay(error: BaseException) -> float | None:
    """Return the first retry_after set on error or its cause chain.

    Home Assistant 2026.11+ copies the coordinator's retry_after onto the
    ConfigEntryNotReady of a failed first refresh; 2026.10 leaves it on the
    UpdateFailed cause only.
    """
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if (retry_after := getattr(error, "retry_after", None)) is not None:
            return retry_after
        error = error.__cause__
    return None


def _block_owner(entry: ConfigEntry) -> tuple[str, str]:
    """Return the account and API URL a remembered block belongs to.

    Reauthentication can change either one while keeping the entry ID; a block
    on the old account or endpoint must not hold back the new one.
    """
    return (
        entry.data.get(CONF_USERNAME, ""),
        entry.data.get(API_URL_SETTING, ARISTON_API_URL),
    )


def _remember_block(
    hass: HomeAssistant,
    entry: ConfigEntry,
    owner: tuple[str, str],
    retry_after: float,
) -> float:
    """Save the setup cooldown and return the time to wait in seconds.

    owner is the account and API URL the blocked requests were sent with,
    captured before sending them: the entry may have changed since.
    """
    blocks = hass.data.setdefault(RATE_LIMIT_UNTIL, {})
    if (block := blocks.get(entry.entry_id)) is not None:
        previous_owner, _, previous_cooldown = block
        if previous_owner == owner:
            retry_after = max(
                retry_after, min(2 * previous_cooldown, RATE_LIMIT_MAX_BACKOFF_SECONDS)
            )

    cooldown = retry_after or RATE_LIMIT_FALLBACK_SECONDS
    blocks[entry.entry_id] = (owner, time.time() + cooldown, cooldown)
    return cooldown


def _remaining_block(hass: HomeAssistant, entry: ConfigEntry) -> float:
    """Return seconds left on a remembered block for this entry's account."""
    blocks = hass.data.get(RATE_LIMIT_UNTIL, {})
    if (block := blocks.get(entry.entry_id)) is None:
        return 0.0
    owner, blocked_until, _ = block
    if owner != _block_owner(entry):
        del blocks[entry.entry_id]  # account or API URL changed
        return 0.0
    return blocked_until - time.time()


async def _async_update_metering(device: AristonGalevoDevice) -> None:
    """Update the metering data; report web app errors as failed updates."""
    try:
        await device.async_update_metering()
    except ConnectionException as error:
        if rate_limit_retry_after(error) is not None:
            raise  # The coordinator reports the block and its delay.
        raise UpdateFailed(f"Ariston web app metering failed: {error}") from error


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Ariston from a config entry."""
    # Home Assistant also retries setup when it finishes starting, whatever
    # retry_after said: do not contact Ariston while a known block lasts.
    if (remaining := _remaining_block(hass, entry)) > 0:
        raise _rate_limited(remaining)

    # The account and API URL this attempt uses, for any block it runs into.
    owner = _block_owner(entry)
    ariston = Ariston()
    try:
        api_url_setting = entry.data.get(API_URL_SETTING, ARISTON_API_URL)

        api_user_agent = entry.data.get(API_USER_AGENT, ARISTON_USER_AGENT)

        reponse = await ariston.async_connect(
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            api_url_setting,
            api_user_agent,
        )
        if not reponse:
            _LOGGER.error(
                "Failed to connect to Ariston with device: %s",
                entry.data[CONF_DEVICE].get(DeviceAttribute.NAME),
            )
            raise ConfigEntryAuthFailed

        device = await ariston.async_hello(
            entry.data[CONF_DEVICE].get(DeviceAttribute.GW),
            hass.config.units is METRIC_SYSTEM,
        )
        if device is None:
            return False

        await device.async_get_features()

        scan_interval_seconds = entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_SECONDS
        )
        coordinator = DeviceDataUpdateCoordinator(
            hass,
            device,
            scan_interval_seconds,
            COORDINATOR,
            device.async_update_state,
            config_entry=entry,
        )

        hass.data.setdefault(DOMAIN, {}).setdefault(
            entry.unique_id, {COORDINATOR: {}, ENERGY_COORDINATOR: {}}
        )
        coordinator.rated_power_w = entry.options.get(RATED_POWER_W)
        hass.data[DOMAIN][entry.unique_id][COORDINATOR] = coordinator

        await coordinator.async_config_entry_first_refresh()

        bus_errors_scan_interval_seconds = entry.options.get(
            BUS_ERRORS_SCAN_INTERVAL, DEFAULT_BUS_ERRORS_SCAN_INTERVAL_SECONDS
        )
        bus_errors_coordinator = DeviceDataUpdateCoordinator(
            hass,
            device,
            bus_errors_scan_interval_seconds,
            BUS_ERRORS_COORDINATOR,
            device.async_get_bus_errors,
            config_entry=entry,
        )
        hass.data[DOMAIN][entry.unique_id][BUS_ERRORS_COORDINATOR] = (
            bus_errors_coordinator
        )
        await bus_errors_coordinator.async_refresh()

        if device.has_metering:
            energy_interval_minutes = entry.options.get(
                ENERGY_SCAN_INTERVAL, DEFAULT_ENERGY_SCAN_INTERVAL_MINUTES
            )
            energy_coordinator = DeviceDataUpdateCoordinator(
                hass,
                device,
                energy_interval_minutes * 60,
                ENERGY_COORDINATOR,
                device.async_update_energy,
                config_entry=entry,
            )
            hass.data[DOMAIN][entry.unique_id][ENERGY_COORDINATOR] = energy_coordinator
            await energy_coordinator.async_refresh()

            # Energy produced comes from the Ariston NET web app, whose fixed
            # address only matches the default API URL. Hybrids (no hpmpSys) are
            # left out: their heat produced may include the boiler's.
            if (
                device.system_type == SystemType.GALEVO
                and device.hpmp_sys
                and api_url_setting == ARISTON_API_URL
            ):
                metering_coordinator = DeviceDataUpdateCoordinator(
                    hass,
                    device,
                    energy_interval_minutes * 60,
                    METERING_COORDINATOR,
                    partial(_async_update_metering, device),
                    config_entry=entry,
                )
                hass.data[DOMAIN][entry.unique_id][METERING_COORDINATOR] = (
                    metering_coordinator
                )
                # Setup does not wait for the web app login.
                entry.async_create_background_task(
                    hass,
                    metering_coordinator.async_refresh(),
                    f"{DOMAIN} metering refresh",
                )

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

        entry.async_on_unload(entry.add_update_listener(update_listener))

        if device.system_type == SystemType.GALEVO:

            async def async_set_item_by_id_service(service_call):
                """Create a vacation on the target device."""
                device_id = service_call.data.get(ATTR_DEVICE_ID)
                item_id = service_call.data.get(ATTR_ITEM_ID)
                zone = service_call.data.get(ATTR_ZONE)
                value = service_call.data.get(ATTR_VALUE)

                device_registry = dr.async_get(hass)
                device = device_registry.devices[device_id]

                entry = hass.config_entries.async_get_entry(
                    next(iter(device.config_entries))
                )
                coordinator: DeviceDataUpdateCoordinator = hass.data[DOMAIN][
                    entry.unique_id
                ][COORDINATOR]
                await coordinator.device.async_set_item_by_id(item_id, value, zone)

            hass.services.async_register(
                DOMAIN,
                SERVICE_SET_ITEM_BY_ID,
                async_set_item_by_id_service,
                schema=SET_ITEM_BY_ID_SCHEMA,
            )
    except ConfigEntryAuthFailed:
        raise
    except ConfigEntryNotReady as error:
        # A 429 on the first refresh: remember the block, taking its delay
        # from the coordinator or, failing that, from the client's deadline.
        api = getattr(ariston, "api", None)
        if (retry_after := rate_limit_retry_after(error, api)) is not None:
            reported_delay = _reported_delay(error)
            retry_after = retry_after or reported_delay or 0.0
            cooldown = _remember_block(hass, entry, owner, retry_after)
            # The coordinator already pads its reported delay.
            error.retry_after = (
                reported_delay
                if reported_delay and cooldown == retry_after
                else pad_block_delay(cooldown)
            )
        raise
    except Exception as error:
        api = getattr(ariston, "api", None)
        if (retry_after := rate_limit_retry_after(error, api)) is not None:
            # Expected while the cloud blocks the account: no traceback, and
            # let the setup retry wait out the block window.
            cooldown = _remember_block(hass, entry, owner, retry_after)
            raise _rate_limited(cooldown) from error
        _LOGGER.exception("")
        raise ConfigEntryNotReady from error

    hass.data.get(RATE_LIMIT_UNTIL, {}).pop(entry.entry_id, None)
    return True


async def update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update listener."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        hass.data[DOMAIN].pop(entry.unique_id)

    return unload_ok
