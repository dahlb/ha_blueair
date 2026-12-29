"""Create climate platform."""

from __future__ import annotations

from datetime import datetime
from logging import Logger, getLogger
import time
from types import NotImplementedType
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import BlueairConfigEntry
from .const import (
    DOMAIN,
    HUM_SUB_MODE_AUTO,
    HUM_SUB_MODE_FAN,
    ISSUE_HEAT_REFUSED,
    MAIN_MODE_HUMIDIFY,
    MAIN_MODE_PURIFY,
    FanMode,
)
from .coordinator import BlueairUpdateCoordinator
from .coordinator_device_aws import BlueairUpdateCoordinatorDeviceAws
from .entity import BlueairEntity, async_setup_entry_helper

_LOGGER: Logger = getLogger(__package__)

# Commands go to Blueair's cloud API; send one at a time.
PARALLEL_UPDATES = 1

MIN_TEMP_C = 15.0
MAX_TEMP_C = 37.0
TEMP_STEP_C = 1.0

# Detecting a heater that refuses to heat (issue #268). After each write the
# AWS shadow echoes the device's previous state within milliseconds, before
# the device acts (a US T10i log shows a standby change taking ~0.5 s to be
# reported). Reports during the grace period are therefore ignored; a poll
# just after it reads the device's real mode. Reports in another mode count
# as a refusal until the window ends.
HEAT_REFUSAL_GRACE_S = 5.0
HEAT_REFUSAL_CHECK_S = HEAT_REFUSAL_GRACE_S + 1.0
HEAT_REFUSAL_WINDOW_S = 60.0

FAN_SPEED_BY_STEP: dict[str, int] = {
    FanMode.STEP1.value: 11,
    FanMode.STEP2.value: 37,
    FanMode.STEP3.value: 64,
    FanMode.STEP4.value: 91,
}


def _safe_int(value: float | str | NotImplementedType | None, default: int = 0) -> int:
    """Coerce a value to int, treating None / NotImplemented / unparsable as ``default``.

    Coordinator properties on BlueairUpdateCoordinatorDeviceAws return
    ``int``, ``None``, or the ``NotImplemented`` sentinel (per the
    library's ``AttributeType[T]``). The naive ``int(x or 0)`` idiom is
    wrong because ``NotImplemented`` is truthy, so the ``or 0``
    short-circuit never fires; on Python 3.9-3.13 ``bool(NotImplemented)``
    emitted ``DeprecationWarning`` and returned ``True``, on Python 3.14+
    it raises ``TypeError`` (matching the upstream fix for #354 in
    humidifier.py).
    """
    if value is None or value is NotImplemented:
        return default
    try:
        return int(value)
    except TypeError, ValueError:
        return default


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlueairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the platform from a config entry."""
    async_setup_entry_helper(
        hass,
        config_entry,
        async_add_entities,
        entity_classes=[BlueairThermostat],
    )


def _fan_mode_from_speed(speed: float | NotImplementedType | None) -> str | None:
    if speed in (None, NotImplemented):
        return None
    try:
        s = float(speed)
    except TypeError, ValueError:
        return None

    if s < 12:
        return FanMode.STEP1.value
    if s < 38:
        return FanMode.STEP2.value
    if s < 65:
        return FanMode.STEP3.value
    return FanMode.STEP4.value


class BlueairThermostat(BlueairEntity[BlueairUpdateCoordinatorDeviceAws], ClimateEntity):
    """Blueair climate entity for heater/cooler devices."""

    @classmethod
    def is_implemented(cls, coordinator: BlueairUpdateCoordinator) -> bool:
        """Return whether the coordinator supports this entity."""
        return (
            isinstance(coordinator, BlueairUpdateCoordinatorDeviceAws)
            and coordinator.main_mode is not NotImplemented
            and coordinator.temperature is not NotImplemented
        )

    _enable_turn_on_off_backwards_compatibility = False
    _attr_min_temp = MIN_TEMP_C
    _attr_max_temp = MAX_TEMP_C
    _attr_target_temperature_step = TEMP_STEP_C

    def __init__(self, coordinator: BlueairUpdateCoordinatorDeviceAws) -> None:
        """Initialize the blueair thermostat."""
        super().__init__("Climate", coordinator, "climate")

        self._attr_hvac_modes = [
            HVACMode.OFF,
            HVACMode.FAN_ONLY,
            HVACMode.HEAT,
            HVACMode.COOL,
        ]

        self._optimistic_until: float = 0.0
        self._optimistic_hvac_mode: HVACMode | None = None
        self._optimistic_fan_mode: str | None = None
        self._optimistic_target_temperature: float | None = None

        self._last_fan_mode_fan_only: str | None = None
        self._last_fan_mode_cool: str | None = None
        self._last_fan_mode_heat: str | None = None

        # Set when heat is requested, to spot a device that refuses it (#268).
        self._heat_requested_at: float | None = None
        self._cancel_heat_check: CALLBACK_TYPE | None = None
        self._heat_refused_issue_raised: bool = False

        self._apply_from_coordinator(force=True)
        self._update_supported_features()

    def _update_supported_features(self) -> None:
        feats = (
            ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.FAN_MODE
        )
        if self._attr_hvac_mode == HVACMode.HEAT:
            feats |= ClimateEntityFeature.TARGET_TEMPERATURE
        self._attr_supported_features = feats

    def _now(self) -> float:
        return time.monotonic()

    def _is_optimistic(self) -> bool:
        return self._now() < self._optimistic_until

    def _start_optimistic(self, seconds: float = 10.0) -> None:
        self._optimistic_until = self._now() + seconds

    def _heat_request_age(self) -> float | None:
        """Return how long ago heat was requested, if still waiting for the device.

        Returns:
            float | None: Seconds since the request, or None when there is no
            request or HEAT_REFUSAL_WINDOW_S has passed.
        """
        if self._heat_requested_at is None:
            return None
        age = self._now() - self._heat_requested_at
        if age >= HEAT_REFUSAL_WINDOW_S:
            self._clear_heat_request()
            return None
        return age

    def _start_heat_request(self) -> None:
        """Start waiting for the device to confirm a heat request.

        Schedules a poll just after the grace period, since the device may
        not push its state over MQTT once the cloud's stale echoes are done.
        """
        self._clear_heat_request()
        self._heat_requested_at = self._now()
        self._cancel_heat_check = async_call_later(
            self.hass, HEAT_REFUSAL_CHECK_S, self._async_check_heat
        )

    def _clear_heat_request(self) -> None:
        """Stop waiting for a heat request and cancel its scheduled poll."""
        self._heat_requested_at = None
        if self._cancel_heat_check is not None:
            self._cancel_heat_check()
            self._cancel_heat_check = None

    async def _async_check_heat(self, _now: datetime) -> None:
        """Poll the device to see whether it started heating.

        Args:
            _now: Time the check was scheduled for (unused).
        """
        self._cancel_heat_check = None
        _LOGGER.debug("%s: checking that heating started", self.coordinator.device_name)
        await self.coordinator.async_refresh()

    def _heat_refused_issue_id(self) -> str:
        """Return the ID of this device's heat refused repair issue.

        Returns:
            str: The issue ID, unique per device.
        """
        return f"{ISSUE_HEAT_REFUSED}_{self.coordinator.id}"

    def _check_heat_refusal(self) -> bool:
        """Detect a device that stays out of heat mode after being asked to heat.

        blueair_api stores the requested main mode as soon as the cloud accepts
        the command, so the entity shows heat until the device reports back.
        Some heaters, such as a US T10i, then report fan-only or cool again
        because they do not allow heating to be started remotely. Without this
        check the entity silently drops back to that mode (issue #268).

        Returns:
            bool: True when the device refused heat, so the caller shows the
            device's state instead of the optimistic one.
        """
        hvac = self._coordinator_hvac_mode()
        age = self._heat_request_age()
        if hvac == HVACMode.HEAT:
            # The stored request reads as heat too; only a later report proves it.
            if self._heat_refused_issue_raised and age is None:
                ir.async_delete_issue(self.hass, DOMAIN, self._heat_refused_issue_id())
                self._heat_refused_issue_raised = False
            return False
        if (
            age is None
            or age < HEAT_REFUSAL_GRACE_S
            or hvac not in (HVACMode.FAN_ONLY, HVACMode.COOL)
        ):
            return False

        self._clear_heat_request()
        # Stop showing the requested state so later device reports apply too.
        self._optimistic_until = 0.0
        _LOGGER.warning(
            "%s reported %s after being asked to heat; the device may not allow "
            "heating to be started remotely",
            self.coordinator.device_name,
            hvac,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._heat_refused_issue_id(),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_HEAT_REFUSED,
            translation_placeholders={"device_name": self.coordinator.device_name},
        )
        self._heat_refused_issue_raised = True
        return True

    def _coordinator_hvac_mode(self) -> HVACMode | None:
        if self.coordinator.is_on is False:
            return HVACMode.OFF

        main_mode = _safe_int(self.coordinator.main_mode)
        if main_mode == MAIN_MODE_PURIFY:
            return HVACMode.FAN_ONLY
        if main_mode == MAIN_MODE_HUMIDIFY and self.coordinator.hum_sub_mode is not NotImplemented:
            # Humidify is fan-only only on a device that reports hum_sub_mode.
            # A T10i / T20i that happens to report 5 stays unknown, as before.
            return HVACMode.FAN_ONLY
        if main_mode == 1:
            return HVACMode.HEAT
        if main_mode == 2:
            return HVACMode.COOL
        return None

    def _coordinator_fan_mode(self, hvac: HVACMode | None) -> str | None:
        if hvac == HVACMode.FAN_ONLY:
            if self._reports_humidify_fan():
                if _safe_int(self.coordinator.hum_sub_mode) == HUM_SUB_MODE_AUTO:
                    return FanMode.AUTO.value
                speed = self.coordinator.fan_speed
                if speed in (None, NotImplemented):
                    speed = self.coordinator.fan_speed_0
                return _fan_mode_from_speed(speed)
            if _safe_int(self.coordinator.ap_sub_mode) == 2:
                return FanMode.AUTO.value
            return _fan_mode_from_speed(self.coordinator.fan_speed_0)

        if hvac == HVACMode.HEAT:
            if _safe_int(self.coordinator.heat_sub_mode) == 2:
                return FanMode.AUTO.value
            return _fan_mode_from_speed(self.coordinator.heat_fan_speed)

        if hvac == HVACMode.COOL:
            return _fan_mode_from_speed(self.coordinator.cool_fan_speed)

        return None

    def _coordinator_target_temperature(self, hvac: HVACMode | None) -> float | None:
        if hvac != HVACMode.HEAT:
            return None
        raw = self.coordinator.heat_temp
        if raw in (None, NotImplemented):
            return None
        try:
            return float(raw)
        except TypeError, ValueError:
            return None

    def _remember_last_fan_mode(self, hvac: HVACMode | None, fan: str | None) -> None:
        if fan in (None, NotImplemented):
            return

        if hvac == HVACMode.FAN_ONLY:
            self._last_fan_mode_fan_only = fan
        elif hvac == HVACMode.COOL:
            self._last_fan_mode_cool = fan if fan != FanMode.AUTO.value else FanMode.STEP1.value
        elif hvac == HVACMode.HEAT:
            self._last_fan_mode_heat = fan

    def _apply_from_coordinator(self, *, force: bool = False) -> None:
        hvac = self._coordinator_hvac_mode()
        fan = self._coordinator_fan_mode(hvac)
        tgt = self._coordinator_target_temperature(hvac)

        self._attr_native_current_temperature = self.coordinator.temperature
        self._attr_current_humidity = self.coordinator.humidity

        self._remember_last_fan_mode(hvac, fan)

        if force or not self._is_optimistic():
            self._attr_hvac_mode = hvac
            self._attr_fan_mode = fan
            self._attr_native_target_temperature = tgt
            self._optimistic_hvac_mode = None
            self._optimistic_fan_mode = None
            self._optimistic_target_temperature = None
            self._update_supported_features()
            return

        if self._optimistic_hvac_mode is not None and hvac == self._optimistic_hvac_mode:
            self._attr_hvac_mode = hvac
            self._optimistic_hvac_mode = None
            self._update_supported_features()

        if self._optimistic_fan_mode is not None and fan == self._optimistic_fan_mode:
            self._attr_fan_mode = fan
            self._optimistic_fan_mode = None

        if (
            self._optimistic_target_temperature is not None
            and tgt is not None
            and abs(tgt - self._optimistic_target_temperature) < 0.01
        ):
            self._attr_native_target_temperature = tgt
            self._optimistic_target_temperature = None

    @property
    def native_temperature_unit(self) -> str:
        """Return the temperature unit."""
        raw = self.coordinator.temperature_unit
        try:
            unit = int(raw) if raw not in (None, NotImplemented) else None
        except TypeError, ValueError:
            unit = None
        return UnitOfTemperature.CELSIUS if unit == 0 else UnitOfTemperature.FAHRENHEIT

    @property
    def fan_modes(self) -> list[str]:
        """Return the list of supported fan modes."""
        steps = [
            FanMode.STEP1.value,
            FanMode.STEP2.value,
            FanMode.STEP3.value,
            FanMode.STEP4.value,
        ]
        if self.hvac_mode == HVACMode.COOL:
            return steps
        return [FanMode.AUTO.value, *steps]

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        if self.hvac_mode != HVACMode.HEAT:
            return None
        return self._attr_native_target_temperature

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        return self._attr_fan_mode

    def _handle_coordinator_update(self) -> None:
        """Follow the device's latest state, flagging a refused heat request."""
        refused = self._check_heat_refusal()
        self._apply_from_coordinator(force=refused)
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending heat check and remove the heat refused repair issue."""
        self._clear_heat_request()
        if self._heat_refused_issue_raised:
            ir.async_delete_issue(self.hass, DOMAIN, self._heat_refused_issue_id())
            self._heat_refused_issue_raised = False
        await super().async_will_remove_from_hass()

    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        await self.coordinator.set_running(True)

    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        self._clear_heat_request()
        await self.coordinator.set_running(False)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        # A new request replaces any heat request still waiting for the device.
        self._clear_heat_request()
        if hvac_mode == HVACMode.OFF:
            self._start_optimistic()
            self._attr_hvac_mode = HVACMode.OFF
            self._optimistic_hvac_mode = HVACMode.OFF
            self._attr_fan_mode = None
            self._optimistic_fan_mode = None
            self._attr_native_target_temperature = None
            self._optimistic_target_temperature = None
            self._update_supported_features()
            self.async_write_ha_state()
            await self.coordinator.set_running(False)
            return

        mode_map: dict[HVACMode, int] = {
            HVACMode.FAN_ONLY: MAIN_MODE_PURIFY,
            HVACMode.HEAT: 1,
            HVACMode.COOL: 2,
        }
        mode = mode_map.get(hvac_mode)
        if mode is None:
            return

        self._start_optimistic()
        self._attr_hvac_mode = hvac_mode
        self._optimistic_hvac_mode = hvac_mode

        if hvac_mode != HVACMode.HEAT:
            self._attr_native_target_temperature = None
            self._optimistic_target_temperature = None
        else:
            seeded = self._coordinator_target_temperature(HVACMode.HEAT)
            if seeded is not None:
                self._attr_native_target_temperature = seeded

        self._update_supported_features()
        self.async_write_ha_state()

        # Each command updates the entity from the device, which remembers the
        # device's stored speed for the new mode; read the fan modes to resume
        # before sending any.
        last_fan_mode_fan_only = self._last_fan_mode_fan_only
        last_fan_mode_cool = self._last_fan_mode_cool

        if not self.coordinator.is_on:
            await self.coordinator.set_running(True)

        await self.coordinator.set_main_mode(mode)

        if hvac_mode == HVACMode.HEAT:
            self._start_heat_request()
            self._remember_last_fan_mode(HVACMode.HEAT, FanMode.AUTO.value)
            self._optimistic_fan_mode = FanMode.AUTO.value
            self._attr_fan_mode = FanMode.AUTO.value
            self.async_write_ha_state()
            await self.coordinator.set_heat_sub_mode(2)
            return

        if hvac_mode == HVACMode.FAN_ONLY:
            desired = last_fan_mode_fan_only or FanMode.AUTO.value
            self._optimistic_fan_mode = desired
            self._attr_fan_mode = desired
            self.async_write_ha_state()

            if desired == FanMode.AUTO.value:
                await self.coordinator.set_ap_sub_mode(2)
                return

            speed = FAN_SPEED_BY_STEP.get(desired)
            if speed is None:
                return

            await self.coordinator.set_ap_sub_mode(1)
            await self.coordinator.set_fan_speed_0(speed)
            return

        if hvac_mode == HVACMode.COOL:
            desired = last_fan_mode_cool or FanMode.STEP1.value
            if desired == FanMode.AUTO.value:
                desired = FanMode.STEP1.value

            self._remember_last_fan_mode(HVACMode.COOL, desired)
            self._optimistic_fan_mode = desired
            self._attr_fan_mode = desired
            self.async_write_ha_state()

            speed = FAN_SPEED_BY_STEP.get(desired, FAN_SPEED_BY_STEP[FanMode.STEP1.value])
            await self.coordinator.set_cool_sub_mode(1)
            await self.coordinator.set_cool_fan_speed(speed)
            return

    def _reports_humidify_fan(self) -> bool:
        """Return whether this climate device is humidifying with hum_sub_mode.

        Returns:
            bool: True when the device reports ``hum_sub_mode`` and ``main_mode`` 5.
        """
        return (
            self.coordinator.hum_sub_mode is not NotImplemented
            and _safe_int(self.coordinator.main_mode) == MAIN_MODE_HUMIDIFY
        )

    def _humidify_fan_only(self) -> bool:
        """Return whether fan-only is currently the 2-in-1 Pro humidify mode.

        Returns:
            bool: True when HVAC fan-only is showing humidify ``main_mode`` 5.
        """
        return self.hvac_mode == HVACMode.FAN_ONLY and self._reports_humidify_fan()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set the fan mode."""
        self._start_optimistic()

        if fan_mode == FanMode.AUTO.value:
            if self.hvac_mode == HVACMode.COOL:
                return

            self._attr_fan_mode = FanMode.AUTO.value
            self._optimistic_fan_mode = FanMode.AUTO.value
            self.async_write_ha_state()

            match self.hvac_mode:
                case HVACMode.FAN_ONLY:
                    self._remember_last_fan_mode(HVACMode.FAN_ONLY, FanMode.AUTO.value)
                    if self._humidify_fan_only():
                        await self.coordinator.set_hum_sub_mode(HUM_SUB_MODE_AUTO)
                    else:
                        await self.coordinator.set_ap_sub_mode(2)
                case HVACMode.HEAT:
                    self._remember_last_fan_mode(HVACMode.HEAT, FanMode.AUTO.value)
                    await self.coordinator.set_heat_sub_mode(2)
            return

        speed = FAN_SPEED_BY_STEP.get(fan_mode)
        if speed is None:
            return

        match self.hvac_mode:
            case HVACMode.FAN_ONLY:
                self._remember_last_fan_mode(HVACMode.FAN_ONLY, fan_mode)
                if self._humidify_fan_only():
                    await self.coordinator.set_hum_sub_mode(HUM_SUB_MODE_FAN)
                    await self.coordinator.set_fan_speed(speed)
                else:
                    await self.coordinator.set_ap_sub_mode(1)
                    await self.coordinator.set_fan_speed_0(speed)
            case HVACMode.HEAT:
                self._remember_last_fan_mode(HVACMode.HEAT, fan_mode)
                await self.coordinator.set_heat_sub_mode(1)
                await self.coordinator.set_heat_fan_speed(speed)
            case HVACMode.COOL:
                self._remember_last_fan_mode(HVACMode.COOL, fan_mode)
                await self.coordinator.set_cool_sub_mode(1)
                await self.coordinator.set_cool_fan_speed(speed)

        self._attr_fan_mode = fan_mode
        self._optimistic_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        if self.hvac_mode != HVACMode.HEAT:
            return

        temp_c = float(temperature)
        temp_c = max(MIN_TEMP_C, min(MAX_TEMP_C, temp_c))

        self._start_optimistic()
        self._attr_native_target_temperature = temp_c
        self._optimistic_target_temperature = temp_c
        self.async_write_ha_state()

        await self.coordinator.set_heat_temp(temp_c)
