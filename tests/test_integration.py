"""Tests for config-entry setup, services, and unload handling."""

import asyncio
from datetime import timedelta
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol

from ariston import DeviceAttribute
from ariston.ariston_api import AristonAPI, ConnectionException
from ariston.const import (
    ARISTON_API_URL,
    ARISTON_USER_AGENT,
    ConsumptionTimeInterval,
    ConsumptionType,
    DeviceFeatures,
    DeviceProperties,
    LuxPlantMode,
    LydosDeviceProperties,
    LydosPlantMode,
    MeteringPeriod,
    MeteringSeries,
    MeteringTab,
    PlantMode,
    PropertyType,
    SystemType,
    ThermostatProperties,
    VelisDeviceAttribute,
    WheType,
    ZoneAttribute,
    ZoneMode,
)
from ariston.galevo_device import AristonGalevoDevice
from ariston.lydos_device import AristonLydosDevice
from ariston.lydos_hybrid_device import AristonLydosHybridDevice
from homeassistant.components.climate.const import ATTR_CURRENT_TEMPERATURE
from homeassistant.components.sensor import (
    ATTR_LAST_RESET,
    ATTR_STATE_CLASS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_DEVICE_ID,
    ATTR_TEMPERATURE,
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_DEVICE,
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfEnergy,
    UnitOfTemperature,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.ariston import (
    ATTR_ITEM_ID,
    ATTR_VALUE,
    ATTR_ZONE,
    DOMAIN,
    SERVICE_SET_ITEM_BY_ID,
    SET_ITEM_BY_ID_SCHEMA,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.ariston.const import (
    API_URL_SETTING,
    ARISTON_SENSOR_TYPES,
    ARISTON_WATER_HEATER_TYPES,
    BUS_ERRORS_COORDINATOR,
    BUS_ERRORS_SCAN_INTERVAL,
    COORDINATOR,
    DEFAULT_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    ENERGY_COORDINATOR,
    ENERGY_SCAN_INTERVAL,
    METERING_COORDINATOR,
)
from custom_components.ariston.sensor import AristonSensor
from custom_components.ariston.water_heater import AristonWaterHeater


def _entry(**options):
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="gateway-1",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE: {
                DeviceAttribute.GW: "gateway-1",
                DeviceAttribute.NAME: "Test boiler",
            },
        },
        options=options,
    )


def _mock_client(monkeypatch, client):
    monkeypatch.setattr(
        "custom_components.ariston.Ariston", MagicMock(return_value=client)
    )


def _mock_device(*, has_metering=False, system_type=SystemType.BSB, hpmp_sys=False):
    return SimpleNamespace(
        name="Test boiler",
        gateway="gateway-1",
        has_metering=has_metering,
        system_type=system_type,
        hpmp_sys=hpmp_sys,
        async_get_features=AsyncMock(),
        async_update_state=AsyncMock(),
        async_get_bus_errors=AsyncMock(),
        async_update_energy=AsyncMock(),
        async_update_metering=AsyncMock(),
        async_set_item_by_id=AsyncMock(),
        async_set_holiday=AsyncMock(),
    )


async def test_setup_creates_coordinators_and_unload_removes_entry_data(
    hass, monkeypatch
):
    device = _mock_device(has_metering=True, system_type=SystemType.GALEVO)
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=device)
    _mock_client(monkeypatch, client)
    forward_platforms = AsyncMock()
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", forward_platforms
    )
    entry = _entry(
        **{
            "scan_interval": 120,
            ENERGY_SCAN_INTERVAL: 30,
            BUS_ERRORS_SCAN_INTERVAL: 900,
        }
    )
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    assert await async_setup_entry(hass, entry)

    coordinators = hass.data[DOMAIN][entry.unique_id]
    assert set(coordinators) == {COORDINATOR, BUS_ERRORS_COORDINATOR, ENERGY_COORDINATOR}
    assert coordinators[COORDINATOR].update_interval.total_seconds() == 120
    assert coordinators[BUS_ERRORS_COORDINATOR].update_interval.total_seconds() == 900
    assert coordinators[ENERGY_COORDINATOR].update_interval.total_seconds() == 1800
    client.async_connect.assert_awaited_once_with(
        "user@example.com", "secret", ARISTON_API_URL, ARISTON_USER_AGENT
    )
    client.async_hello.assert_awaited_once_with(
        "gateway-1", hass.config.units is METRIC_SYSTEM
    )
    device.async_get_features.assert_awaited_once()
    device.async_update_state.assert_awaited_once()
    device.async_get_bus_errors.assert_awaited_once()
    device.async_update_energy.assert_awaited_once()
    forward_platforms.assert_awaited_once()
    assert hass.services.has_service(DOMAIN, SERVICE_SET_ITEM_BY_ID)

    registered_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "serial-1")},
        name="Test boiler",
    )
    await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_ITEM_BY_ID,
        {
            ATTR_DEVICE_ID: registered_device.id,
            ATTR_ITEM_ID: "comfort_temp",
            ATTR_ZONE: 1,
            ATTR_VALUE: 20,
        },
        blocking=True,
    )
    device.async_set_item_by_id.assert_awaited_once_with(
        "comfort_temp", 20.0, 1
    )

    unload_platforms = AsyncMock(return_value=True)
    monkeypatch.setattr(
        hass.config_entries, "async_unload_platforms", unload_platforms
    )
    assert await async_unload_entry(hass, entry)
    assert entry.unique_id not in hass.data[DOMAIN]


async def test_setup_continues_when_bus_errors_first_refresh_fails(
    hass, monkeypatch
):
    device = _mock_device()
    device.bus_errors = []
    device.async_get_bus_errors = AsyncMock(
        side_effect=[ConnectionException(500), None]
    )
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=device)
    _mock_client(monkeypatch, client)
    forward_platforms = AsyncMock()
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", forward_platforms
    )
    entry = _entry()
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    assert await async_setup_entry(hass, entry)

    coordinators = hass.data[DOMAIN][entry.unique_id]
    assert coordinators[COORDINATOR].last_update_success
    bus_errors_coordinator = coordinators[BUS_ERRORS_COORDINATOR]
    assert not bus_errors_coordinator.last_update_success
    forward_platforms.assert_awaited_once()

    description = next(
        description
        for description in ARISTON_SENSOR_TYPES
        if description.coordinator == BUS_ERRORS_COORDINATOR
    )
    sensor = AristonSensor(bus_errors_coordinator, description)
    assert not sensor.available

    device.bus_errors = [{"code": "E1"}]
    await bus_errors_coordinator.async_refresh()

    assert sensor.available
    assert sensor.native_value == 1


def _mock_lydos(hass, monkeypatch, *, whe_type=WheType.LydosHybrid, **options):
    entry = _entry(**options)
    if whe_type is WheType.LydosHybrid:
        device_class = AristonLydosHybridDevice
        mode = LydosPlantMode.GREEN
    else:
        device_class = AristonLydosDevice
        mode = LuxPlantMode.MANUAL
    api = MagicMock(spec=AristonAPI)
    api.async_get_features_for_device.return_value = {}
    api.async_get_velis_plant_settings.return_value = {}
    api.async_get_velis_plant_data.return_value = {
        LydosDeviceProperties.MODE: mode.value,
        LydosDeviceProperties.ON: True,
        LydosDeviceProperties.TEMP: 48,
        LydosDeviceProperties.REQ_TEMP: 55,
    }
    api.async_get_bus_errors.return_value = []
    device = device_class(
        api,
        {
            **entry.data[CONF_DEVICE],
            DeviceAttribute.SYS: SystemType.VELIS.value,
            DeviceAttribute.SN: "lydos-1",
            VelisDeviceAttribute.WHE_TYPE: whe_type.value,
        },
    )
    _mock_client(
        monkeypatch,
        SimpleNamespace(
            async_connect=AsyncMock(return_value=True),
            async_hello=AsyncMock(return_value=device),
        ),
    )
    entry.add_to_hass(hass)
    return entry, api


@pytest.mark.parametrize("whe_type", [WheType.LydosHybrid, WheType.Lydos])
async def test_lydos_current_temperature_sensor(
    hass, enable_custom_integrations, monkeypatch, whe_type
):
    entry, _ = _mock_lydos(hass, monkeypatch, whe_type=whe_type)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    sensor = hass.states.get("sensor.test_boiler_ariston_current_temperature")
    assert sensor is not None
    assert sensor.state == "48"
    assert sensor.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TEMPERATURE
    assert sensor.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    assert sensor.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS


@pytest.mark.parametrize(
    "fail_at_startup", [True, False], ids=["startup", "polling"]
)
async def test_lydos_energy_http_500_does_not_interrupt_water_heater(
    hass, enable_custom_integrations, monkeypatch, fail_at_startup
):
    """Load the real platforms and recover energy data after a cloud failure."""
    entry, api = _mock_lydos(hass, monkeypatch, **{ENERGY_SCAN_INTERVAL: 1})
    api.async_get_features_for_device.return_value = {
        DeviceFeatures.HAS_METERING: True
    }
    consumption = [
        {
            "k": ConsumptionType.DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY.value,
            "p": ConsumptionTimeInterval.LAST_DAY.value,
            "v": [0.5, 1.25],
        }
    ]
    # Fewer than 24 hourly buckets: the daily sensor sums the whole series.
    expected = "1.75"
    energy_failure = ConnectionException(500)
    api.async_get_consumptions_sequences.side_effect = (
        [energy_failure, consumption]
        if fail_at_startup
        else [consumption, energy_failure, consumption]
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    heater_id = "water_heater.test_boiler"
    energy_id = (
        "sensor.test_boiler_ariston_domestic_"
        "hot_water_heating_pump_electricity_consumption"
    )
    coordinators = hass.data[DOMAIN][entry.unique_id]
    assert coordinators[COORDINATOR].last_update_success
    assert coordinators[BUS_ERRORS_COORDINATOR].last_update_success
    if fail_at_startup:
        assert not coordinators[ENERGY_COORDINATOR].last_update_success
        assert hass.states.get(energy_id) is None
    else:
        assert hass.states.get(energy_id).state == expected
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()
        assert not coordinators[ENERGY_COORDINATOR].last_update_success
        assert hass.states.get(energy_id).state == STATE_UNAVAILABLE

    heater = hass.states.get(heater_id)
    assert heater is not None
    assert heater.state != STATE_UNAVAILABLE
    assert heater.attributes[ATTR_CURRENT_TEMPERATURE] == 48

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    assert coordinators[ENERGY_COORDINATOR].last_update_success
    assert hass.states.get(energy_id).state == expected
    assert hass.states.get(heater_id).state == heater.state


async def test_velis_recovers_after_state_poll_http_500(
    hass, enable_custom_integrations, monkeypatch, caplog
):
    entry, api = _mock_lydos(hass, monkeypatch)
    fetch_state = api.async_get_velis_plant_data
    initial_state = fetch_state.return_value
    recovered_state = {**initial_state, LydosDeviceProperties.TEMP: 51}
    fetch_state.side_effect = [
        initial_state,
        ConnectionException(500),
        ConnectionException(500),
        recovered_state,
    ]

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    heater_id = "water_heater.test_boiler"
    assert hass.states.get(heater_id).attributes[ATTR_CURRENT_TEMPERATURE] == 48
    coordinators = hass.data[DOMAIN][entry.unique_id]
    primary = coordinators[COORDINATOR]
    poll_interval = timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS + 1)
    caplog.clear()

    for expected_calls in (2, 3):
        async_fire_time_changed(hass, dt_util.utcnow() + poll_interval)
        await hass.async_block_till_done()
        assert fetch_state.await_count == expected_calls
        assert hass.states.get(heater_id).state == STATE_UNAVAILABLE
        assert primary.device.data == initial_state
        assert coordinators[BUS_ERRORS_COORDINATOR].last_update_success
        assert entry.state is ConfigEntryState.LOADED

    async_fire_time_changed(hass, dt_util.utcnow() + poll_interval)
    await hass.async_block_till_done()
    assert fetch_state.await_count == 4
    assert hass.states.get(heater_id).state != STATE_UNAVAILABLE
    assert hass.states.get(heater_id).attributes[ATTR_CURRENT_TEMPERATURE] == 51
    assert primary.device.data == recovered_state

    failures = [
        record
        for record in caplog.records
        if record.name == "custom_components.ariston.coordinator"
        and record.levelno >= logging.ERROR
    ]
    assert len(failures) == 1
    failure = failures[0]
    assert failure.getMessage().startswith("Error fetching")
    assert "Ariston cloud returned HTTP 500" in failure.getMessage()
    assert failure.exc_info is None


async def test_velis_retries_setup_after_first_state_poll_http_500(
    hass, enable_custom_integrations, monkeypatch, caplog
):
    entry, api = _mock_lydos(hass, monkeypatch)
    fetch_state = api.async_get_velis_plant_data
    fetch_state.side_effect = [ConnectionException(500), fetch_state.return_value]
    caplog.set_level(logging.INFO, logger="homeassistant.config_entries")

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == "Ariston cloud returned HTTP 500"
    heater_id = "water_heater.test_boiler"
    assert hass.states.get(heater_id) is None
    assert any(
        record.name == "homeassistant.config_entries"
        and "Ariston cloud returned HTTP 500" in record.getMessage()
        and "Retrying in" in record.getMessage()
        for record in caplog.records
    )
    assert not any(
        record.name
        in ("custom_components.ariston", "custom_components.ariston.coordinator")
        and record.levelno >= logging.ERROR
        for record in caplog.records
    )

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(heater_id).attributes[ATTR_CURRENT_TEMPERATURE] == 48
    assert fetch_state.await_count == 2


async def test_galevo_thermostat_recovers_after_menu_http_429(
    hass, enable_custom_integrations, monkeypatch
):
    """A thermostat publishes fresh data when cloud reads succeed again."""
    entry = _entry()
    api = MagicMock(spec=AristonAPI)
    api.async_get_features_for_device.return_value = {
        DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1, ZoneAttribute.NAME: "Living"}],
    }
    api.async_get_bus_errors.return_value = []
    api.async_get_menu_items.side_effect = [
        [],
        ConnectionException(429, b"Requests are blocked for 66 seconds"),
        [],
    ]

    def properties(measured_temperature):
        return {
            "items": [
                {
                    "id": DeviceProperties.PLANT_MODE,
                    PropertyType.ZONE: 0,
                    PropertyType.VALUE: PlantMode.WINTER.value,
                    PropertyType.OPTIONS: [PlantMode.WINTER.value],
                    PropertyType.OPT_TEXTS: ["Winter"],
                },
                {
                    "id": ThermostatProperties.ZONE_MODE,
                    PropertyType.ZONE: 1,
                    PropertyType.VALUE: ZoneMode.MANUAL.value,
                    PropertyType.OPTIONS: [ZoneMode.MANUAL.value],
                },
                {
                    "id": ThermostatProperties.ZONE_MEASURED_TEMP,
                    PropertyType.ZONE: 1,
                    PropertyType.VALUE: measured_temperature,
                    PropertyType.UNIT: "°C",
                    PropertyType.DECIMALS: 1,
                },
                {
                    "id": ThermostatProperties.ZONE_COMFORT_TEMP,
                    PropertyType.ZONE: 1,
                    PropertyType.MIN: 10,
                    PropertyType.MAX: 30,
                },
                {
                    "id": ThermostatProperties.ZONE_DESIRED_TEMP,
                    PropertyType.ZONE: 1,
                    PropertyType.VALUE: 21,
                    PropertyType.STEP: 0.5,
                },
            ]
        }

    api.async_get_properties.side_effect = [
        properties(19),
        properties(19),
        properties(20),
    ]
    device = AristonGalevoDevice(
        api,
        {
            **entry.data[CONF_DEVICE],
            DeviceAttribute.SYS: SystemType.GALEVO.value,
            DeviceAttribute.SN: "galevo-1",
            DeviceAttribute.HPMP_SYS: True,
        },
        is_metric=True,
        language_tag="en-US",
    )
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=device)
    _mock_client(monkeypatch, client)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    thermostat_id = "climate.test_boiler"
    assert hass.states.get(thermostat_id).attributes[ATTR_CURRENT_TEMPERATURE] == 19

    coordinator = hass.data[DOMAIN][entry.unique_id][COORDINATOR]
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    thermostat = hass.states.get(thermostat_id)
    assert api.async_get_menu_items.await_count == 3
    assert entry.state is ConfigEntryState.LOADED
    assert thermostat.state == "heat"
    assert thermostat.attributes[ATTR_CURRENT_TEMPERATURE] == 20


COOLING_ENERGY_ID = "sensor.test_boiler_ariston_central_cooling_total_energy_consumption"


def _mock_galevo(
    hass,
    monkeypatch,
    *,
    hpmp_sys,
    cooling_buckets=(0.0,) * 24,
    plant_modes=(),
    has_boiler=False,
    **options,
):
    """Add a GALEVO plant with metering; return its entry and mocked API."""
    entry = _entry(**options)
    api = MagicMock(spec=AristonAPI)
    api.async_get_features_for_device.return_value = {
        DeviceFeatures.HAS_METERING: True,
        DeviceFeatures.HAS_BOILER: has_boiler,
        DeviceFeatures.ZONES: [],
    }
    items = []
    if plant_modes:
        items.append(
            {
                "id": DeviceProperties.PLANT_MODE,
                PropertyType.ZONE: 0,
                PropertyType.VALUE: plant_modes[0].value,
                PropertyType.OPTIONS: [mode.value for mode in plant_modes],
                PropertyType.OPT_TEXTS: [mode.name for mode in plant_modes],
            }
        )
    if has_boiler:
        items += [
            {
                "id": DeviceProperties.DHW_TEMP,
                PropertyType.ZONE: 0,
                PropertyType.VALUE: 50,
                PropertyType.MIN: 40,
                PropertyType.MAX: 60,
                PropertyType.STEP: 1,
                PropertyType.DECIMALS: 0,
                PropertyType.UNIT: "°C",
            },
            {
                "id": DeviceProperties.DHW_MODE,
                PropertyType.ZONE: 0,
                PropertyType.VALUE: 0,
                PropertyType.OPTIONS: [0],
                PropertyType.OPT_TEXTS: ["Manual"],
            },
        ]
    api.async_get_properties.return_value = {"items": items}
    api.async_get_menu_items.return_value = []
    api.async_get_bus_errors.return_value = []
    api.async_get_consumptions_settings.return_value = {}
    api.async_get_energy_account.return_value = {}
    cooling = {
        "k": ConsumptionType.CENTRAL_COOLING_TOTAL_ENERGY.value,
        "p": ConsumptionTimeInterval.LAST_DAY.value,
        "v": cooling_buckets,
    }
    api.async_get_consumptions_sequences.side_effect = lambda gateway, usages: (
        [cooling] if "Cooling" in usages else []
    )
    api.async_get_metering_data.return_value = {}
    device = AristonGalevoDevice(
        api,
        {
            **entry.data[CONF_DEVICE],
            DeviceAttribute.SYS: SystemType.GALEVO.value,
            DeviceAttribute.SN: "galevo-1",
            DeviceAttribute.HPMP_SYS: hpmp_sys,
        },
    )
    _mock_client(
        monkeypatch,
        SimpleNamespace(
            async_connect=AsyncMock(return_value=True),
            async_hello=AsyncMock(return_value=device),
        ),
    )
    entry.add_to_hass(hass)
    return entry, api


async def test_galevo_cooling_energy_sensor_sums_todays_two_hour_buckets(
    hass, enable_custom_integrations, monkeypatch, freezer
):
    await hass.config.async_set_time_zone("Europe/Bucharest")
    freezer.move_to("2026-12-05T12:30:00+02:00")
    # The last six two-hour buckets cover 00:00-12:00.
    entry, _ = _mock_galevo(
        hass,
        monkeypatch,
        hpmp_sys=True,
        cooling_buckets=[1.0] * 18 + [0.25, 0.5, 0.75, 1.0, 1.25, 1.5],
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    sensor = hass.states.get(COOLING_ENERGY_ID)
    assert sensor.state == "5.25"
    assert sensor.attributes[ATTR_LAST_RESET] == "2026-12-05T00:00:00+02:00"
    assert sensor.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ENERGY
    assert sensor.attributes[ATTR_STATE_CLASS] == SensorStateClass.TOTAL
    assert sensor.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfEnergy.KILO_WATT_HOUR


async def test_galevo_cooling_energy_sensor_needs_hpmp_sys(
    hass, enable_custom_integrations, monkeypatch
):
    """The library only requests cooling for plants that report hpmpSys."""
    entry, _ = _mock_galevo(
        hass, monkeypatch, hpmp_sys=False, cooling_buckets=[0.0] * 24
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.data[DOMAIN][entry.unique_id][ENERGY_COORDINATOR].last_update_success
    assert hass.states.get(COOLING_ENERGY_ID) is None


def _sensor_id(name):
    return f"sensor.test_boiler_ariston_{name}"


def _metering_row(tab, series, period, *values):
    return {
        "tab": tab,
        "series": series,
        "period": period,
        "items": [{"x": str(index), "y": value} for index, value in enumerate(values)],
    }


PRODUCED = MeteringTab.PRODUCED_ENERGY
CONSUMED = MeteringTab.CONSUMED_ELECTRICITY

# Yesterday's two-hour bins in kWh: COP 3.0 for heating, 1.9 for hot water,
# and no cooling.
YESTERDAY_BINS = {
    (PRODUCED, MeteringSeries.HEATING): (9.0, 6.75, 3.0),
    (CONSUMED, MeteringSeries.HEATING): (2.5, 2.0, 1.75),
    (PRODUCED, MeteringSeries.DHW): (5.7, 0.0),
    (CONSUMED, MeteringSeries.DHW): (3.0, 0.0),
    (PRODUCED, MeteringSeries.COOLING): (0.0, 0.0),
    (CONSUMED, MeteringSeries.COOLING): (0.0, 0.0),
}


def _metering_data():
    """Web app metering data, with today's bins and rounded kWh as decoys."""
    yesterday = [
        _metering_row(tab, series, MeteringPeriod.PREVIOUS_DAY, *values)
        for (tab, series), values in YESTERDAY_BINS.items()
    ]
    today = _metering_row(
        PRODUCED, MeteringSeries.HEATING, MeteringPeriod.CURRENT_DAY, 50.0
    )
    rounded = _metering_row(
        PRODUCED, MeteringSeries.HEATING, MeteringPeriod.PREVIOUS_DAY, 99.0
    )
    return {
        "isIntensiveLogsActive": False,
        "asKwh": {"histogramData": [rounded]},
        "asKwhRaw": {"histogramData": [today, *yesterday]},
    }


async def test_setup_reads_energy_produced_on_galevo_heat_pumps(hass, monkeypatch):
    device = _mock_device(
        has_metering=True, system_type=SystemType.GALEVO, hpmp_sys=True
    )
    _mock_client(
        monkeypatch,
        SimpleNamespace(
            async_connect=AsyncMock(return_value=True),
            async_hello=AsyncMock(return_value=device),
        ),
    )
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", AsyncMock()
    )
    entry = _entry(**{ENERGY_SCAN_INTERVAL: 30})
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    assert await async_setup_entry(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    metering = hass.data[DOMAIN][entry.unique_id][METERING_COORDINATOR]
    assert metering.update_interval.total_seconds() == 1800
    device.async_update_metering.assert_awaited_once()


@pytest.mark.parametrize(
    ("system_type", "has_metering", "hpmp_sys", "api_url"),
    [
        (SystemType.GALEVO, True, False, ARISTON_API_URL),
        (SystemType.GALEVO, False, True, ARISTON_API_URL),
        (SystemType.BSB, True, True, ARISTON_API_URL),
        (SystemType.GALEVO, True, True, "https://example.com/api/v2/"),
    ],
    ids=["hybrid or boiler", "no metering", "bsb", "other api url"],
)
async def test_setup_skips_energy_produced_on_other_plants(
    hass, monkeypatch, system_type, has_metering, hpmp_sys, api_url
):
    device = _mock_device(
        has_metering=has_metering, system_type=system_type, hpmp_sys=hpmp_sys
    )
    _mock_client(
        monkeypatch,
        SimpleNamespace(
            async_connect=AsyncMock(return_value=True),
            async_hello=AsyncMock(return_value=device),
        ),
    )
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", AsyncMock()
    )
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, API_URL_SETTING: api_url}
    )
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    assert await async_setup_entry(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert METERING_COORDINATOR not in hass.data[DOMAIN][entry.unique_id]
    device.async_update_metering.assert_not_awaited()


async def test_energy_produced_and_cop_sensors_show_yesterdays_totals(
    hass, enable_custom_integrations, monkeypatch, freezer
):
    await hass.config.async_set_time_zone("Europe/Bucharest")
    freezer.move_to("2026-12-05T12:30:00+02:00")
    entry, api = _mock_galevo(
        hass,
        monkeypatch,
        hpmp_sys=True,
        plant_modes=[PlantMode.WINTER, PlantMode.COOLING],
        has_boiler=True,
    )
    api.async_get_metering_data.return_value = _metering_data()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    api.async_get_metering_data.assert_awaited_once_with(
        "gateway-1", api.async_get_features_for_device.return_value, True
    )
    for use, produced in (("heating", "18.75"), ("water", "5.7"), ("cooling", "0.0")):
        sensor = hass.states.get(_sensor_id(f"energy_produced_for_{use}_yesterday"))
        assert sensor.state == produced
        assert sensor.attributes[ATTR_LAST_RESET] == "2026-12-04T00:00:00+02:00"
        assert sensor.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ENERGY
        assert sensor.attributes[ATTR_STATE_CLASS] == SensorStateClass.TOTAL
        assert (
            sensor.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfEnergy.KILO_WATT_HOUR
        )
    for name, efficiency in (
        ("cop_for_heating_yesterday", "3.0"),
        ("cop_for_water_yesterday", "1.9"),
        ("eer_for_cooling_yesterday", STATE_UNKNOWN),
    ):
        sensor = hass.states.get(_sensor_id(name))
        assert sensor.state == efficiency
        assert sensor.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
        assert ATTR_UNIT_OF_MEASUREMENT not in sensor.attributes


async def test_energy_produced_sensors_follow_cooling_and_hot_water_support(
    hass, enable_custom_integrations, monkeypatch
):
    entry, api = _mock_galevo(
        hass,
        monkeypatch,
        hpmp_sys=True,
        plant_modes=[PlantMode.SUMMER, PlantMode.WINTER, PlantMode.OFF],
    )
    api.async_get_metering_data.return_value = _metering_data()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert api.async_get_metering_data.await_args.args[2] is False
    assert hass.states.get(_sensor_id("energy_produced_for_heating_yesterday"))
    assert hass.states.get(_sensor_id("cop_for_heating_yesterday"))
    for name in (
        "energy_produced_for_water_yesterday",
        "cop_for_water_yesterday",
        "energy_produced_for_cooling_yesterday",
        "eer_for_cooling_yesterday",
    ):
        assert hass.states.get(_sensor_id(name)) is None


async def test_setup_does_not_wait_for_the_web_app(
    hass, enable_custom_integrations, monkeypatch
):
    entry, api = _mock_galevo(hass, monkeypatch, hpmp_sys=True)
    web_app_answers = asyncio.Event()

    async def get_metering_data(*args):
        await web_app_answers.wait()
        return _metering_data()

    api.async_get_metering_data.side_effect = get_metering_data
    produced_id = _sensor_id("energy_produced_for_heating_yesterday")
    cop_id = _sensor_id("cop_for_heating_yesterday")

    async with asyncio.timeout(5):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(produced_id).state == STATE_UNKNOWN
    assert hass.states.get(cop_id).state == STATE_UNKNOWN

    web_app_answers.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(produced_id).state == "18.75"
    assert hass.states.get(cop_id).state == "3.0"


async def test_unload_cancels_a_pending_web_app_request(
    hass, enable_custom_integrations, monkeypatch
):
    entry, api = _mock_galevo(hass, monkeypatch, hpmp_sys=True)
    requested, cancelled = asyncio.Event(), asyncio.Event()

    async def get_metering_data(*args):
        requested.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    api.async_get_metering_data.side_effect = get_metering_data

    async with asyncio.timeout(5):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await requested.wait()
        assert await hass.config_entries.async_unload(entry.entry_id)

    assert cancelled.is_set()


@pytest.mark.parametrize(
    ("failed_poll", "error"),
    [
        (
            "first",
            ConnectionException("R2 login page has no __RequestVerificationToken"),
        ),
        ("later", ConnectionException(403)),
    ],
)
async def test_web_app_failure_only_affects_its_sensors(
    hass, enable_custom_integrations, monkeypatch, caplog, failed_poll, error
):
    entry, api = _mock_galevo(
        hass, monkeypatch, hpmp_sys=True, **{ENERGY_SCAN_INTERVAL: 1}
    )
    data = _metering_data()
    api.async_get_metering_data.side_effect = (
        [error, data] if failed_poll == "first" else [data, error, data]
    )
    heating_id = _sensor_id("energy_produced_for_heating_yesterday")

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    if failed_poll == "later":
        assert hass.states.get(heating_id).state == "18.75"
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()

    coordinators = hass.data[DOMAIN][entry.unique_id]
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(heating_id).state == STATE_UNAVAILABLE
    assert coordinators[COORDINATOR].last_update_success
    assert coordinators[ENERGY_COORDINATOR].last_update_success
    errors = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    ]
    assert len(errors) == 1
    assert errors[0].endswith(f"Ariston web app metering failed: {error}")
    assert not hass.config_entries.flow.async_progress()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    assert hass.states.get(heating_id).state == "18.75"


async def test_web_app_rate_limit_keeps_the_block_delay(
    hass, enable_custom_integrations, monkeypatch
):
    entry, api = _mock_galevo(hass, monkeypatch, hpmp_sys=True)
    api.async_get_metering_data.side_effect = ConnectionException(
        429, "blocked", retry_after=7200
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinators = hass.data[DOMAIN][entry.unique_id]
    error = coordinators[METERING_COORDINATOR].last_exception
    assert isinstance(error, UpdateFailed)
    assert error.retry_after == 7202
    assert coordinators[COORDINATOR].last_update_success
    assert coordinators[ENERGY_COORDINATOR].last_update_success


async def test_primary_refresh_failure_still_blocks_setup(hass, monkeypatch, caplog):
    device = _mock_device()
    device.async_update_state.side_effect = RuntimeError("primary endpoint failed")
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=device)
    _mock_client(monkeypatch, client)
    forward_platforms = AsyncMock()
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", forward_platforms
    )
    entry = _entry()
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    with pytest.raises(ConfigEntryNotReady):
        await async_setup_entry(hass, entry)

    forward_platforms.assert_not_awaited()
    assert "Unexpected error fetching" in caplog.text


async def test_bus_errors_auth_failure_starts_reauth(hass, monkeypatch):
    device = _mock_device()
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=device)
    _mock_client(monkeypatch, client)
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", AsyncMock()
    )
    entry = _entry()
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    assert await async_setup_entry(hass, entry)

    start_reauth = MagicMock()
    monkeypatch.setattr(
        type(entry),
        "async_start_reauth_if_available",
        lambda config_entry, target_hass: start_reauth(target_hass),
    )
    device.async_get_bus_errors.side_effect = ConfigEntryAuthFailed("expired")

    await hass.data[DOMAIN][entry.unique_id][BUS_ERRORS_COORDINATOR].async_refresh()

    start_reauth.assert_called_once_with(hass)


async def test_setup_skips_energy_coordinator_when_device_has_no_metering(
    hass, monkeypatch
):
    device = _mock_device(has_metering=False)
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=device)
    _mock_client(monkeypatch, client)
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", AsyncMock()
    )
    entry = _entry()
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

    assert await async_setup_entry(hass, entry)

    coordinators = hass.data[DOMAIN][entry.unique_id]
    assert set(coordinators) == {
        COORDINATOR,
        BUS_ERRORS_COORDINATOR,
        ENERGY_COORDINATOR,
    }
    assert coordinators[ENERGY_COORDINATOR] == {}
    assert coordinators[COORDINATOR].update_interval.total_seconds() == (
        DEFAULT_SCAN_INTERVAL_SECONDS
    )
    assert coordinators[BUS_ERRORS_COORDINATOR].update_interval.total_seconds() == (
        DEFAULT_BUS_ERRORS_SCAN_INTERVAL_SECONDS
    )
    assert not hass.services.has_service(DOMAIN, SERVICE_SET_ITEM_BY_ID)


async def test_setup_raises_auth_error_when_cloud_rejects_credentials(
    hass, monkeypatch
):
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=False)
    _mock_client(monkeypatch, client)
    entry = _entry()

    with pytest.raises(ConfigEntryAuthFailed):
        await async_setup_entry(hass, entry)


async def test_setup_wraps_unexpected_cloud_error_as_not_ready(hass, monkeypatch):
    client = MagicMock()
    client.async_connect = AsyncMock(side_effect=RuntimeError("cloud unavailable"))
    _mock_client(monkeypatch, client)
    entry = _entry()

    with pytest.raises(ConfigEntryNotReady):
        await async_setup_entry(hass, entry)


async def test_setup_returns_false_when_device_is_not_found(hass, monkeypatch):
    client = MagicMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_hello = AsyncMock(return_value=None)
    _mock_client(monkeypatch, client)

    assert await async_setup_entry(hass, _entry()) is False
    client.async_hello.assert_awaited_once()


@pytest.mark.parametrize("zone", [0, 1])
def test_set_item_by_id_schema_accepts_valid_payload(zone):
    payload = {
        ATTR_DEVICE_ID: "device-1",
        ATTR_ITEM_ID: "comfort_temp",
        ATTR_ZONE: zone,
        ATTR_VALUE: 20,
    }

    validated = SET_ITEM_BY_ID_SCHEMA(payload)

    assert validated[ATTR_VALUE] == 20.0
    assert isinstance(validated[ATTR_VALUE], float)


@pytest.mark.parametrize(
    "invalid_payload",
    [
        {ATTR_DEVICE_ID: "device-1", ATTR_ITEM_ID: "item", ATTR_ZONE: -1, ATTR_VALUE: 1},
        {ATTR_DEVICE_ID: "device-1", ATTR_ITEM_ID: "item", ATTR_ZONE: 1},
    ],
)
def test_set_item_by_id_schema_rejects_invalid_payload(invalid_payload):
    with pytest.raises(vol.Invalid):
        SET_ITEM_BY_ID_SCHEMA(invalid_payload)


@pytest.mark.parametrize(
    ("item_id", "setter_name", "old_value", "raw_value"),
    [
        ("DhwTemp", "async_set_water_heater_temperature", 55, 60),
        ("DhwMode", "async_set_water_heater_operation_mode", "BOOST", 2),
    ],
)
async def test_set_item_by_id_supersedes_pending_water_heater_write(
    hass, monkeypatch, item_id, setter_name, old_value, raw_value
):
    """Wait for an older retry before applying a device property from the service."""
    device = _mock_device(system_type=SystemType.GALEVO)
    device.water_heater_target_temperature = 50
    device.water_heater_current_mode_text = "MANUAL"
    setter = AsyncMock()
    setattr(device, setter_name, setter)
    _mock_client(
        monkeypatch,
        MagicMock(
            async_connect=AsyncMock(return_value=True),
            async_hello=AsyncMock(return_value=device),
        ),
    )
    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", AsyncMock())
    entry = _entry()
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
    assert await async_setup_entry(hass, entry)
    coordinator = hass.data[DOMAIN][entry.unique_id][COORDINATOR]
    coordinator.async_request_refresh = AsyncMock()
    entity = AristonWaterHeater(coordinator, ARISTON_WATER_HEATER_TYPES[0])
    entity.async_write_ha_state = MagicMock()
    if item_id == "DhwTemp":
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: old_value})
    else:
        await entity.async_set_operation_mode(old_value)

    started = asyncio.Event()
    release = asyncio.Event()
    applied = []

    async def retry(value):
        started.set()
        await release.wait()
        applied.append(value)

    async def raw_write(item_id, value, zone):
        applied.append(value)

    setter.side_effect = retry
    device.async_set_item_by_id.side_effect = raw_write
    registered_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "serial-1")},
    )
    poll = asyncio.create_task(coordinator.async_refresh())
    try:
        async with asyncio.timeout(1):
            await started.wait()
        service = asyncio.create_task(
            hass.services.async_call(
                DOMAIN,
                SERVICE_SET_ITEM_BY_ID,
                {
                    ATTR_DEVICE_ID: registered_device.id,
                    ATTR_ITEM_ID: item_id,
                    ATTR_ZONE: 0,
                    ATTR_VALUE: raw_value,
                },
                blocking=True,
            )
        )
        await asyncio.sleep(0)
    finally:
        release.set()
        await poll
    await service
    assert applied == [old_value, raw_value]
    device.async_set_item_by_id.assert_awaited_once_with(item_id, float(raw_value), 0)

    await coordinator.async_refresh()

    assert setter.await_count == 2  # The initial command and the in-flight retry.


async def test_unload_keeps_entry_data_when_platform_unload_fails(hass, monkeypatch):
    entry = _entry()
    hass.data[DOMAIN] = {entry.unique_id: {COORDINATOR: object()}}
    monkeypatch.setattr(
        hass.config_entries, "async_unload_platforms", AsyncMock(return_value=False)
    )

    assert await async_unload_entry(hass, entry) is False
    assert entry.unique_id in hass.data[DOMAIN]
