"""Coordinator class for Ariston module."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
import math
import time
from typing import Any, Literal

from ariston.ariston_api import ConnectionException
from ariston.base_device import AristonBaseDevice
from ariston.const import DeviceProperties, EvoDeviceProperties, SystemType
from ariston.lux_device import AristonLuxDevice
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Home Assistant schedules a coordinator's next refresh from the loop time
# truncated to whole seconds, so a timer can fire up to a second early. Pad
# every delay reported for a block so the retry lands after the block ends,
# instead of being skipped by the client and pushed back a full interval.
RATE_LIMIT_MARGIN_SECONDS = 2

# Wait before reading back a write, so several quick changes share one poll.
REFRESH_AFTER_SET_SECONDS = 20

_WaterHeaterSetting = Literal["temperature", "operation_mode"]
_WATER_HEATER_WRITE_ATTRIBUTES: dict[_WaterHeaterSetting, tuple[str, str]] = {
    "temperature": (
        "water_heater_target_temperature",
        "async_set_water_heater_temperature",
    ),
    "operation_mode": (
        "water_heater_current_mode_text",
        "async_set_water_heater_operation_mode",
    ),
}
_GALEVO_DHW_SETTINGS: dict[str, _WaterHeaterSetting] = {
    DeviceProperties.DHW_TEMP: "temperature",
    DeviceProperties.DHW_MODE: "operation_mode",
}
_WATER_HEATER_WRITE_MAX_RETRIES = 3


@dataclass
class _PendingWaterHeaterWrite:
    """A command that needs confirmation from a later poll."""

    value: float | str
    after_update_sequence: int
    retries: int = 0


def pad_block_delay(retry_after: float) -> float:
    """Return retry_after rounded up, plus a margin for timer rounding."""
    return math.ceil(retry_after) + RATE_LIMIT_MARGIN_SECONDS


def _find_rate_limit(error: BaseException | None) -> ConnectionException | None:
    """Return the Ariston 429 in error or its cause chain, if any.

    The client wraps a 429 raised during login in an empty
    ConnectionException, so the status is only on error.__cause__.
    """
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ConnectionException) and error.args[:1] == (429,):
            return error
        error = error.__cause__
    return None


def rate_limit_retry_after(error: BaseException, api: Any = None) -> float | None:
    """Return seconds to wait if error is an Ariston 429, else None.

    The delay comes from a retry_after attribute on the exception when the
    client provides one, otherwise from the client's own block deadline
    (AristonAPI._blocked_until), which it sets from the block duration in
    the 429 body. 0 means rate limited with no known duration.
    """
    if (rate_limit := _find_rate_limit(error)) is None:
        return None
    if (retry_after := getattr(rate_limit, "retry_after", None)) is not None:
        return max(0.0, float(retry_after))
    blocked_until = getattr(api, "_blocked_until", None)
    if isinstance(blocked_until, (int, float)):
        return max(0.0, blocked_until - time.time())
    return 0.0


class DeviceDataUpdateCoordinator(DataUpdateCoordinator):
    """Manages polling for state changes from the device."""

    def __init__(
        self,
        hass: HomeAssistant,
        device: AristonBaseDevice,
        scan_interval_seconds: int,
        coordinator_name: str,
        async_update_state: Callable,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize the data update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}-{device.name}-{coordinator_name}",
            update_interval=timedelta(seconds=scan_interval_seconds),
            update_method=async_update_state,
        )

        self.device = device
        self.rated_power_w: int | None = None
        self.update_sequence = 0  # Increment before each poll starts.
        self._write_count = 0
        self._polled_write_count = 0  # Writes made before the last poll started.
        self._cancel_refresh_after_set: CALLBACK_TYPE | None = None
        self._reading_back = False
        self._in_first_refresh = False
        self._water_heater_write_lock = asyncio.Lock()
        self._pending_water_heater_writes: dict[
            _WaterHeaterSetting, _PendingWaterHeaterWrite
        ] = {}

    @callback
    def async_schedule_refresh_after_set(self) -> None:
        """Poll in the background shortly after the last write."""
        self._write_count += 1
        if self._cancel_refresh_after_set is not None:
            self._cancel_refresh_after_set()
        self._cancel_refresh_after_set = async_call_later(
            self.hass, REFRESH_AFTER_SET_SECONDS, self._async_refresh_after_set
        )

    async def _async_refresh_after_set(self, _now: Any) -> None:
        """Read back the values that were written."""
        self._cancel_refresh_after_set = None
        if self._reading_back:
            return  # The running read-back polls once more for this write.
        self._reading_back = True
        try:
            await self.async_refresh()
            while (
                self._polled_write_count != self._write_count
                and self._cancel_refresh_after_set is None
                and not self._shutdown_requested
            ):
                await self.async_refresh()
        finally:
            self._reading_back = False

    async def async_shutdown(self) -> None:
        """Cancel the read-back when the config entry unloads."""
        if self._cancel_refresh_after_set is not None:
            self._cancel_refresh_after_set()
            self._cancel_refresh_after_set = None
        await super().async_shutdown()

    async def async_set_water_heater_value(
        self, setting: _WaterHeaterSetting, value: float | str
    ) -> None:
        """Send a command and verify it after a later poll."""
        _, setter = _WATER_HEATER_WRITE_ATTRIBUTES[setting]
        async with self._water_heater_write_lock:
            self._pending_water_heater_writes.pop(setting, None)
            await getattr(self.device, setter)(value)
            self._pending_water_heater_writes[setting] = _PendingWaterHeaterWrite(
                value, self.update_sequence
            )

    async def async_set_water_heater_reduced_temperature(self, value: float) -> None:
        """Set Nuos Split reduced temperature in the same order as comfort writes."""
        async with self._water_heater_write_lock:
            await self.device.async_set_water_heater_reduced_temperature(value)
            if pending := self._pending_water_heater_writes.get("temperature"):
                # This command also writes the comfort value.
                pending.after_update_sequence = self.update_sequence

    async def async_set_item_by_id(self, item_id: str, value: float, zone: int) -> None:
        """Apply a GALEVO service write in order with any matching DHW commands."""
        if zone == 0 and (setting := _GALEVO_DHW_SETTINGS.get(item_id)) is not None:
            async with self._water_heater_write_lock:
                self._pending_water_heater_writes.pop(setting, None)
                await self.device.async_set_item_by_id(item_id, value, zone)
            return
        await self.device.async_set_item_by_id(item_id, value, zone)

    async def async_config_entry_first_refresh(self) -> None:
        """First refresh during setup; marks it for the 429 delay rule."""
        self._in_first_refresh = True
        try:
            await super().async_config_entry_first_refresh()
        finally:
            self._in_first_refresh = False

    async def _async_update_data(self) -> Any:
        """Report Ariston rate limits and HTTP server errors as failed updates."""
        self.update_sequence += 1
        poll_sequence = self.update_sequence
        write_count = self._polled_write_count = self._write_count
        previous_data = getattr(self.device, "data", None)
        try:
            data = await super()._async_update_data()
        except ConnectionException as error:
            retry_after = rate_limit_retry_after(error, getattr(self.device, "api", None))
            if retry_after is not None:
                raise self._rate_limit_failure(retry_after) from error
            match error.args:
                case (int(status),) if 500 <= status < 600:
                    raise UpdateFailed(
                        f"Ariston cloud returned HTTP {status}",
                        retry_after=self._setup_retry_delay(),
                    ) from error
            raise
        except TimeoutError as error:
            if (delay := self._setup_retry_delay()) is None:
                raise
            raise UpdateFailed("Ariston cloud timed out", retry_after=delay) from error

        if self._write_count != write_count and previous_data:
            # The poll may have read values from before the write. Writes update
            # the previous data in place, so keep it until the scheduled poll,
            # which also verifies any water heater command.
            self.device.data = previous_data
            return data

        await self._async_verify_water_heater_writes(poll_sequence)
        return data

    async def _async_verify_water_heater_writes(self, poll_sequence: int) -> None:
        """Verify and retry commands with a fresh readback."""
        pending_writes = self._pending_water_heater_writes
        if not pending_writes or self._water_heater_write_lock.locked():
            return

        # A retry and an initial write must finish in the order they were sent.
        async with self._water_heater_write_lock:
            for setting, pending in list(pending_writes.items()):
                # Setters can change the cache while an earlier poll is running.
                if poll_sequence <= pending.after_update_sequence:
                    continue
                actual = self._water_heater_readback(setting)
                if actual is None:
                    continue
                if self._water_heater_write_matches(actual, pending.value):
                    del pending_writes[setting]
                    continue
                if pending.retries >= _WATER_HEATER_WRITE_MAX_RETRIES:
                    _LOGGER.warning(
                        "Water heater %s verification gave up after %s retries "
                        "(reported %s, expected %s)",
                        setting,
                        pending.retries,
                        actual,
                        pending.value,
                    )
                    del pending_writes[setting]
                    continue

                _, setter = _WATER_HEATER_WRITE_ATTRIBUTES[setting]
                pending.retries += 1
                try:
                    await getattr(self.device, setter)(pending.value)
                except Exception as error:
                    retry_after = rate_limit_retry_after(
                        error, getattr(self.device, "api", None)
                    )
                    if retry_after is not None:
                        raise self._rate_limit_failure(retry_after) from None
                    _LOGGER.warning(
                        "Water heater %s retry failed (%s)",
                        setting,
                        type(error).__name__,
                    )
                finally:
                    pending.after_update_sequence = self.update_sequence

    def _water_heater_readback(
        self, setting: _WaterHeaterSetting
    ) -> float | str | None:
        """Read the value that the setter changes, if the poll reported it."""
        if setting == "temperature" and isinstance(self.device, AristonLuxDevice):
            # The displayed target is the maximum in BOOST mode.
            actual = self.device.data.get(EvoDeviceProperties.REQ_TEMP)
        else:
            reader, _ = _WATER_HEATER_WRITE_ATTRIBUTES[setting]
            try:
                actual = getattr(self.device, reader, None)
            except (LookupError, TypeError):
                # A partial response can omit the data needed by the getter.
                return None

        if setting == "operation_mode":
            return actual if isinstance(actual, str) and actual != "UNKNOWN" else None
        if isinstance(actual, (int, float)) and math.isfinite(actual):
            return actual
        return None

    def _water_heater_write_matches(
        self, actual: float | str, expected: float | str
    ) -> bool:
        """Compare mode names exactly and allow device temperature rounding."""
        if isinstance(expected, str) or isinstance(actual, str):
            return actual == expected

        step = getattr(self.device, "water_heater_temperature_step", None)
        if not isinstance(step, (int, float)) or not 0 < step < math.inf:
            decimals = getattr(self.device, "water_heater_temperature_decimals", None)
            step = 10.0**-decimals if isinstance(decimals, int) and decimals >= 0 else 0
        # Allow for floating point error at the half-step boundary.
        return math.isclose(actual, expected, rel_tol=0, abs_tol=step / 2 + 1e-9)

    def _setup_retry_delay(self) -> float | None:
        """Wait a full scan interval before a boiler's setup runs again.

        Home Assistant would otherwise retry setup within seconds, and frequent
        reads keep a struggling GALEVO gateway from recovering. Later polls
        already wait for the scan interval.
        """
        if (
            self._in_first_refresh
            and self.update_interval
            and getattr(self.device, "system_type", None) == SystemType.GALEVO
        ):
            return self.update_interval.total_seconds()
        return None

    def _rate_limit_failure(self, retry_after: float) -> UpdateFailed:
        """Report a rate limit and ask Home Assistant to defer the next poll."""
        return UpdateFailed(
            "Ariston cloud is rate limiting requests (HTTP 429)",
            retry_after=self._rate_limit_delay(retry_after),
        )

    def _rate_limit_delay(self, retry_after: float) -> float | None:
        """Return the retry_after to report for a 429, or None for the default.

        On the config entry's first refresh, Home Assistant would otherwise
        retry setup after its own short back-off, so any known delay is passed
        on. Every other refresh (later polls, and the optional bus-error and
        energy refreshes during setup) only ever slows down: a block whose
        padded delay (see pad_block_delay) is not longer than the scan interval
        keeps the normal schedule.
        """
        if not retry_after:
            return None
        delay = pad_block_delay(retry_after)
        if self._in_first_refresh:
            return delay
        # Compare the padded delay: a block as long as the interval would
        # otherwise leave the retry to the normal timer, which can fire early.
        interval = self.update_interval.total_seconds() if self.update_interval else 0
        return delay if delay > interval else None
