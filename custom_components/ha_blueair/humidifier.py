"""Support for Blueair humidifiers."""

from __future__ import annotations

from asyncio import sleep
import logging
from typing import Any

from homeassistant.components.humidifier import HumidifierDeviceClass, HumidifierEntity
from homeassistant.components.humidifier.const import MODE_AUTO, MODE_SLEEP, HumidifierEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BlueairConfigEntry
from .const import (
    AP_SUB_MODE_AUTO,
    AP_SUB_MODE_MANUAL,
    AP_SUB_MODE_NIGHT,
    DOMAIN,
    HUM_SUB_MODE_AUTO,
    HUM_SUB_MODE_FAN,
    HUM_SUB_MODE_NIGHT,
    HUM_SUB_MODE_SKIN,
    MAIN_MODE_HUMIDIFY,
    MAIN_MODE_PURIFY,
    MODE_FAN_SPEED,
    MODE_SKIN,
)
from .coordinator import BlueairUpdateCoordinator
from .coordinator_device_aws import BlueairUpdateCoordinatorDeviceAws
from .entity import BlueairEntity, async_setup_entry_helper

_LOGGER = logging.getLogger(__name__)

# Commands go to Blueair's cloud API; send one at a time.
PARALLEL_UPDATES = 1

# Firmware resets humsubmode to Auto after entering humidify. The owner's
# bug report measured that reset at about 1.5-1.7 s, so wait 2.0 s before
# writing the intended humidify sub-mode.
_HUMIDIFY_SETTLE_SECONDS = 2.0
_PRO_MIN_HUMIDITY = 30
_PRO_MAX_HUMIDITY = 80
_PRO_HUMIDIFY_MODES: dict[int, str] = {
    HUM_SUB_MODE_FAN: MODE_FAN_SPEED,
    HUM_SUB_MODE_AUTO: MODE_AUTO,
    HUM_SUB_MODE_NIGHT: MODE_SLEEP,
    HUM_SUB_MODE_SKIN: MODE_SKIN,
}
# Purify apsubmode values that map onto the matching humidify sub-mode.
_PRO_PURIFY_TO_HUMIDIFY_FAN: dict[int, int] = {
    AP_SUB_MODE_MANUAL: HUM_SUB_MODE_FAN,
    AP_SUB_MODE_AUTO: HUM_SUB_MODE_AUTO,
    AP_SUB_MODE_NIGHT: HUM_SUB_MODE_NIGHT,
}
_PRO_HUMIDIFY_MODE_VALUES: dict[str, int] = {
    mode: value for value, mode in _PRO_HUMIDIFY_MODES.items()
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlueairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Blueair humidifier from config entry."""
    async_setup_entry_helper(
        hass,
        config_entry,
        async_add_entities,
        entity_classes=[
            BlueairAwsHumidifier,
            BlueairAwsComboHumidifier,
        ],
    )


class BlueairAwsHumidifier(BlueairEntity[BlueairUpdateCoordinatorDeviceAws], HumidifierEntity):
    """Controls a standalone humidifier, or humidify modes on a 2-in-1 Pro.

    Standalone humidifiers toggle master power. The 2-in-1 Pro keeps the
    purifier running: humidify is ``main_mode`` 5, and turning the humidifier
    off writes purify-only (``main_mode`` 0) instead of standby.
    """

    @classmethod
    def is_implemented(cls, coordinator: BlueairUpdateCoordinator) -> bool:
        """Return whether the coordinator supports this entity."""
        # Standalone humidifiers and the 2-in-1 Pro. DH3i-style combo devices
        # expose a dedicated ``humidifier_mode`` and are handled by
        # BlueairAwsComboHumidifier so that turning humidification off does
        # not power down the purifier.
        return (
            isinstance(coordinator, BlueairUpdateCoordinatorDeviceAws)
            and coordinator.auto_regulated_humidity is not NotImplemented
            and coordinator.humidifier_mode is NotImplemented
        )

    def __init__(self, coordinator: BlueairUpdateCoordinatorDeviceAws) -> None:
        """Initialize the humidifier."""
        self._attr_device_class = HumidifierDeviceClass.HUMIDIFIER
        self._attr_supported_features = HumidifierEntityFeature.MODES
        if self._coordinator_is_two_in_one_pro(coordinator):
            self._attr_min_humidity = _PRO_MIN_HUMIDITY
            self._attr_max_humidity = _PRO_MAX_HUMIDITY
            self._attr_available_modes = [
                MODE_FAN_SPEED,
                MODE_AUTO,
                MODE_SLEEP,
                MODE_SKIN,
            ]
        else:
            self._attr_available_modes = [
                MODE_AUTO,
                MODE_SLEEP,
                MODE_FAN_SPEED,
            ]
        super().__init__("Humidifier", coordinator, "humidifier")

    @staticmethod
    def _coordinator_is_two_in_one_pro(coordinator: BlueairUpdateCoordinatorDeviceAws) -> bool:
        """Return whether this coordinator is a 2-in-1 Pro humidifier.

        Args:
            coordinator: AWS device coordinator.

        Returns:
            bool: True when the device reports ``hum_sub_mode`` and has no
            independent combo ``humidifier_mode``.
        """
        return (
            coordinator.hum_sub_mode is not NotImplemented
            and coordinator.humidifier_mode is NotImplemented
        )

    @property
    def _is_two_in_one_pro(self) -> bool:
        """Return whether this entity is controlling a 2-in-1 Pro."""
        return self._coordinator_is_two_in_one_pro(self.coordinator)

    @property
    def mode(self) -> str | None:
        """Return the current mode."""
        if self._is_two_in_one_pro:
            if not self.is_on:
                return None
            hum_sub_mode = self.coordinator.hum_sub_mode
            if hum_sub_mode in (None, NotImplemented):
                return None
            return _PRO_HUMIDIFY_MODES.get(int(hum_sub_mode))
        if self.coordinator.night_mode is True:
            return MODE_SLEEP
        if self.coordinator.fan_auto_mode is True:
            return MODE_AUTO
        if self.is_on:
            return MODE_FAN_SPEED
        return None

    @property
    def is_on(self) -> bool | None:
        """Return whether the device is on."""
        if self._is_two_in_one_pro:
            return (
                self.coordinator.is_on is True and self.coordinator.main_mode == MAIN_MODE_HUMIDIFY
            )
        return self.coordinator.is_on

    @property
    def target_humidity(self) -> float | None:
        """Return the target humidity."""
        return self.coordinator.auto_regulated_humidity

    @property
    def current_humidity(self) -> float | None:
        """Return the current humidity."""
        return self.coordinator.humidity

    async def _async_power_on_if_off(self) -> None:
        """Power the device on when it is in standby."""
        if self.coordinator.is_on is False:
            await self.coordinator.set_running(True)

    def _purify_fan_carryover(self) -> tuple[int, int | None] | None:
        """Return the humidify fan mode that matches the current purify fan mode.

        Returns:
            tuple[int, int | None] | None: Humidify sub-mode and, for manual
            fan, the speed to restore. None when the purify mode cannot be
            carried over.
        """
        ap_sub_mode = self.coordinator.ap_sub_mode
        if ap_sub_mode in (None, NotImplemented):
            return None
        try:
            purify_mode = int(ap_sub_mode)
        except TypeError, ValueError:
            return None
        hum_sub_mode = _PRO_PURIFY_TO_HUMIDIFY_FAN.get(purify_mode)
        if hum_sub_mode is None:
            return None
        if hum_sub_mode != HUM_SUB_MODE_FAN:
            return hum_sub_mode, None
        fan_speed = self.coordinator.fan_speed
        if fan_speed in (None, NotImplemented):
            return hum_sub_mode, None
        try:
            return hum_sub_mode, int(fan_speed)
        except TypeError, ValueError:
            return hum_sub_mode, None

    async def _async_enter_humidify(self, *, settle: bool) -> None:
        """Power on if needed and switch the 2-in-1 Pro into humidify.

        Args:
            settle: Wait for firmware to finish resetting ``humsubmode``
                after entering humidify from another main mode.
        """
        await self._async_power_on_if_off()
        if self.coordinator.main_mode != MAIN_MODE_HUMIDIFY:
            await self.coordinator.set_main_mode(MAIN_MODE_HUMIDIFY)
            if settle:
                await sleep(_HUMIDIFY_SETTLE_SECONDS)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        if self._is_two_in_one_pro:
            await self.coordinator.set_main_mode(MAIN_MODE_PURIFY)
            return
        await self.coordinator.set_running(False)

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the entity on."""
        if self._is_two_in_one_pro:
            entering = self.coordinator.main_mode != MAIN_MODE_HUMIDIFY
            carried = self._purify_fan_carryover() if entering else None
            # Firmware resets humsubmode to Auto after entering humidify, so
            # wait that out before restoring the purify fan mode.
            await self._async_enter_humidify(settle=entering)
            if carried is not None:
                hum_sub_mode, fan_speed = carried
                await self.coordinator.set_hum_sub_mode(hum_sub_mode)
                if fan_speed is not None:
                    await self.coordinator.set_fan_speed(fan_speed)
            return
        await self.coordinator.set_running(True)

    async def async_set_mode(self, mode: str) -> None:
        """Set the mode."""
        if self._is_two_in_one_pro:
            value = _PRO_HUMIDIFY_MODE_VALUES.get(mode)
            if value is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_mode",
                    translation_placeholders={"mode": mode},
                )
            await self._async_enter_humidify(settle=True)
            await self.coordinator.set_hum_sub_mode(value)
            return
        if mode == MODE_AUTO:
            # This mode doesn't apply when off
            await self.coordinator.set_night_mode(False)
            await self.coordinator.set_fan_auto_mode(True)
            await self.coordinator.set_running(True)
        elif mode == MODE_SLEEP:
            # This mode doesn't apply when off
            await self.coordinator.set_night_mode(True)
            await self.coordinator.set_fan_auto_mode(False)
            await self.coordinator.set_running(True)
        elif mode == MODE_FAN_SPEED:
            # This mode doesn't apply when off
            await self.coordinator.set_fan_auto_mode(False)
            await self.coordinator.set_night_mode(False)
            await self.coordinator.set_running(True)
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_mode",
                translation_placeholders={"mode": mode},
            )

    async def async_set_humidity(self, humidity: int) -> None:
        """Set the humidity level.

        Sets Humidifier to 'On' to comply with hass requirements, and sets mode to
        Auto since this is the only mode in which the target humidity is used.
        """
        if self._is_two_in_one_pro:
            clamped = max(_PRO_MIN_HUMIDITY, min(_PRO_MAX_HUMIDITY, int(humidity)))
            await self.coordinator.set_auto_regulated_humidity(clamped)
            await self._async_enter_humidify(settle=True)
            if self.coordinator.hum_sub_mode != HUM_SUB_MODE_AUTO:
                await self.coordinator.set_hum_sub_mode(HUM_SUB_MODE_AUTO)
            return
        await self.coordinator.set_auto_regulated_humidity(humidity)
        await self.coordinator.set_fan_auto_mode(True)
        await self.async_turn_on()


class BlueairAwsComboHumidifier(BlueairEntity[BlueairUpdateCoordinatorDeviceAws], HumidifierEntity):
    """Controls humidification on a 2-in-1 Purify+Humidify device (e.g. DH3i).

    On these devices humidification is a sub-function of the purifier, toggled
    via ``humidifier_mode`` independently of the device's master power (``standby``).
    Powering the purifier on/off and selecting its operating mode is handled by
    the fan entity, so this entity intentionally exposes only humidification
    on/off plus the target humidity (no modes).
    """

    @classmethod
    def is_implemented(cls, coordinator: BlueairUpdateCoordinator) -> bool:
        """Return whether the coordinator supports this entity."""
        return (
            isinstance(coordinator, BlueairUpdateCoordinatorDeviceAws)
            and coordinator.humidifier_mode is not NotImplemented
        )

    def __init__(self, coordinator: BlueairUpdateCoordinatorDeviceAws) -> None:
        """Initialize the combo humidifier."""
        self._attr_device_class = HumidifierDeviceClass.HUMIDIFIER
        self._attr_supported_features = HumidifierEntityFeature(0)
        super().__init__("Humidifier", coordinator, "humidifier")

    @property
    def is_on(self) -> bool | None:
        """Return whether the device is on."""
        return self.coordinator.humidifier_mode

    @property
    def target_humidity(self) -> float | None:
        """Return the target humidity."""
        return self.coordinator.auto_regulated_humidity

    @property
    def current_humidity(self) -> float | None:
        """Return the current humidity."""
        return self.coordinator.humidity

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self.coordinator.set_humidifier_mode(False)

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the entity on."""
        await self.coordinator.set_humidifier_mode(True)

    async def async_set_humidity(self, humidity: int) -> None:
        """Set the target humidity and ensure humidification is on."""
        await self.coordinator.set_auto_regulated_humidity(humidity)
        await self.async_turn_on()
