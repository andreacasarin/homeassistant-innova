"""Exercise Home Assistant's refresh lifecycle without contacting a device."""

import asyncio
from datetime import timedelta
import logging
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.components.climate import HVACMode
from homeassistant.components.climate.const import FAN_LOW, PRESET_SLEEP, SWING_ON
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)

from innova_controls.verified import VerifiedClient

from custom_components import innova
from custom_components.innova import coordinator
from custom_components.innova.climate import InnovaEntity
from custom_components.innova.switch import (
    InnovaSchedulingSwitch,
    InnovaKeyboardLockSwitch,
)


def response(result=None, model="002"):
    data = {"success": result is not None, "deviceType": model, "RESULT": result}
    return Mock(status=200, read=AsyncMock(), json=AsyncMock(return_value=data))


def status(**fields):
    return response(
        {
            "ps": 1,
            "wm": 3,
            "sp": 210,
            "ta": 200,
            "tw": 300,
            "fn": 1,
            "kl": 0,
            "cm": 0,
            **fields,
        }
    )


def make_unit(session):
    session.request.side_effect = lambda method, *args, **kwargs: getattr(
        session, method.lower()
    )(*args, **kwargs)
    hass = Mock(loop=asyncio.get_running_loop(), is_stopping=False)
    entry = Mock(state=ConfigEntryState.SETUP_IN_PROGRESS, pref_disable_polling=False)
    return coordinator.InnovaCoordinator(
        hass,
        VerifiedClient(session, host="example.invalid"),
        logging.getLogger(__name__),
        "test",
        timedelta(seconds=600),
        entry,
    )


class TestPolling(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.http = Mock(get=AsyncMock(return_value=status()), post=AsyncMock())
        self.unit = make_unit(self.http)
        self.enterContext(patch.object(coordinator, "uniform", return_value=0.25))

    async def test_setup_defers_to_home_assistant(self):
        self.http.get.return_value = response()
        with self.assertRaises(ConfigEntryNotReady):
            await self.unit.async_config_entry_first_refresh()
        self.http.get.assert_awaited_once()
        self.assertIsNone(self.unit.last_exception.retry_after)

    async def test_transient_failure(self):
        await self.unit.async_config_entry_first_refresh()
        self.http.get.side_effect = [response(), status(sp=220)]
        with (
            patch.object(coordinator, "_wait") as wait,
            self.assertLogs(__name__, level="DEBUG") as logs,
        ):
            await self.unit.async_refresh()
        self.assertTrue(self.unit.last_update_success)
        self.assertIn("Poll recovered on attempt 2", "\n".join(logs.output))
        self.assertEqual(self.unit.innova.target_temperature, 22)
        self.assertEqual(wait.await_args.args[1], 5.25)

    async def test_bounded_outage_and_recovery(self):
        await self.unit.async_config_entry_first_refresh()
        entity = InnovaEntity(self.unit)
        self.http.get.side_effect = [response()] * 5 + [status()]
        with patch.object(coordinator, "_wait") as wait:
            await self.unit.async_refresh()
            self.assertFalse(entity.available)
            self.assertEqual(self.http.get.await_count, 5)
            await self.unit.async_refresh()
            self.assertFalse(entity.available)
            self.assertEqual(self.http.get.await_count, 6)
            await self.unit.async_refresh()
        self.assertTrue(entity.available)
        self.assertEqual(
            [a.args[1] for a in wait.await_args_list], [5.25, 15.25, 45.25]
        )

    async def test_outage_reschedules_one_read_and_logs_once(self):
        self.unit.update_interval = timedelta(seconds=180)
        await self.unit.async_config_entry_first_refresh()
        self.addCleanup(self.unit.async_add_listener(Mock()))
        self.http.get.return_value = response()
        loop = asyncio.get_running_loop()
        with (
            patch.object(coordinator, "_wait"),
            patch.object(loop, "call_at", wraps=loop.call_at) as schedule,
            self.assertLogs(__name__, level="WARNING") as logs,
        ):
            for delay in (30, 60, 120, 180, 180):
                schedule.reset_mock()
                await self.unit.async_refresh()
                self.assertFalse(self.unit.last_update_success)
                self.assertAlmostEqual(
                    schedule.call_args.args[0] - loop.time(), delay, delta=1.1
                )
        self.assertEqual(self.http.get.await_count, 1 + 4 + 4)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("4 attempts", logs.records[0].getMessage())

    async def test_short_interval_and_fresh_outage_after_recovery(self):
        self.unit.update_interval = timedelta(seconds=45)
        await self.unit.async_config_entry_first_refresh()
        self.http.get.side_effect = [response()] * 5 + [status()] + [response()] * 4
        with patch.object(coordinator, "_wait"):
            await self.unit.async_refresh()
            self.assertEqual(self.unit.last_exception.retry_after, 30)
            await self.unit.async_refresh()
            self.assertIsNone(self.unit.last_exception.retry_after)
            await self.unit.async_refresh()
            self.assertTrue(self.unit.last_update_success)
            await self.unit.async_refresh()
            self.assertEqual(self.unit.last_exception.retry_after, 30)

    async def test_poll_and_platforms_share_one_lock_per_entry(self):
        await self.unit.async_config_entry_first_refresh()
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_read(*args, **kwargs):
            started.set()
            await release.wait()
            return status()

        self.http.get.side_effect = slow_read
        writing, finish = asyncio.Event(), asyncio.Event()

        async def slow_write(*args, **kwargs):
            writing.set()
            await finish.wait()
            return status()

        self.http.post.side_effect = slow_write
        poll = asyncio.create_task(self.unit.async_refresh())
        await started.wait()
        climate = asyncio.create_task(InnovaEntity(self.unit).async_turn_on())
        switch = asyncio.create_task(InnovaSchedulingSwitch(self.unit).async_turn_off())
        await asyncio.sleep(0)
        self.http.post.assert_not_awaited()
        other = make_unit(Mock(get=AsyncMock(return_value=status())))
        await other.async_config_entry_first_refresh()
        release.set()
        await writing.wait()
        self.http.post.assert_awaited_once()
        finish.set()
        await asyncio.gather(poll, climate, switch)
        self.assertEqual(self.http.post.await_count, 2)

    async def test_backoff_allows_a_command(self):
        await self.unit.async_config_entry_first_refresh()
        self.http.get.side_effect = [response(), status()]
        self.http.post.return_value = status()
        started, release = asyncio.Event(), asyncio.Event()

        async def pause(*args):
            started.set()
            await release.wait()

        with patch.object(coordinator, "_wait", side_effect=pause):
            poll = asyncio.create_task(self.unit.async_refresh())
            await started.wait()
            await InnovaEntity(self.unit).async_turn_on()
            self.http.post.assert_awaited_once()
            release.set()
            await poll
        self.assertEqual(self.http.get.await_count, 3)
        self.assertTrue(self.unit.last_update_success)

    async def test_unload_during_backoff(self):
        await self.unit.async_config_entry_first_refresh()
        self.http.get.return_value = response()
        with patch.object(coordinator, "_wait", wraps=coordinator._wait) as wait:
            poll = asyncio.create_task(self.unit.async_refresh())
            await asyncio.sleep(0)
            wait.assert_awaited_once()
            await self.unit.async_shutdown()
            await poll
        self.assertEqual(self.http.get.await_count, 2)


def two_point_zero(**fields):
    return response(
        {"ps": 1, "wm": 0, "sp": 21, "t": 20, "fs": 3, "nm": 0, "fr": 7, **fields},
        model="001",
    )


class TestCommands(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.http = Mock(get=AsyncMock(), post=AsyncMock(return_value=status()))
        self.unit = make_unit(self.http)
        self.wait = self.enterContext(patch.object(coordinator, "_wait"))

    async def setup_device(self, initial, *reads):
        self.http.get.side_effect = [initial, *reads]
        await self.unit.async_config_entry_first_refresh()
        self.http.get.reset_mock()
        self.climate = InnovaEntity(self.unit)

    @property
    def posts(self):
        return [
            call.args[0].split("/v/1/")[-1] for call in self.http.post.await_args_list
        ]

    async def test_success_updates_existing_entities_from_one_get(self):
        from custom_components.innova.sensor import (
            InnovaAmbientSensor,
            InnovaWaterSensor,
        )

        await self.setup_device(status(), status(sp=225, ta=210, tw=305))
        ambient = InnovaAmbientSensor(self.unit)
        water = InnovaWaterSensor(self.unit)
        with self.assertNoLogs(__name__, level="INFO"):
            await self.climate.async_set_temperature(temperature=22.5)
        self.assertEqual(self.posts, ["set/setpoint"])
        self.assertEqual(self.http.post.await_args.kwargs["json"], {"temp": 225})
        self.http.get.assert_awaited_once()
        self.assertEqual(self.climate.native_target_temperature, 22.5)
        self.assertEqual(self.climate.native_current_temperature, 21)
        self.assertEqual(ambient.native_value, 21)
        self.assertEqual(water.native_value, 30.5)

    async def test_lost_reply_and_delayed_application(self):
        from aiohttp import ServerTimeoutError

        self.http.post.side_effect = ServerTimeoutError()
        await self.setup_device(status(), status(), status(sp=220))
        with self.assertLogs(__name__, level="DEBUG") as logs:
            await self.climate.async_set_temperature(temperature=22)
        self.assertIn("Verified temperature on attempt 2", "\n".join(logs.output))
        self.assertTrue(all(entry.levelno == logging.DEBUG for entry in logs.records))
        self.http.post.assert_awaited_once()
        self.assertEqual(self.http.get.await_count, 2)
        self.wait.assert_awaited_once()

    async def test_optimistic_cache_is_never_published(self):
        await self.setup_device(status(ps=0))
        started, release = asyncio.Event(), asyncio.Event()

        async def verify(*args, **kwargs):
            started.set()
            await release.wait()
            return status()

        self.http.get.side_effect = verify
        task = asyncio.create_task(self.climate.async_turn_on())
        await started.wait()
        self.assertFalse(self.unit.innova.power)
        release.set()
        await task
        self.assertTrue(self.unit.innova.power)

    async def test_rejection_with_confirmed_mismatch_is_bounded(self):
        self.http.post.return_value = response()
        await self.setup_device(status(), *[status()] * 7)
        with self.assertRaisesRegex(HomeAssistantError, "verify temperature"):
            await self.climate.async_set_temperature(temperature=22)
        self.assertEqual(self.http.post.await_count, 4)
        self.assertEqual(self.http.get.await_count, 7)
        self.assertTrue(self.climate.available)

    async def test_unknown_status_never_authorizes_a_resend(self):
        await self.setup_device(
            status(ps=0),
            response({}),
            response({"ta": 200, "sp": 220}),
            Mock(
                status=200,
                read=AsyncMock(),
                json=AsyncMock(return_value={"success": True, "RESULT": None}),
            ),
            status(ps="1"),
        )
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_turn_on()
        self.http.post.assert_awaited_once()
        self.assertFalse(self.climate.available)
        self.assertFalse(self.unit.innova.power)

    async def test_off_requires_explicit_power_state(self):
        await self.setup_device(status(), status(wm=99), response({}), status(ps=0))
        await self.climate.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual(self.http.get.await_count, 3)
        self.assertEqual(self.posts, ["power/off"])

    async def test_outage_and_recovery(self):
        self.http.post.return_value = response()
        await self.setup_device(status(), *[response()] * 4, status(ps=0))
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_turn_off()
        self.assertFalse(self.climate.available)
        self.http.post.assert_awaited_once()
        await self.unit.async_refresh()
        self.assertTrue(self.climate.available)
        self.assertEqual(self.climate.hvac_mode, HVACMode.OFF)

    async def test_command_outage_schedules_single_reads_until_recovery(self):
        self.unit.update_interval = timedelta(seconds=180)
        await self.setup_device(status(), *[response()] * 7, status(ps=0))
        self.addCleanup(self.unit.async_add_listener(Mock()))
        loop = asyncio.get_running_loop()
        with (
            patch.object(loop, "call_at", wraps=loop.call_at) as schedule,
            self.assertLogs(__name__, level="WARNING") as logs,
        ):
            with self.assertRaises(HomeAssistantError):
                await self.climate.async_turn_off()
            self.assertFalse(self.climate.available)
            for count, delay in enumerate((30, 60, 120, 180, 180), start=4):
                if count > 4:
                    schedule.reset_mock()
                    await self.unit.async_refresh()
                self.assertEqual(self.http.get.await_count, count)
                self.assertAlmostEqual(
                    schedule.call_args.args[0] - loop.time(), delay, delta=1.1
                )
        self.assertTrue(self.climate.available)
        self.assertEqual(self.posts, ["power/off"])
        self.assertEqual(len(logs.records), 1)

    async def test_another_failed_command_does_not_restart_recovery(self):
        await self.setup_device(status(), *[response()] * 9)
        self.addCleanup(self.unit.async_add_listener(Mock()))
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_turn_off()
        await self.unit.async_refresh()
        self.assertEqual(self.unit.last_exception.retry_after, 60)
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_turn_off()
        self.assertEqual(self.unit.last_exception.retry_after, 60)

    async def test_command_outage_respects_short_polling_interval(self):
        self.unit.update_interval = timedelta(seconds=15)
        await self.setup_device(status(), *[response()] * 4)
        self.addCleanup(self.unit.async_add_listener(Mock()))
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_turn_off()
        self.assertFalse(self.climate.available)
        self.assertIsNone(self.unit.last_exception.retry_after)

    async def test_command_failure_does_not_enable_disabled_polling(self):
        self.unit.config_entry.pref_disable_polling = True
        await self.setup_device(status(), *[response()] * 4)
        self.addCleanup(self.unit.async_add_listener(Mock()))
        with patch.object(self.unit, "_schedule_refresh") as schedule:
            with self.assertRaises(HomeAssistantError):
                await self.climate.async_turn_off()
            schedule.assert_not_called()
        self.assertFalse(self.climate.available)

    async def test_missing_optional_field_is_not_false(self):
        await self.setup_device(
            status(kl=1), *[response({"ps": 1, "ta": 190, "sp": 220})] * 4
        )
        switch = InnovaKeyboardLockSwitch(self.unit)
        with self.assertRaises(HomeAssistantError):
            await switch.async_turn_off()
        self.assertIsNone(switch.is_on)
        self.http.post.assert_awaited_once()
        self.assertTrue(self.climate.available)

    async def test_airleaf_switches_and_fan(self):
        await self.setup_device(
            status(), status(kl=1), status(kl=1, cm=1), status(fn=3)
        )
        await InnovaKeyboardLockSwitch(self.unit).async_turn_on()
        await InnovaSchedulingSwitch(self.unit).async_turn_on()
        await self.climate.async_set_fan_mode(FAN_LOW)
        self.assertEqual(
            self.posts, ["set/lock/on", "set/calendar/on", "set/function/min"]
        )

    async def test_off_supersedes_airleaf_mode_between_posts(self):
        await self.setup_device(status(ps=0, wm=5), status(ps=0))
        started, release = asyncio.Event(), asyncio.Event()

        async def send(*args, **kwargs):
            started.set()
            await release.wait()
            return status()

        self.http.post.side_effect = send
        heat = asyncio.create_task(self.climate.async_set_hvac_mode(HVACMode.HEAT))
        await started.wait()
        off = asyncio.create_task(self.climate.async_turn_off())
        await asyncio.sleep(0)
        self.assertEqual(self.posts, ["power/on"])
        release.set()
        await asyncio.gather(heat, off)
        self.assertEqual(self.posts, ["power/on", "power/off"])
        self.http.get.assert_awaited_once()

    async def test_airleaf_partial_mode_retries_only_missing_step(self):
        await self.setup_device(
            status(ps=0, wm=5), status(wm=5), status(wm=5), status(wm=3)
        )
        self.http.post.side_effect = [status(), response(), status()]
        await self.climate.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual(
            self.posts, ["power/on", "set/mode/heating", "set/mode/heating"]
        )

    async def test_two_point_zero_repairs_only_missing_fan_step(self):
        await self.setup_device(
            two_point_zero(),
            two_point_zero(nm=1),
            two_point_zero(nm=1),
            two_point_zero(nm=1, fs=1),
        )
        self.http.post.side_effect = [status(), response(), status()]
        await self.climate.async_set_preset_mode(PRESET_SLEEP)
        self.assertEqual(self.posts, ["set/feature/night", "set/fan", "set/fan"])
        self.assertEqual(self.climate.fan_mode, FAN_LOW)

    async def test_legacy_two_point_zero_and_swing(self):
        legacy = response({"ps": 1, "t": 20, "wm": 1, "sp": 21}, model=None)
        await self.setup_device(legacy, two_point_zero(fr=0), two_point_zero(sp=23))
        self.assertEqual(self.climate.hvac_mode, HVACMode.COOL)
        await self.climate.async_set_swing_mode(SWING_ON)
        await self.climate.async_set_temperature(temperature=23)
        self.assertEqual(self.posts, ["set/feature/rotation", "set/setpoint"])
        self.assertEqual(self.http.post.await_args.kwargs["data"], {"p_temp": 23})

    async def test_reject_unsupported_request_before_io(self):
        await self.setup_device(status())
        with self.assertRaises(ServiceValidationError):
            await self.climate.async_set_hvac_mode(HVACMode.DRY)
        with self.assertRaises(ServiceValidationError):
            await self.climate.async_set_temperature(temperature=40)
        self.http.post.assert_not_awaited()

    async def test_supersession_during_backoff_and_independent_setting(self):
        await self.setup_device(status(), status(), status(sp=220), status(fn=3))
        started = asyncio.Event()

        async def pause(event, delay):
            started.set()
            await event.wait()

        self.wait.side_effect = pause
        sleep = asyncio.create_task(self.climate.async_set_preset_mode(PRESET_SLEEP))
        await started.wait()
        await self.climate.async_set_temperature(temperature=22)
        self.assertFalse(sleep.done())
        await self.climate.async_set_fan_mode(FAN_LOW)
        await sleep
        self.assertEqual(
            self.posts, ["set/function/night", "set/setpoint", "set/function/min"]
        )

    async def test_unload_during_verification_does_not_publish(self):
        await self.setup_device(status())
        started, release = asyncio.Event(), asyncio.Event()

        async def read(*args, **kwargs):
            started.set()
            await release.wait()
            return status(ps=0)

        self.http.get.side_effect = read
        task = asyncio.create_task(self.climate.async_turn_off())
        await started.wait()
        await self.unit.async_shutdown()
        release.set()
        await task
        self.assertTrue(self.unit.innova.power)
        self.http.post.assert_awaited_once()

    async def test_external_cancellation_releases_lock(self):
        await self.setup_device(status(), status(), status(ps=0))
        started = asyncio.Event()

        async def pause(event, delay):
            started.set()
            await event.wait()

        self.wait.side_effect = pause
        task = asyncio.create_task(self.climate.async_turn_off())
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.climate.async_turn_off()
        self.assertFalse(self.unit.innova.power)

    async def test_deadline_includes_io_and_releases_lock(self):
        await self.setup_device(status(), status(ps=0))
        self.addCleanup(self.unit.async_add_listener(Mock()))
        self.http.post.side_effect = [status(), status()]

        async def hang(*args, **kwargs):
            await asyncio.Event().wait()

        self.http.get.side_effect = hang
        with patch.object(coordinator, "COMMAND_TIMEOUT", 0):
            with self.assertRaisesRegex(HomeAssistantError, "Timed out"):
                await self.climate.async_turn_off()
        self.assertFalse(self.climate.available)
        self.assertEqual(self.unit.last_exception.retry_after, 30)
        self.http.get.side_effect = [status(ps=0)]
        await self.climate.async_turn_off()
        self.assertTrue(self.climate.available)
        self.assertFalse(self.unit.innova.power)

    async def test_converted_temperature_is_verified_at_device_precision(self):
        await self.setup_device(status(), status(sp=220))
        await self.climate.async_set_temperature(temperature=(72 - 32) * 5 / 9)
        self.http.post.assert_awaited_once()
        self.assertEqual(self.http.post.await_args.kwargs["json"], {"temp": 220})

    async def test_lost_reply_but_applied_immediately(self):
        from aiohttp import ServerTimeoutError

        await self.setup_device(status(), status(ps=0))
        self.http.post.side_effect = ServerTimeoutError()
        await self.climate.async_turn_off()
        self.assertFalse(self.unit.innova.power)
        self.http.post.assert_awaited_once()
        self.http.get.assert_awaited_once()
        self.wait.assert_not_awaited()

    async def test_unrecognized_mode_is_not_a_confirmed_mismatch(self):
        await self.setup_device(status(wm=5), *[status(wm=99)] * 4)
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_set_hvac_mode(HVACMode.HEAT)
        self.assertIsNone(self.climate.hvac_mode)
        self.http.post.assert_awaited_once()

    async def test_mode_change_after_lost_power_reply(self):
        await self.setup_device(
            status(ps=0, wm=5), status(wm=5), status(wm=5), status(wm=3)
        )
        self.http.post.side_effect = [response(), status()]
        await self.climate.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual(self.posts, ["power/on", "set/mode/heating"])

    async def test_unload_and_reload_during_command_backoff(self):
        hass = self.unit.hass
        hass.data = {}
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        entry = Mock(
            state=ConfigEntryState.SETUP_IN_PROGRESS,
            entry_id="test",
            data={CONF_HOST: "example.invalid"},
            options={},
        )
        self.http.get.side_effect = [status(), status(), status(), status(ps=0)]
        self.enterContext(
            patch.object(innova, "async_get_clientsession", return_value=self.http)
        )
        await innova.async_setup_entry(hass, entry)
        old = hass.data["innova"]["test"]
        self.assertEqual(old.update_interval, timedelta(seconds=600))
        entry.options = {"scan_interval": 300}
        await innova._async_options_updated(hass, entry)
        self.assertEqual(old.update_interval, timedelta(seconds=300))
        hass.config_entries.async_forward_entry_setups.assert_awaited_once()
        started = asyncio.Event()

        async def pause(event, delay):
            started.set()
            await event.wait()

        self.wait.side_effect = pause
        pending = asyncio.create_task(InnovaEntity(old).async_turn_off())
        await started.wait()
        self.assertTrue(await innova.async_unload_entry(hass, entry))
        # HA runs the registered shutdown callback after a successful unload.
        entry.async_on_unload.assert_any_call(old.async_shutdown)
        await old.async_shutdown()
        await pending
        await innova.async_setup_entry(hass, entry)
        new = hass.data["innova"]["test"]
        self.assertIsNot(old, new)
        self.assertFalse(new.innova.power)
        self.http.post.assert_awaited_once()

    async def test_timeout_while_queued_sends_nothing(self):
        await self.setup_device(status())
        async with self.unit._io:
            with patch.object(coordinator, "COMMAND_TIMEOUT", 0):
                with self.assertRaisesRegex(HomeAssistantError, "Timed out"):
                    await self.climate.async_turn_off()
        self.http.post.assert_not_awaited()
        self.assertTrue(self.climate.available)

    async def test_invalid_setpoint_cannot_trigger_a_second_write(self):
        await self.setup_device(status(), *[status(sp=0)] * 4)
        with self.assertRaises(HomeAssistantError):
            await self.climate.async_set_temperature(temperature=22)
        self.http.post.assert_awaited_once()

    async def test_malformed_read_preserves_previous_measurement(self):
        from custom_components.innova.sensor import InnovaAmbientSensor

        await self.setup_device(
            status(),
            status(ta=None),
            status(ta=float("nan")),
            status(fn=99),
            two_point_zero(),
        )
        sensor = InnovaAmbientSensor(self.unit)
        await self.unit.async_refresh()
        self.assertFalse(sensor.available)
        self.assertEqual(sensor.native_value, 20)

    async def test_new_request_during_verification_discards_old_result(self):
        await self.setup_device(status(ps=0))
        started, release = asyncio.Event(), asyncio.Event()

        async def verify(*args, **kwargs):
            if not started.is_set():
                started.set()
                await release.wait()
                return status(ps=1)
            return status(ps=0)

        self.http.get.side_effect = verify
        observed = []
        remove = self.unit.async_add_listener(
            lambda: observed.append(self.unit.innova.power)
        )
        self.addCleanup(remove)
        on = asyncio.create_task(self.climate.async_turn_on())
        await started.wait()
        off = asyncio.create_task(self.climate.async_turn_off())
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(on, off)
        self.assertEqual(self.posts, ["power/on", "power/off"])
        self.assertEqual(observed, [False])
