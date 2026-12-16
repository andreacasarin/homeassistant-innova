"""Coordinate polling and verified writes for one Innova controller."""
import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
import logging
from random import uniform

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from innova_controls.innova import Innova

BACKOFF = (5, 15, 45)
COMMAND_TIMEOUT = 150


class InnovaCoordinator(DataUpdateCoordinator[Innova]):
    def __init__(
        self,
        hass: HomeAssistant,
        innova: Innova,
        logger: logging.Logger,
        name: str,
        update_interval: timedelta,
        entry: ConfigEntry | None = None,
    ):
        super().__init__(hass, logger, name=name, update_interval=update_interval, config_entry=entry)
        self.innova = innova
        self._io = asyncio.Lock()
        self._pending: dict[str, asyncio.Event] = {}
        self.last_success: datetime | None = None
        self.last_read_seconds = 0.0
        self.consecutive_failures = 0
        self.retries = 0
        self.last_error: str | None = None

    async def _read(self) -> bool:
        start = self.hass.loop.time()
        success = await self.innova.async_update()
        self.last_read_seconds = round(self.hass.loop.time() - start, 3)
        if success:
            self.last_success = datetime.now(timezone.utc)
            self.consecutive_failures = 0
        else:
            self.consecutive_failures += 1
            self.last_error = "Status read failed"
        return success

    async def _async_update_data(self) -> Innova:
        # Keep setup and prolonged outages cheap. HA schedules the next poll.
        if self.last_success is None or not self.last_update_success:
            delays = (0,)
        else:
            delays = (0, *BACKOFF)
        for delay in delays:
            if delay:
                await asyncio.sleep(delay + uniform(0, 1))
                self.retries += 1
            async with self._io:
                if await self._read():
                    return self.innova
        raise UpdateFailed("Innova connection issue")

    def cancel_commands(self) -> None:
        for event in self._pending.values():
            event.set()

    async def command(
        self,
        key: str,
        send: Callable[[], Awaitable[bool]],
        matches: Callable[[], bool],
    ) -> None:
        """Only resend after a fresh read confirms a mismatch."""
        if key in self._pending:
            self._pending[key].set()
        cancelled = self._pending[key] = asyncio.Event()
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                for delay in (0, *BACKOFF):
                    if delay:
                        try:
                            await asyncio.wait_for(cancelled.wait(), delay + uniform(0, 1))
                            return
                        except TimeoutError:
                            self.retries += 1
                    async with self._io:
                        if cancelled.is_set():
                            return
                        if delay:
                            if not await self._read():
                                continue
                            self.async_set_updated_data(self.innova)
                            if cancelled.is_set() or matches():
                                return
                        # The library mutates cached state on acknowledgement.
                        # Only a separate status GET can confirm the result.
                        if not await send():
                            self.last_error = f"{key} command not acknowledged"
                        if cancelled.is_set():
                            return
                        if await self._read():
                            self.async_set_updated_data(self.innova)
                            if matches():
                                return
        except TimeoutError:
            self.last_error = f"{key} command timed out"
        finally:
            if self._pending.get(key) is cancelled:
                del self._pending[key]
        if cancelled.is_set():
            return
        if self.consecutive_failures:
            self.async_set_update_error(UpdateFailed("Innova connection issue"))
        self.last_error = f"Could not verify {key}"
        raise HomeAssistantError(self.last_error)
