"""Offline tests for allowlisted private-message capture and worker lifecycle."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_plugin  # installs the minimal SDK stub and imports plugin.py


class MemoryCapturePluginTests(unittest.IsolatedAsyncioTestCase):
    def message(self, **changes):
        msg = {
            "platform": "weixin_clawbot",
            "account_id": "test-account",
            "session_id": "wx:owner-1:private",
            "message_id": "m-1",
            "group_info": None,
            "message_info": {"group_info": None, "user_info": {"user_id": "owner-1"}},
            "raw_message": [{"type": "text", "data": {"text": "我喜欢喝茶"}}],
        }
        msg.update(changes)
        return msg

    def plugin(self, enabled=True):
        inst = test_plugin.mod.DeAiFilterPlugin()
        inst.config = {
            "memory_capture": {
                "enabled": enabled,
                "model_task_name": "memory_extract",
                "owner_account_id": "test-account",
                "owner_user_id": "owner-1",
                "allowed_targets": ["wx:owner-1:private"],
                "max_queue": 2,
            },
        }
        return inst

    async def test_default_config_is_disabled(self):
        inst = test_plugin.mod.DeAiFilterPlugin()
        inst.config = test_plugin.CONFIG
        inst._start_capture_worker()
        self.assertIsNone(inst._capture_queue)
        self.assertIsNone(inst._capture_worker)

    async def test_only_allowlisted_private_text_enters_worker_and_stays_pending(self):
        inst = self.plugin()
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=self.fake_generate))
        inst._start_capture_worker()
        await inst.capture_private_message(self.message())
        self.assertEqual(inst._capture_queue.queue.qsize(), 1)
        await inst._capture_queue.process_one()
        candidates = list(inst._capture_store._items.values())
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].status, "pending")
        self.assertEqual(candidates[0].evidence_quotes, ("我喜欢喝茶",))
        await inst.on_unload()

    async def fake_generate(self, **kwargs):
        self.assertEqual(kwargs["task_name"], "memory_extract")
        self.assertEqual(kwargs["temperature"], 0)
        return {"success": True, "response": json.dumps({"candidates": [{
            "domain": "user_fact", "fact": "用户喜欢喝茶", "quote": "我喜欢喝茶",
        }]}, ensure_ascii=False)}

    async def test_rejects_group_media_and_non_allowlisted_session(self):
        inst = self.plugin()
        inst._start_capture_worker()
        await inst.capture_private_message(self.message(group_info={"group_id": "g"}))
        await inst.capture_private_message(self.message(raw_message=[{"type": "image", "data": "x"}]))
        await inst.capture_private_message(self.message(session_id="other"))
        self.assertEqual(inst._capture_queue.queue.qsize(), 0)
        await inst.on_unload()

    async def test_invalid_identity_rejected_before_reading_body(self):
        class UnreadBody(dict):
            def get(self, key, *args):
                if key == "raw_message":
                    raise AssertionError("read body of unauthorized event")
                return super().get(key, *args)
        inst = self.plugin()
        inst._start_capture_worker()
        try:
            for changes in ({"platform": "other"}, {"account_id": "other"}, {"session_id": "other"},
                            {"account_id": None}, {"message_id": ""}, {"group_id": "g"},
                            {"is_group": True}, {"is_private": False}, {"is_picture": True},
                            {"message_info": {"group_info": None, "user_info": {"user_id": "other"}}},
                            {"message_info": {"user_info": {"user_id": "owner-1"}}},
                            {"message_info": {"user_info": {"user_id": "owner-1"}, "group_info": {}}}):
                with self.subTest(changes=changes):
                    await inst.capture_private_message(UnreadBody(self.message(**changes)))
                    self.assertTrue(inst._capture_queue.queue.empty())
        finally:
            await inst.on_unload()

    async def test_incomplete_or_multi_session_binding_never_starts_worker(self):
        for changes in ({"owner_account_id": ""}, {"owner_user_id": None},
                        {"owner_user_id": " owner-1"}, {"allowed_targets": ["a", "b"]},
                        {"allowed_targets": "s"}):
            with self.subTest(changes=changes):
                inst = self.plugin()
                inst.config["memory_capture"].update(changes)
                await inst.on_load()
                self.assertIsNone(inst._capture_queue)
                self.assertIsNone(inst._capture_worker)
                self.assertIsNone(inst._candidate_viewer)
                await inst.on_unload()

    async def test_rebinding_same_session_drops_previous_candidates(self):
        inst = self.plugin()
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=self.fake_generate))
        await inst.on_load()
        try:
            await inst.capture_private_message(self.message())
            await asyncio.wait_for(inst._capture_queue.queue.join(), 1)
            self.assertEqual(inst._capture_store.count(), 1)
            inst.config["memory_capture"]["owner_account_id"] = "other-account"
            await inst.on_config_update("self", {}, "next")
            self.assertEqual(inst._capture_store.count(), 0)
            await inst.capture_private_message(self.message())
            self.assertTrue(inst._capture_queue.queue.empty())
        finally:
            await inst.on_unload()

    async def test_queue_is_bounded_and_drops_overflow(self):
        inst = self.plugin()
        inst._start_capture_worker()
        await inst.capture_private_message(self.message(message_id="m-1"))
        await inst.capture_private_message(self.message(message_id="m-2"))
        await inst.capture_private_message(self.message(message_id="m-3"))
        self.assertEqual(inst._capture_queue.queue.qsize(), 2)
        await inst.on_unload()

    async def test_config_update_restarts_or_disables_worker(self):
        inst = self.plugin()
        inst._start_capture_worker()
        first = inst._capture_worker
        await inst.on_config_update("self", {}, "2")
        self.assertTrue(first.cancelled())
        self.assertIsNotNone(inst._capture_worker)
        inst.config["memory_capture"]["enabled"] = False
        second = inst._capture_worker
        await inst.on_config_update("self", {}, "3")
        self.assertTrue(second.cancelled())
        self.assertIsNone(inst._capture_worker)
        await inst.on_unload()

    async def test_unload_cancels_worker_and_discards_queued_text(self):
        inst = self.plugin()
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=self.fake_generate))
        inst._start_capture_worker()
        await inst.capture_private_message(self.message())
        worker = inst._capture_worker
        await inst.on_unload()
        self.assertTrue(worker.cancelled())
        self.assertIsNone(inst._capture_queue)
        self.assertEqual(inst._capture_store.count(), 0)


    async def test_changed_live_binding_rejects_already_queued_message(self):
        inst = self.plugin()
        generate = AsyncMock(side_effect=self.fake_generate)
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=generate))
        await inst.on_load()
        try:
            await inst.capture_private_message(self.message())
            # Config is visible before its lifecycle callback runs.
            inst.config["memory_capture"].update(owner_user_id="owner-2", model_task_name="new-task")
            await asyncio.wait_for(inst._capture_queue.queue.join(), 1)
            generate.assert_not_awaited()
            self.assertEqual(inst._capture_store.count(), 0)
        finally:
            await inst.on_unload()

    async def test_revoke_before_viewer_cleanup_await(self):
        inst = self.plugin()
        generate = AsyncMock(side_effect=self.fake_generate)
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=generate))
        await inst.on_load()
        entered, release = asyncio.Event(), asyncio.Event()
        async def stop():
            entered.set()
            await release.wait()
        with patch.object(inst, '_stop_candidate_viewer', side_effect=stop):
            task = asyncio.create_task(inst.on_config_update('self', {}, 'next'))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                self.assertIsNone(inst._capture_queue)
                await inst.capture_private_message(self.message())
                generate.assert_not_awaited()
            finally:
                release.set()
                await asyncio.wait_for(task, 1)
        await inst.on_unload()

    async def test_inflight_result_discarded_even_if_model_ignores_cancel(self):
        inst = self.plugin()
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def late(**kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            return await self.fake_generate(**kwargs)
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=late))
        await inst.on_load()
        worker = inst._capture_worker
        try:
            await inst.capture_private_message(self.message())
            await asyncio.wait_for(entered.wait(), 1)
            # Same owner: the store survives this update, so a late write is observable.
            inst.config['memory_capture']['model_task_name'] = 'new-task'
            with patch.object(test_plugin.mod, 'CAPTURE_STOP_GRACE', 0.01):
                await asyncio.wait_for(inst.on_config_update('self', {}, 'next'), 1)
            self.assertTrue(cancelled.is_set())
            self.assertIsNone(inst._capture_worker)
            release.set()
            await asyncio.wait_for(worker, 1)
            self.assertEqual(inst._capture_store.count(), 0)
            await inst.on_config_update('self', {}, 'again')
            self.assertIsNotNone(inst._capture_worker)
        finally:
            release.set()
            await inst.on_unload()

    async def test_config_update_racing_unload_does_not_restart(self):
        inst = self.plugin()
        await inst.on_load()
        entered, release = asyncio.Event(), asyncio.Event()
        async def stop():
            entered.set()
            await release.wait()
        with patch.object(inst, '_stop_candidate_viewer', side_effect=stop):
            unload = asyncio.create_task(inst.on_unload())
            await asyncio.wait_for(entered.wait(), 1)
            update = asyncio.create_task(inst.on_config_update('self', {}, 'next'))
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(asyncio.gather(unload, update), 1)
        self.assertIsNone(inst._capture_worker)
        self.assertIsNone(inst._capture_queue)


    async def test_double_start_never_strands_a_second_worker(self):
        inst = self.plugin()
        await inst.on_load()
        try:
            first = inst._capture_worker
            # The synchronous entry point revokes the current worker; because the
            # cancelled task has not finished yet, it must NOT start a replacement.
            inst._start_capture_worker()
            self.assertIsNone(inst._capture_worker)
            await asyncio.wait_for(asyncio.gather(first, return_exceptions=True), 1)
            self.assertTrue(first.done())
            # Once the retired task is gone, a fresh start succeeds again.
            inst._start_capture_worker()
            second = inst._capture_worker
            self.assertIsNotNone(second)
            self.assertIsNot(first, second)
            self.assertFalse(second.done())
            live = [t for t in asyncio.all_tasks()
                    if getattr(t.get_coro(), '__name__', '') == '_run_capture_worker' and not t.done()]
            self.assertEqual(live, [second])
        finally:
            await inst.on_unload()

    async def test_concurrent_load_and_update_leaves_exactly_one_worker(self):
        inst = self.plugin()
        inst.config['memory_viewer'] = {'enabled': True, 'socket_path': '/tmp/synthetic.sock',
                                        'allowed_uids': [1000], 'allowed_gids': []}
        entered, release = asyncio.Event(), asyncio.Event()
        class BlockingViewer:
            def __init__(self, *args, **kwargs):
                pass
            async def start(self):
                entered.set()
                await release.wait()
            async def stop(self):
                pass
        with patch.object(test_plugin.mod, 'CandidateViewer', BlockingViewer):
            # First update blocks inside viewer start while holding the lifecycle lock.
            update = asyncio.create_task(inst.on_config_update('self', {}, 'first'))
            await asyncio.wait_for(entered.wait(), 1)
            load = asyncio.create_task(inst.on_load())
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(asyncio.gather(update, load), 2)
        try:
            live = [t for t in asyncio.all_tasks()
                    if getattr(t.get_coro(), '__name__', '') == '_run_capture_worker' and not t.done()]
            self.assertEqual(live, [inst._capture_worker])
            self.assertIsNotNone(inst._capture_worker)
        finally:
            await inst.on_unload()

    async def test_unload_racing_load_leaves_no_capturing_worker(self):
        inst = self.plugin()
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=self.fake_generate))
        await inst.on_load()
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow_stop():
            entered.set()
            await release.wait()
        order = []
        async def track(coro, name):
            await coro
            order.append(name)
        with patch.object(inst, '_stop_candidate_viewer', side_effect=slow_stop):
            unload = asyncio.create_task(track(inst.on_unload(), 'unload'))
            await asyncio.wait_for(entered.wait(), 1)
            load = asyncio.create_task(track(inst.on_load(), 'load'))
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(asyncio.gather(unload, load), 2)
        live = [t for t in asyncio.all_tasks()
                if getattr(t.get_coro(), '__name__', '') == '_run_capture_worker' and not t.done()]
        if order[-1] == 'unload':
            # unload wins: it must not leave anything able to capture.
            self.assertEqual(live, [])
            self.assertIsNone(inst._capture_queue)
        else:
            # load wins: exactly one live worker, and unload already finished.
            self.assertEqual(live, [inst._capture_worker])

    async def test_spontaneous_worker_failure_disables_capture_and_warns(self):
        inst = self.plugin()
        warnings = []
        logger = SimpleNamespace(warning=lambda *a, **k: warnings.append(a),
                                 info=lambda *a, **k: None)
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=self.fake_generate), logger=logger)
        async def boom(self_queue):
            raise RuntimeError("synthetic_worker_failure")
        with patch.object(test_plugin.mod.MemoryCaptureQueue, 'process_one', boom):
            await inst.on_load()
            for _ in range(3):
                await asyncio.sleep(0)
        self.assertIsNone(inst._capture_queue)
        self.assertIsNone(inst._capture_worker)
        joined = " ".join(str(a) for a in warnings)
        self.assertIn("RuntimeError", joined)
        self.assertNotIn("我喜欢喝茶", joined)  # never log message text
        await inst.capture_private_message(self.message())
        self.assertEqual(inst._capture_store.count(), 0)

    async def test_repeated_load_with_cancellation_resistant_worker_never_overlaps(self):
        """A worker that swallows CancelledError must not be replaced by a new one."""
        inst = self.plugin()
        started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []
        async def stubborn(**kwargs):
            calls.append(kwargs.get('task_name'))
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()   # resists cancellation until released
            return await self.fake_generate(**kwargs)
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=stubborn))
        await inst.on_load()
        old = inst._capture_worker
        try:
            await inst.capture_private_message(self.message())
            await asyncio.wait_for(started.wait(), 1)
            await asyncio.wait_for(inst.on_load(), 2)      # repeated load
            await inst.capture_private_message(self.message(message_id='m-2'))
            await asyncio.sleep(0.05)
            # Old call still in flight: a second one must not start.
            self.assertTrue(cancelled.is_set())
            self.assertEqual(len(calls), 1, f'overlapping model calls: {calls}')
            self.assertIsNone(inst._capture_queue)
            self.assertIsNone(inst._capture_worker)
        finally:
            release.set()
            await asyncio.wait_for(old, 1)
            await inst.on_unload()
        # Once the retired worker is gone the guard clears and capture can resume.
        await inst.on_load()
        try:
            self.assertIsNotNone(inst._capture_worker)
        finally:
            await inst.on_unload()

    async def test_load_holding_lock_then_concurrent_update_keeps_capture_alive(self):
        """A config update that lands while on_load is waiting must not be undone."""
        inst = self.plugin()
        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=self.fake_generate))
        await inst.on_load()
        first = inst._capture_worker
        # Hold the load's revoke/await window long enough for an update to slip in.
        with patch.object(test_plugin.mod, 'CAPTURE_STOP_GRACE', 0.3):
            load = asyncio.create_task(inst.on_load())
            await asyncio.sleep(0)
            update = asyncio.create_task(inst.on_config_update('self', {}, 'v2'))
            await asyncio.wait_for(asyncio.gather(load, update), 3)
        try:
            self.assertIsNotNone(inst._capture_worker, 'capture silently disabled')
            self.assertFalse(inst._capture_closed)
            live = [t for t in asyncio.all_tasks()
                    if getattr(t.get_coro(), '__name__', '') == '_run_capture_worker' and not t.done()]
            self.assertEqual(live, [inst._capture_worker])
            await inst.capture_private_message(self.message())
            self.assertFalse(inst._capture_queue.queue.empty())
        finally:
            await asyncio.gather(first, return_exceptions=True)
            await inst.on_unload()

    async def test_load_abandons_start_when_generation_moves_during_wait(self):
        """Generation recheck is reachable: `_change_capture` bumps it outside the lock.

        While `on_load` is parked inside `asyncio.wait`, a config update runs
        `_revoke_capture_worker()` before taking the lifecycle lock, which increments
        the generation. The load must then skip starting a worker, otherwise it would
        create one that the update immediately revokes, leaving capture disabled.
        """
        inst = self.plugin()
        await inst.on_load()
        original_wait = asyncio.wait
        bumped = []
        async def wait_observing_generation(tasks, timeout=None):
            # Exactly the window where an update bumps the generation without the lock.
            bumped.append(inst._capture_generation)
            inst._capture_generation += 1          # stands in for the concurrent update
            return await original_wait(tasks, timeout=timeout)
        asyncio.wait = wait_observing_generation
        try:
            await asyncio.wait_for(inst.on_load(), 3)
        finally:
            asyncio.wait = original_wait
        try:
            self.assertEqual(len(bumped), 1, 'load never reached the wait window')
            self.assertIsNone(inst._capture_worker, 'load overrode the newer generation')
        finally:
            await inst.on_unload()

if __name__ == "__main__":
    unittest.main()
