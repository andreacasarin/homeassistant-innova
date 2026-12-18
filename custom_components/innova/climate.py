"""Climate entity definition for Innova 2.0 HVAC."""
from __future__ import annotations

from homeassistant.components.climate import (ClimateEntity,
                                              ClimateEntityFeature, HVACAction,
                                              HVACMode)
from homeassistant.components.climate.const import (FAN_AUTO, FAN_HIGH,
                                                    FAN_LOW, FAN_MEDIUM,
                                                    PRESET_NONE, PRESET_SLEEP,
                                                    SWING_OFF, SWING_ON)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (ATTR_TEMPERATURE, PRECISION_TENTHS,
                                 UnitOfTemperature)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from innova_controls.fan_speed import FanSpeed
from innova_controls.mode import Mode
from innova_controls.verified import Command

from .const import DOMAIN
from .coordinator import InnovaCoordinator
from .device_info import InnovaDeviceInfo

FAN_MAPPINGS = {
    FanSpeed.AUTO: FAN_AUTO,
    FanSpeed.LOW: FAN_LOW,
    FanSpeed.MEDIUM: FAN_MEDIUM,
    FanSpeed.HIGH: FAN_HIGH,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    """Add entities for passed config_entry in HA."""
    coordinator: InnovaCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([InnovaEntity(coordinator)])


class InnovaEntity(CoordinatorEntity[InnovaCoordinator], ClimateEntity):
    """Representation of an Innova AC Unit controls."""

    def __init__(self, coordinator: InnovaCoordinator):
        """Initialize the thermostat."""
        self._enable_turn_on_off_backwards_compatibility = False
        super().__init__(coordinator)
        self._device_info = InnovaDeviceInfo(self.coordinator.innova)

    @property
    def supported_features(self):
        """Return the list of supported features."""
        features: int = 0

        if self.coordinator.innova.supports_target_temp:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self.coordinator.innova.supports_swing:
            features |= ClimateEntityFeature.SWING_MODE
        if self.coordinator.innova.supports_fan:
            features |= ClimateEntityFeature.FAN_MODE
        if self.coordinator.innova.supports_preset:
            features |= ClimateEntityFeature.PRESET_MODE

        features |= ClimateEntityFeature.TURN_ON
        features |= ClimateEntityFeature.TURN_OFF

        return features

    @property
    def device_info(self) -> DeviceInfo:
        """Return a device description for device registry."""
        return self._device_info.device_info

    @property
    def icon(self) -> str | None:
        return "mdi:hvac"

    @property
    def name(self):
        """Return the name of the thermostat."""
        return self._device_info.name

    @property
    def unique_id(self):
        """Return the unique id of the unit"""
        return self._device_info.unique_id

    @property
    def precision(self):
        """Return the precision of the system."""
        return PRECISION_TENTHS

    @property
    def temperature_unit(self):
        """Return the unit of measurement."""
        return UnitOfTemperature.CELSIUS

    @property
    def current_temperature(self) -> float:
        """Return the current temperature."""
        return self.coordinator.innova.ambient_temp

    @property
    def target_temperature(self):
        """Return the temperature we try to reach."""
        return self.coordinator.innova.target_temperature

    @property
    def target_temperature_step(self) -> float | None:
        """Return the temperature step by which it can be increased/decreased."""
        return self.coordinator.innova.temperature_step

    @property
    def min_temp(self) -> float:
        return self.coordinator.innova.min_temperature

    @property
    def max_temp(self) -> float:
        return self.coordinator.innova.max_temperature

    @property
    def hvac_action(self):
        """Return the current state of the thermostat."""
        if not self.coordinator.innova.power:
            return HVACAction.OFF

        mode = self.coordinator.innova.mode
        if mode.is_heating:
            if self.current_temperature < self.target_temperature:
                return HVACAction.HEATING
            else:
                return HVACAction.IDLE
        if mode.is_cooling:
            if self.current_temperature > self.target_temperature:
                return HVACAction.COOLING
            else:
                return HVACAction.IDLE
        if mode.is_dehumidifying:
            return HVACAction.DRYING
        if mode.is_fan_only:
            return HVACAction.FAN
        if mode.is_auto:
            if self.current_temperature > self.target_temperature + 1:
                return HVACAction.COOLING
            elif self.current_temperature < self.target_temperature - 1:
                return HVACAction.HEATING
            else:
                return HVACAction.IDLE
        return None

    @property
    def hvac_mode(self):
        """Return the current state of the thermostat."""
        if not self.coordinator.innova.power:
            return HVACMode.OFF

        return _hvac_mode(self.coordinator.innova.mode)

    @property
    def hvac_modes(self):
        """Return available HVAC modes."""
        return [HVACMode.OFF, *self._supported_modes()]

    def _supported_modes(self) -> dict[HVACMode, Mode]:
        return {
            ha_mode: mode
            for mode in self.coordinator.innova.supported_modes
            if (ha_mode := _hvac_mode(mode)) is not None
        }

    @property
    def preset_modes(self) -> list[str] | None:
        return [PRESET_NONE, PRESET_SLEEP]

    @property
    def preset_mode(self) -> str | None:
        night = self.coordinator.data.night_mode
        if night is None:
            return None
        return PRESET_SLEEP if night else PRESET_NONE

    @property
    def fan_modes(self) -> list[str]:
        return [
            FAN_MAPPINGS[fan] for fan in self.coordinator.innova.supported_fan_speeds
        ]

    @property
    def fan_mode(self) -> str | None:
        return FAN_MAPPINGS.get(self.coordinator.data.fan_speed)

    @property
    def swing_modes(self) -> list[str]:
        return [SWING_OFF, SWING_ON]

    @property
    def swing_mode(self) -> str | None:
        rotation = self.coordinator.data.rotation
        if rotation is None:
            return None
        return SWING_ON if rotation else SWING_OFF

    async def async_set_hvac_mode(self, hvac_mode: str) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
            return
        mode = self._supported_modes().get(hvac_mode)
        if mode is None:
            raise ServiceValidationError(f"Unsupported HVAC mode: {hvac_mode}")
        await self.coordinator.async_command("power", Command.mode(mode))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in self.preset_modes:
            raise ServiceValidationError(f"Unsupported preset: {preset_mode}")
        await self.coordinator.async_command(
            "fan", Command.night(preset_mode == PRESET_SLEEP)
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if fan_mode not in self.fan_modes:
            raise ServiceValidationError(f"Unsupported fan mode: {fan_mode}")
        speed = next(speed for speed, name in FAN_MAPPINGS.items() if name == fan_mode)
        await self.coordinator.async_command("fan", Command.fan(speed))

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if (
            swing_mode not in self.swing_modes
            or not self.coordinator.innova.supports_swing
        ):
            raise ServiceValidationError(f"Unsupported swing mode: {swing_mode}")
        await self.coordinator.async_command(
            "swing", Command.rotation(swing_mode == SWING_ON)
        )

    async def async_set_temperature(self, **kwargs):
        """Set a target in degrees Celsius."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        if not self.min_temp <= temperature <= self.max_temp:
            raise ServiceValidationError(
                f"Unsupported target temperature: {temperature}"
            )
        await self.coordinator.async_command(
            "temperature", Command.temperature(temperature)
        )

    async def async_turn_on(self) -> None:
        await self.coordinator.async_command("power", Command.power(True))

    async def async_turn_off(self) -> None:
        await self.coordinator.async_command("power", Command.power(False))


def _hvac_mode(mode: Mode) -> HVACMode | None:
    if mode.is_cooling:
        return HVACMode.COOL
    if mode.is_heating:
        return HVACMode.HEAT
    if mode.is_dehumidifying:
        return HVACMode.DRY
    if mode.is_fan_only:
        return HVACMode.FAN_ONLY
    if mode.is_auto:
        return HVACMode.HEAT_COOL
    return None
