"""Simulate slow controllers and ambiguous HTTP results without hardware."""
import asyncio
from datetime import timedelta
import logging
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.innova import coordinator
from custom_components.innova.climate import InnovaEntity


class TestCoordinator(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        hass = Mock(loop=asyncio.get_running_loop())
        self.api = Mock(async_update=AsyncMock(return_value=True), power=False)
        self.unit = coordinator.InnovaCoordinator(
            hass, self.api, logging.getLogger(__name__), "test", timedelta(minutes=5)
        )
        self.send = AsyncMock(return_value=False)
        self.enterContext(patch.object(coordinator, "BACKOFF", (0.001,) * 3))
        self.enterContext(patch.object(coordinator, "uniform", return_value=0))

    async def command(self):
        await self.unit.command("power", self.send, lambda: self.api.power)

    async def test_reply_lost_after_apply(self):
        async def read():
            self.api.power = True
            return True

        self.api.async_update.side_effect = read
        await self.command()
        self.send.assert_awaited_once()

    async def test_late_apply_before_retry(self):
        reads = iter([False, True])

        async def read():
            self.api.power = next(reads)
            return True

        self.api.async_update.side_effect = read
        await self.command()
        self.send.assert_awaited_once()

    async def test_no_blind_resend(self):
        self.api.async_update.return_value = False
        with self.assertRaises(HomeAssistantError):
            await self.command()
        self.send.assert_awaited_once()
        self.assertFalse(self.unit.last_update_success)

    async def test_verified_mismatch(self):
        with self.assertRaises(HomeAssistantError):
            await self.command()
        self.assertEqual(self.send.await_count, 4)
        self.assertEqual(self.api.async_update.await_count, 7)

    async def test_optimistic_cache_is_not_proof(self):
        async def send(value):
            self.api.target_temperature = value
            return True

        async def read():
            self.api.target_temperature = 19
            return True

        self.api.set_temperature = AsyncMock(side_effect=send)
        self.api.async_update.side_effect = read
        entity = InnovaEntity.__new__(InnovaEntity)
        entity.coordinator = self.unit
        with self.assertRaises(HomeAssistantError):
            await entity.async_set_temperature(temperature=22)
        self.assertEqual(self.api.set_temperature.await_count, 4)

    async def test_shutdown_supersedes_power_on(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow():
            started.set()
            await release.wait()
            return False

        self.send.side_effect = slow
        first = asyncio.create_task(self.command())
        await started.wait()
        off = AsyncMock(return_value=True)
        second = asyncio.create_task(self.unit.command("power", off, lambda: True))
        await asyncio.sleep(0)
        off.assert_not_awaited()
        release.set()
        await asyncio.gather(first, second)
        self.send.assert_awaited_once()
        off.assert_awaited_once()

    async def test_poll_recovery_and_bounded_outage(self):
        await self.unit._async_update_data()
        self.api.async_update.side_effect = [False, True]
        self.assertIs(await self.unit._async_update_data(), self.api)
        self.assertEqual(self.unit.retries, 1)
        self.api.async_update.side_effect = None
        self.api.async_update.return_value = False
        with self.assertRaises(UpdateFailed):
            await self.unit._async_update_data()
        self.assertEqual(self.unit.consecutive_failures, 4)

    async def test_real_airleaf_lost_http_response(self):
        from aiohttp import ServerTimeoutError
        from innova_controls.innova import Innova

        def status(temp):
            data = {"success": True, "deviceType": "002", "RESULT": {"sp": temp}}
            return Mock(json=AsyncMock(return_value=data))

        session = Mock(
            get=AsyncMock(side_effect=[status(190), status(220)]),
            post=AsyncMock(side_effect=ServerTimeoutError()),
        )
        self.unit.innova = Innova(http_session=session, host="example.invalid")
        await self.unit._async_update_data()
        entity = InnovaEntity.__new__(InnovaEntity)
        entity.coordinator = self.unit
        await entity.async_set_temperature(temperature=22)
        session.post.assert_awaited_once()
        self.assertEqual(self.unit.innova.target_temperature, 22)

    async def test_overall_deadline(self):
        self.enterContext(patch.object(coordinator, "COMMAND_TIMEOUT", 0.01))
        self.send.side_effect = asyncio.Event().wait
        with self.assertRaises(HomeAssistantError):
            await self.command()
        self.assertFalse(self.unit._pending)
        self.assertFalse(self.unit._io.locked())
