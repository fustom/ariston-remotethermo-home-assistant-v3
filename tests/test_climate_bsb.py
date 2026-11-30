"""Tests for BSB zone presets and desiredRoomTemp normalization."""

import asyncio
from types import MethodType
from unittest.mock import AsyncMock, patch

import pytest

from ariston.bsb_device import AristonBsbDevice
from ariston.const import BsbZoneMode
from homeassistant.components import climate as ha_climate
from homeassistant.components.climate import ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.ariston.climate import AristonThermostat, _normalize_temp
from custom_components.ariston.const import ARISTON_CLIMATE_TYPES

ZONE = 1
COMFORT = {"value": 21.0, "min": 15.0, "max": 25.0, "step": 0.5}
REDUCED = {"value": 18.0, "min": 10.0, "max": 18.0, "step": 1.0}
MISSING = object()


@pytest.fixture
def bsb_device(ariston_device):
    """Turn the shared fake device into a BSB device with zone data."""
    zone = {"chComfTemp": dict(COMFORT), "chRedTemp": dict(REDUCED)}
    ariston_device.zone_data = zone
    ariston_device.plant_mode_supported = False
    ariston_device.get_zone = lambda z: zone
    ariston_device.get_zone_ch_comf_temp = lambda z: zone["chComfTemp"]
    ariston_device.get_zone_ch_red_temp = lambda z: zone["chRedTemp"]
    ariston_device.get_zone_mode = MethodType(AristonBsbDevice.get_zone_mode, ariston_device)
    ariston_device.get_zone_mode_options = lambda z: [0, 1, 2, 3]
    ariston_device.get_target_temp_value = lambda z: COMFORT["value"]
    ariston_device.get_comfort_temp_min = lambda z: COMFORT["min"]
    ariston_device.get_comfort_temp_max = lambda z: COMFORT["max"]
    ariston_device.get_target_temp_step = lambda z: COMFORT["step"]
    ariston_device.get_reduced_temp_min = lambda z: REDUCED["min"]
    ariston_device.get_reduced_temp_max = lambda z: REDUCED["max"]
    ariston_device.get_reduced_temp_step = lambda z: REDUCED["step"]
    ariston_device.async_set_comfort_temp = AsyncMock()
    ariston_device.async_set_reduced_temp = AsyncMock()
    ariston_device.async_set_zone_mode = AsyncMock()
    return ariston_device


@pytest.fixture
def make_entity(coordinator, bsb_device):
    """Build a thermostat, optionally setting desiredRoomTemp."""

    def _make(desired=MISSING):
        if desired is not MISSING:
            bsb_device.zone_data["desiredRoomTemp"] = desired
        return AristonThermostat(ZONE, coordinator, ARISTON_CLIMATE_TYPES[1])

    return _make


@pytest.fixture
def bsb_hvac_device(bsb_device):
    """Add the library's real zone-mode checks and plant state for hvac tests."""
    bsb_device.is_zone_in_manual_mode = MethodType(
        AristonBsbDevice.is_zone_in_manual_mode, bsb_device
    )
    bsb_device.is_zone_in_time_program_mode = MethodType(
        AristonBsbDevice.is_zone_in_time_program_mode, bsb_device
    )
    bsb_device.is_plant_in_heat_mode = True
    bsb_device.is_plant_in_cool_mode = False
    bsb_device.is_flame_on_value = True
    return bsb_device


def set_mode(device, mode: BsbZoneMode) -> None:
    device.zone_data["mode"] = {"value": mode.value}

def mimic_zone_mode_cache(device) -> None:
    """Make async_set_zone_mode update the cached mode like the library does."""

    def set_zone_mode(mode, zone):
        device.zone_data["mode"] = {"value": mode.value}

    device.async_set_zone_mode = AsyncMock(side_effect=set_zone_mode)


@pytest.fixture
async def bsb_climate_entity(hass, make_entity, bsb_hvac_device):
    """Add a BSB thermostat in Comfort mode to Home Assistant's climate platform."""
    device = bsb_hvac_device
    set_mode(device, BsbZoneMode.MANUAL)
    mimic_zone_mode_cache(device)
    device.get_measured_temp_unit = lambda zone: "°C"
    device.get_measured_temp_decimals = lambda zone: 1
    device.get_measured_temp_value = lambda zone: 19.5
    device.is_zone_mode_options_contains_manual = lambda zone: True
    device.is_zone_mode_options_contains_time_program = lambda zone: True
    device.is_zone_mode_options_contains_off = lambda zone: True
    entity = make_entity(COMFORT["value"])

    assert await ha_climate.async_setup(hass, {})
    with patch.object(AristonThermostat, "device_info", None):
        await hass.data[ha_climate.DATA_COMPONENT].async_add_entities([entity])
    assert hass.states.get(entity.entity_id) is not None
    return entity


# --- _normalize_temp() --------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (18, 18.0),
        (18.5, 18.5),
        ("18.5", 18.5),
        ({"value": 18}, 18.0),
        ({"value": 18.5, "min": 10}, 18.5),
        ({"value": "21"}, 21.0),
        (None, None),
        ({}, None),
        ({"value": None}, None),
        ("abc", None),
        ([18], None),
        (True, None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_normalize_temp(raw, expected):
    assert _normalize_temp(raw) == expected


# --- native_target_temperature --------------------------------------------------------------
@pytest.mark.parametrize(
    ("desired", "expected"),
    [(19.5, 19.5), (19, 19.0), ({"value": 19.5}, 19.5), ({"value": 18}, 18.0)]
)
def test_target_uses_normalized_desired(make_entity, desired, expected):
    result = make_entity(desired).native_target_temperature
    assert result == expected
    assert isinstance(result, float)


def test_target_ignores_desired_for_plant_devices(make_entity, bsb_device):
    bsb_device.plant_mode_supported = True
    assert make_entity(19.5).native_target_temperature == COMFORT["value"]


@pytest.mark.parametrize("desired", [MISSING, None, {}, {"value": None}, "abc"])
def test_target_falls_back(make_entity, desired):
    assert make_entity(desired).native_target_temperature == COMFORT["value"]


# --- _is_bsb_currently_reduced --------------------------------------------------------------
@pytest.mark.parametrize("desired", [18, 18.0, "18", {"value": 18}, 18.0000001])
def test_is_reduced_true(make_entity, desired):
    assert make_entity(desired)._is_bsb_currently_reduced() is True


@pytest.mark.parametrize(
    "desired", [21.0, {"value": 21.0}, 18.5, MISSING, None, "abc"]
)
def test_is_reduced_false(make_entity, desired):
    assert make_entity(desired)._is_bsb_currently_reduced() is False


def test_is_reduced_false_when_reduced_value_missing(make_entity, bsb_device):
    bsb_device.zone_data["chRedTemp"] = {}
    assert make_entity(18.0)._is_bsb_currently_reduced() is False


def test_comfort_wins_when_setpoint_equals(make_entity, bsb_device):
    bsb_device.zone_data["chComfTemp"]["value"] = REDUCED["value"]
    assert make_entity(18.0)._is_bsb_currently_reduced() is False


# --- slider bounds follow the active setpoint -----------------------------------------------
@pytest.mark.parametrize(
    ("desired", "limits"),
    [
        (18.0, REDUCED),
        ({"value": 18.0}, REDUCED),
        (21.0, COMFORT),
        ({"value": 21.0}, COMFORT),
    ],
)
def test_bounds_follow_active_setpoint(make_entity, desired, limits):
    entity = make_entity(desired)
    assert entity.min_temp == limits["min"]
    assert entity.max_temp == limits["max"]
    assert entity.target_temperature_step == limits["step"]


# --- async_set_temperature writes the active setpoint ---------------------------------------
@pytest.mark.parametrize(
    ("desired", "setter", "other"),
    [
        (18.0, "async_set_reduced_temp", "async_set_comfort_temp"),
        ({"value": 18.0}, "async_set_reduced_temp", "async_set_comfort_temp"),
        (21.0, "async_set_comfort_temp", "async_set_reduced_temp"),
    ]
)
async def test_set_temperature_targets_active_setpoint(
    make_entity, bsb_device, coordinator, desired, setter, other
):
    entity = make_entity(desired)
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})

    getattr(bsb_device, setter).assert_awaited_once_with(17.0, ZONE)
    getattr(bsb_device, other).assert_not_awaited()
    coordinator.async_request_refresh.assert_awaited_once()


# --- manual and protection modes pick the setpoint explicitly -------------------------------
async def test_manual_reduced_equal_setpoints_writes_reduced(make_entity, bsb_device):
    set_mode(bsb_device, BsbZoneMode.MANUAL_NIGHT)
    bsb_device.zone_data["chComfTemp"]["value"] = REDUCED["value"]
    entity = make_entity(18.0)

    assert entity.min_temp == REDUCED["min"]
    assert entity.max_temp == REDUCED["max"]
    assert entity.target_temperature_step == REDUCED["step"]
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})
    bsb_device.async_set_reduced_temp.assert_awaited_once_with(17.0, ZONE)
    bsb_device.async_set_comfort_temp.assert_not_awaited()


async def test_manual_reduced_missing_desired_writes_reduced(make_entity, bsb_device):
    set_mode(bsb_device, BsbZoneMode.MANUAL_NIGHT)
    entity = make_entity()  # no desiredRoomTemp

    assert entity.native_target_temperature == REDUCED["value"]
    assert entity.max_temp == REDUCED["max"]
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})
    bsb_device.async_set_reduced_temp.assert_awaited_once_with(17.0, ZONE)
    bsb_device.async_set_comfort_temp.assert_not_awaited()


async def test_manual_comfort_ignores_matching_reduced(make_entity, bsb_device):
    set_mode(bsb_device, BsbZoneMode.MANUAL)
    entity = make_entity(18.0)  # equals reduced, but mode says comfort

    assert entity.min_temp == COMFORT["min"]
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    bsb_device.async_set_comfort_temp.assert_awaited_once_with(22.0, ZONE)
    bsb_device.async_set_reduced_temp.assert_not_awaited()


async def test_protection_mode_writes_comfort(make_entity, bsb_device):
    # Start in Automatic reduced period so the "Last known" setpoint is reduced
    set_mode(bsb_device, BsbZoneMode.TIME_PROGRAM)
    entity = make_entity(18.0)
    assert entity._is_bsb_currently_reduced() is True

    set_mode(bsb_device, BsbZoneMode.OFF)
    bsb_device.zone_data["desiredRoomTemp"] = 8.0  # frost protection
    assert entity.min_temp == COMFORT["min"]
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 20.0})
    bsb_device.async_set_comfort_temp.assert_awaited_once_with(20.0, ZONE)
    bsb_device.async_set_reduced_temp.assert_not_awaited()


# --- automatic mode: temperature matching with last-known fallback --------------------------
@pytest.mark.parametrize(
        "comfort", [COMFORT["value"], REDUCED["value"]], ids=["different", "equal"]
)
async def test_automatic_consecutive_writes_stay_on_reduced(
        make_entity, bsb_device, comfort
):
    set_mode(bsb_device, BsbZoneMode.TIME_PROGRAM)
    entity = make_entity(18.0)
    assert entity._is_bsb_currently_reduced() is True     # Reduced identified
    bsb_device.zone_data["chComfTemp"]["value"] = comfort  # "equal": both 18 °C

    def update_cache(temp, zone):
        bsb_device.zone_data["chRedTemp"]["value"] = temp

    bsb_device.async_set_reduced_temp = AsyncMock(side_effect=update_cache)

    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 16.0})

        assert [c.args for c in bsb_device.async_set_reduced_temp.await_args_list] == [
            (17.0, ZONE),
            (16.0, ZONE),
        ]
        bsb_device.async_set_comfort_temp.assert_not_awaited()

        # Fresh data releases the pin: the schedule switch to comfort.
        bsb_device.zone_data["chComfTemp"]["value"] = COMFORT["value"]
        bsb_device.zone_data["desiredRoomTemp"] = COMFORT["value"]
        entity._handle_coordinator_update()
    assert entity._is_bsb_currently_reduced() is False


def test_automatic_follows_schedule_switch(make_entity, bsb_device):
    set_mode(bsb_device, BsbZoneMode.TIME_PROGRAM)
    entity = make_entity(18.0)
    assert entity._is_bsb_currently_reduced() is True

    bsb_device.zone_data["desiredRoomTemp"] = COMFORT["value"]  # schedule -> comfort
    assert entity._is_bsb_currently_reduced() is False


# --- mode changes: stale data until the next refresh ----------------------------------------
@pytest.mark.parametrize(
    ("mode_service", "mode_data"),
    [
        ("set_preset_mode", {"preset_mode": "automatic"}),
        ("set_hvac_mode", {"hvac_mode": HVACMode.AUTO}),
    ],
)
@pytest.mark.parametrize("temperature", [12.0, 22.0])
async def test_switch_to_automatic_refreshes_before_routing(
    hass, bsb_climate_entity, bsb_device, coordinator, mode_service, mode_data, temperature
):
    target = {ATTR_ENTITY_ID: bsb_climate_entity.entity_id}

    def fresh_data():
        bsb_device.zone_data["desiredRoomTemp"] = REDUCED["value"]  # reduced period

    coordinator.update_method.side_effect = fresh_data
    await hass.services.async_call(
        ha_climate.DOMAIN, mode_service, {**target, **mode_data}, blocking=True
    )

    async def set_temperature():
        await hass.services.async_call(
            ha_climate.DOMAIN,
            ha_climate.SERVICE_SET_TEMPERATURE,
            {**target, ATTR_TEMPERATURE: temperature},
            blocking=True,
        )

    if temperature == 12.0:
        await set_temperature()
        bsb_device.async_set_reduced_temp.assert_awaited_once_with(temperature, ZONE)
    else:
        with pytest.raises(ServiceValidationError):
            await set_temperature()
        bsb_device.async_set_reduced_temp.assert_not_awaited()

    coordinator.update_method.assert_awaited_once()
    bsb_device.async_set_comfort_temp.assert_not_awaited()


async def test_switch_to_manual_reduced_drops_pending_comfort_target(
        make_entity, bsb_device
):
    set_mode(bsb_device, BsbZoneMode.MANUAL)
    entity = make_entity(COMFORT["value"])
    mimic_zone_mode_cache(bsb_device)

    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
        assert entity.native_target_temperature == 22.0
        await entity.async_set_preset_mode("reduced")  # refresh delayed

    assert entity.max_temp == REDUCED["max"]
    assert entity.native_target_temperature == REDUCED["value"]  # not 22, not stale 21


@pytest.mark.parametrize("source", ["preset", "coordinator"])
async def test_switch_to_reduced_ignores_late_comfort_target(
    hass, bsb_climate_entity, bsb_device, coordinator, source
):
    entity = bsb_climate_entity
    setter_started = asyncio.Event()
    finish_setter = asyncio.Event()

    async def set_comfort_temp(temperature, zone):
        setter_started.set()
        await finish_setter.wait()
        bsb_device.zone_data["chComfTemp"]["value"] = temperature

    def fresh_data():
        set_mode(bsb_device, BsbZoneMode.MANUAL_NIGHT)
        bsb_device.zone_data["desiredRoomTemp"] = REDUCED["value"]

    bsb_device.async_set_comfort_temp.side_effect = set_comfort_temp

    temperature_write = asyncio.create_task(
        hass.services.async_call(
            ha_climate.DOMAIN,
            ha_climate.SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: entity.entity_id, ATTR_TEMPERATURE: 22.0},
            blocking=True,
        )
    )
    try:
        await asyncio.wait_for(setter_started.wait(), timeout=5)
        if source == "preset":
            await entity.async_set_preset_mode("reduced")
        else:
            coordinator.update_method.side_effect = fresh_data
            await coordinator.async_refresh()
    finally:
        finish_setter.set()
        await temperature_write

    state = hass.states.get(entity.entity_id)
    assert state.attributes[ha_climate.ATTR_PRESET_MODE] == "reduced"
    assert state.attributes[ha_climate.ATTR_MAX_TEMP] == REDUCED["max"]
    assert state.attributes[ATTR_TEMPERATURE] == REDUCED["value"]


@pytest.mark.parametrize(
    "refresh_finishes_after_mode_write", [False, True], ids=["before", "after"]
)
async def test_automatic_ignores_refresh_started_before_preset_change(
    hass, bsb_climate_entity, bsb_device, coordinator, refresh_finishes_after_mode_write
):
    target = {ATTR_ENTITY_ID: bsb_climate_entity.entity_id}
    refresh_started = asyncio.Event()
    finish_refresh = asyncio.Event()

    async def cloud_update():
        if not refresh_started.is_set():
            refresh_started.set()
            await finish_refresh.wait()
            mode = BsbZoneMode.MANUAL
            desired = COMFORT["value"]
        else:
            mode = BsbZoneMode.TIME_PROGRAM
            desired = REDUCED["value"]
        set_mode(bsb_device, mode)
        bsb_device.zone_data["desiredRoomTemp"] = desired

    coordinator.update_method.side_effect = cloud_update
    old_refresh = asyncio.create_task(coordinator.async_refresh())
    try:
        await asyncio.wait_for(refresh_started.wait(), timeout=5)
        if not refresh_finishes_after_mode_write:
            finish_refresh.set()
            await old_refresh
        await hass.services.async_call(
            ha_climate.DOMAIN,
            ha_climate.SERVICE_SET_PRESET_MODE,
            {**target, ha_climate.ATTR_PRESET_MODE: "automatic"},
            blocking=True,
        )
    finally:
        finish_refresh.set()
        await old_refresh

    state = hass.states.get(bsb_climate_entity.entity_id)
    assert state.attributes[ha_climate.ATTR_PRESET_MODE] == "automatic"
    assert state.state == HVACMode.AUTO
    await hass.services.async_call(
        ha_climate.DOMAIN,
        ha_climate.SERVICE_SET_TEMPERATURE,
        {**target, ATTR_TEMPERATURE: 17.0},
        blocking=True,
    )

    assert coordinator.update_method.await_count == 2
    bsb_device.async_set_reduced_temp.assert_awaited_once_with(17.0, ZONE)
    bsb_device.async_set_comfort_temp.assert_not_awaited()


async def test_manual_temperature_write_does_not_force_refresh(
        make_entity, bsb_device, coordinator
):
    set_mode(bsb_device, BsbZoneMode.MANUAL)
    entity = make_entity(COMFORT["value"])
    mimic_zone_mode_cache(bsb_device)
    coordinator.async_refresh = AsyncMock()

    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_preset_mode("reduced")
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})

    coordinator.async_refresh.assert_not_awaited()  # the mode says reduced explicitly
    bsb_device.async_set_reduced_temp.assert_awaited_once_with(17.0, ZONE)


async def test_failed_refresh_keeps_mode_changed_and_retries(
    hass, bsb_climate_entity, bsb_device, coordinator
):
    entity = bsb_climate_entity
    coordinator.update_method.side_effect = UpdateFailed("No zone data")
    await entity.async_set_preset_mode("automatic")

    for _ in range(2):
        with pytest.raises(HomeAssistantError):
            await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})

    assert hass.states.get(entity.entity_id).state == STATE_UNAVAILABLE
    assert coordinator.update_method.await_count == 2
    bsb_device.async_set_comfort_temp.assert_not_awaited()
    bsb_device.async_set_reduced_temp.assert_not_awaited()

    def fresh_data():
        bsb_device.zone_data["desiredRoomTemp"] = REDUCED["value"]

    coordinator.update_method.side_effect = fresh_data
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 12.0})
    bsb_device.async_set_reduced_temp.assert_awaited_once_with(12.0, ZONE)


# --- target shows written value until next refresh ------------------------------------------
async def test_target_shows_written_value_until_refresh(make_entity):
    entity = make_entity(18.0)
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 17.0})
        assert entity.native_target_temperature == 17.0  # refresh mock: no new data

        entity._handle_coordinator_update()              # refresh arrives
    assert entity.native_target_temperature == 18.0      # back to desiredRoomTemp


async def test_pending_target_not_used_for_plant_devices(make_entity, bsb_device):
    bsb_device.plant_mode_supported = True
    entity = make_entity()
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.0})
    assert entity.native_target_temperature == COMFORT["value"]


# --- hvac mode ------------------------------------------------------------------------------
@pytest.mark.parametrize(
        ("mode", "expected"),
        [
            (BsbZoneMode.MANUAL, HVACMode.HEAT),
            (BsbZoneMode.MANUAL_NIGHT, HVACMode.HEAT),
            (BsbZoneMode.TIME_PROGRAM, HVACMode.AUTO),
            (BsbZoneMode.OFF, HVACMode.OFF),
        ]
)
def test_bsb_hvac_mode(make_entity, bsb_hvac_device, mode, expected):
    set_mode(bsb_hvac_device, mode)
    assert make_entity().hvac_mode == expected


def test_unknown_zone_mode_reports_off(make_entity, bsb_hvac_device):
    bsb_hvac_device.zone_data["mode"] = {"value": 4}  # Library get_zone_mode_raises
    entity = make_entity()

    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF
    assert entity.preset_mode is None


# --- BSB presets ----------------------------------------------------------------------------
def test_bsb_supports_preset_mode(make_entity):
    assert make_entity(18.0).supported_features & ClimateEntityFeature.PRESET_MODE


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (BsbZoneMode.OFF, "protection"),
        (BsbZoneMode.TIME_PROGRAM, "automatic"),
        (BsbZoneMode.MANUAL_NIGHT, "reduced"),
        (BsbZoneMode.MANUAL, "comfort"),
    ],
)
def test_preset_mode_maps_zone_mode(make_entity, bsb_device, mode, expected):
    bsb_device.zone_data["mode"] = {"value": mode.value}
    assert make_entity().preset_mode == expected


def test_preset_mode_none_when_mode_missing(make_entity):
    assert make_entity().preset_mode is None


def test_preset_modes_lists_allowed_options(make_entity):
    assert make_entity().preset_modes == [
        "protection",
        "automatic",
        "reduced",
        "comfort"
    ]


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        ("protection", BsbZoneMode.OFF),
        ("automatic", BsbZoneMode.TIME_PROGRAM),
        ("reduced", BsbZoneMode.MANUAL_NIGHT),
        ("comfort", BsbZoneMode.MANUAL),
    ],
)
async def test_set_bsb_preset_mode(
    make_entity, bsb_device, coordinator, preset, expected
):
    entity = make_entity()
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_preset_mode(preset)

    bsb_device.async_set_zone_mode.assert_awaited_once_with(expected, ZONE)
    coordinator.async_request_refresh.assert_awaited_once()


async def test_set_bsb_preset_mode_rejects_unknown(make_entity, bsb_device):
    entity = make_entity()
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_preset_mode("turbo")

    bsb_device.async_set_zone_mode.assert_not_awaited()


def test_preset_modes_skip_unknown_api_option(make_entity, bsb_device):
    bsb_device.get_zone_mode_options = lambda z: [0, 1, 2, 3, 4]
    assert make_entity().preset_modes == [
        "protection",
        "automatic",
        "reduced",
        "comfort"
    ]


async def test_set_unknown_api_option_is_rejected(make_entity, bsb_device):
    bsb_device.get_zone_mode_options = lambda z: [0, 1, 2, 3, 4]
    entity = make_entity()
    with patch.object(entity, "async_write_ha_state"):
        await entity.async_set_preset_mode("4")
    bsb_device.async_set_zone_mode.assert_not_awaited()


def test_preset_mode_none_for_unknown_zone_mode(make_entity, bsb_device):
    bsb_device.zone_data["mode"] = {"value": 4}  # library get_zone_mode_raises
    assert make_entity().preset_mode is None
