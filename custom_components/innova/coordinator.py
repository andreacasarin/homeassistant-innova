"""Coordinate local requests to one Innova controller."""

import asyncio
from datetime import timedelta
import logging
from random import uniform

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from innova_controls.innova_device import InnovaDevice
from innova_controls.status import Status
from innova_controls.verified import Command, VerifiedClient

BACKOFF = (5, 15, 45)
RECOVERY_DELAYS = (30, 60, 120)
COMMAND_TIMEOUT = 150


async def _wait(event: asyncio.Event, seconds: float) -> None:
    """Wait for backoff to expire or a request to stop."""
    try:
        await asyncio.wait_for(event.wait(), seconds)
    except TimeoutError:
        pass


class InnovaCoordinator(DataUpdateCoordinator[Status]):
    def __init__(
        self,
        hass: HomeAssistant,
        api: VerifiedClient,
        logger: logging.Logger,
        name: str,
        update_interval: timedelta,
        entry: ConfigEntry,
    ):
        super().__init__(
            hass, logger, name=name, update_interval=update_interval, config_entry=entry
        )
        self.api = api
        self._io = asyncio.Lock()
        self._stopped = asyncio.Event()
        self._pending: dict[str, asyncio.Event] = {}
        self._recovery_delays = iter(RECOVERY_DELAYS)

    @property
    def innova(self) -> InnovaDevice:
        """Expose only the most recent confirmed device state."""
        return self.data.device

    async def async_shutdown(self) -> None:
        """Prevent new I/O and wake pending retries before unloading."""
        self._stopped.set()
        for event in self._pending.values():
            event.set()
        await super().async_shutdown()

    def _check_active(self) -> None:
        if self._stopped.is_set() or self.hass.is_stopping:
            raise asyncio.CancelledError

    async def _async_update_data(self) -> Status:
        """Retry routine polls, then let Home Assistant schedule single probes."""
        previous = self.data
        delays = BACKOFF if previous is not None and self.last_update_success else ()
        for delay in (0, *delays):
            if delay:
                await _wait(self._stopped, delay + uniform(0, 1))
            async with self._io:
                self._check_active()
                # A command may already have completed a GET during backoff.
                if self.data is not previous and self.last_update_success:
                    return self.data
                status = await self.api.read()
                self._check_active()
                if status is not None:
                    self._recovery_delays = iter(RECOVERY_DELAYS)
                    return status
        if previous is None:
            raise UpdateFailed("Innova connection issue")

        retry_after = next(self._recovery_delays, None)
        if (
            retry_after
            and self.update_interval
            and retry_after >= self.update_interval.total_seconds()
        ):
            retry_after = None
        message = "Innova connection issue"
        if delays:
            message += f" after {len(delays) + 1} attempts"
        raise UpdateFailed(message, retry_after=retry_after)

    async def async_command(self, key: str, command: Command) -> None:
        """Bound each action and supersede obsolete attempts for the same key."""
        self._check_active()
        if key in self._pending:
            self._pending[key].set()
        cancelled = self._pending[key] = asyncio.Event()
        previous = self.data

        def obsolete() -> bool:
            return cancelled.is_set() or self.hass.is_stopping

        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                for delay in (0, *BACKOFF):
                    if delay:
                        await _wait(cancelled, delay + uniform(0, 1))
                    if obsolete():
                        return
                    async with self._io:
                        if obsolete():
                            return
                        result = await self.api.attempt(
                            command, retry=bool(delay), cancelled=obsolete
                        )
                        if obsolete():
                            return
                        if result.status is not None:
                            self._recovery_delays = iter(RECOVERY_DELAYS)
                            self.async_set_updated_data(result.status)
                        if result.matches:
                            return
        except TimeoutError as err:
            if obsolete():
                return
            raise HomeAssistantError(f"Timed out verifying {key}") from err
        finally:
            if self._pending.get(key) is cancelled:
                del self._pending[key]

        # A rejected command alone does not mean the controller is offline.
        if self.data is previous:
            self.async_set_update_error(UpdateFailed("Innova connection issue"))
        raise HomeAssistantError(f"Could not verify {key}")
