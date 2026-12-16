"""Connection health without network addresses or device identifiers."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    return {
        "last_success": coordinator.last_success,
        "last_read_seconds": coordinator.last_read_seconds,
        "consecutive_failures": coordinator.consecutive_failures,
        "retries": coordinator.retries,
        "last_error": coordinator.last_error,
    }
