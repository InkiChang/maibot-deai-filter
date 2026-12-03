"""P1-07: a rejected inbound event must leave no trace inside the plugin.

Three observable facts are checked for every rejection case:

* zero model calls      - the fake LLM client counts invocations;
* zero store activity   - the MemoryStore proxy records EVERY attribute call,
                          not a hand-written subset;
* zero queue activity   - the queue proxy records every named attribute call.

The proxies record a named method before delegating, so a new store method added
later is covered automatically instead of silently passing. Recorded coverage is
limited to named attribute access: ``len()``/``bool()`` and direct use of
``queue.queue`` (a bare ``asyncio.Queue``) bypass ``__getattr__`` and are not
observed.

An accepted-event contrast case proves the probes really fire: without it, a proxy
that never got wired up would make every assertion vacuously true.
"""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_plugin  # installs the minimal SDK stub and imports plugin.py

DRAIN_STEPS = 8


class RecordingStore:
    """Proxy for MemoryStore that records every called attribute name."""

    def __init__(self, inner):
        self._inner = inner
        self.calls = []

    def __getattr__(self, name):
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def recorded(*args, **kwargs):
            self.calls.append(name)
            return target(*args, **kwargs)

        return recorded


class RecordingQueue:
    """Proxy for MemoryCaptureQueue that records every called attribute name."""

    def __init__(self, inner):
        self._inner = inner
        self.calls = []

    def __getattr__(self, name):
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def recorded(*args, **kwargs):
            self.calls.append(name)
            return target(*args, **kwargs)

        return recorded


class RejectionSideEffectTests(unittest.IsolatedAsyncioTestCase):
    def build(self, *, capture_enabled=True):
        inst = test_plugin.mod.DeAiFilterPlugin()
        inst.config = {
            "memory_capture": {
                "enabled": capture_enabled,
                "model_task_name": "memory_extract",
                "owner_account_id": "test-account",
                "owner_user_id": "owner-1",
                "allowed_targets": ["wx:owner-1:private"],
                "max_queue": 4,
            },
        }
        self.model_calls = []

        async def generate(**kwargs):
            self.model_calls.append(kwargs.get("task_name"))
            return {"success": True, "response": json.dumps({"candidates": [{
                "domain": "user_fact", "fact": "用户喜欢喝茶", "quote": "我喜欢喝茶",
            }]}, ensure_ascii=False)}

        inst.ctx = SimpleNamespace(llm=SimpleNamespace(generate=generate))
        return inst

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

    async def drain(self):
        """Bounded drain: a single sleep(0) only advances one task step."""
        for _ in range(DRAIN_STEPS):
            await asyncio.sleep(0)

    async def assert_silent(self, store, queue, label):
        self.assertEqual(self.model_calls, [], f"{label}: model was called")
        self.assertEqual(store.calls, [], f"{label}: store touched: {store.calls}")
        self.assertEqual(queue.calls, [], f"{label}: queue touched: {queue.calls}")

    async def test_rejected_events_touch_nothing(self):
        cases = {
            # Envelope identity
            "wrong platform": {"platform": "other"},
            "wrong account": {"account_id": "other-account"},
            "wrong session": {"session_id": "wx:owner-1:other"},
            "wrong user": {"message_info": {"group_info": None,
                                            "user_info": {"user_id": "someone-else"}}},
            "missing private discriminator": {"message_info": {"user_info": {"user_id": "owner-1"}}},
            "message_info not a dict": {"message_info": "nope"},
            # Group / privacy discriminators
            "group info present": {"message_info": {"group_info": {"group_id": "g"},
                                                    "user_info": {"user_id": "owner-1"}}},
            "top-level group id": {"group_id": "g"},
            "is_group true": {"is_group": True},
            "is_private false": {"is_private": False},
            # Non-text payloads
            "picture flag": {"is_picture": True},
            "emoji flag": {"is_emoji": True},
            "notify flag": {"is_notify": True},
            "image segment": {"raw_message": [{"type": "image", "data": "x"}]},
            "empty raw list": {"raw_message": []},
            "malformed segment data": {"raw_message": [{"type": "text", "data": 42}]},
            "blank text": {"raw_message": [{"type": "text", "data": {"text": "   "}}]},
            "text too long": {"raw_message": [{"type": "text", "data": {"text": "字" * 4001}}]},
            # Identifiers
            "empty message id": {"message_id": ""},
            "non-string message id": {"message_id": 123},
            "message id too long": {"message_id": "m" * 257},
            "message id with outer spaces": {"message_id": " m-1 "},
            "message id not printable": {"message_id": "m-1\x00"},
            # Sub-conditions the earlier cases did not isolate
            "user_info not a dict": {"message_info": {"group_info": None, "user_info": "nope"}},
            "raw_message not a list": {"raw_message": "just text"},
            "segment not a dict": {"raw_message": ["just text"]},
            # Shapes that are not a message at all
            "not a dict": "not-a-message",
            "none": None,
        }
        for label, changes in cases.items():
            with self.subTest(case=label):
                inst = self.build()
                await inst.on_load()
                store, queue = RecordingStore(inst._capture_store), RecordingQueue(inst._capture_queue)
                inst._capture_store, inst._capture_queue = store, queue
                # The live queue holds its own store reference; rebind it too so a
                # rejection that reached `queue.store.<anything>` cannot slip past.
                patcher = patch.object(queue._inner, "store", store)
                patcher.start()
                try:
                    payload = changes if not isinstance(changes, dict) else self.message(**changes)
                    await inst.capture_private_message(payload)
                    await self.drain()
                    await self.assert_silent(store, queue, label)
                finally:
                    patcher.stop()
                    await inst.on_unload()

    async def test_rejection_before_queue_exists_still_touches_nothing(self):
        inst = self.build(capture_enabled=False)
        await inst.on_load()
        try:
            self.assertIsNone(inst._capture_queue)
            self.assertIsNone(inst._capture_worker)
            store = RecordingStore(inst._capture_store)
            inst._capture_store = store
            await inst.capture_private_message(self.message())
            await self.drain()
            self.assertEqual(self.model_calls, [])
            self.assertEqual(store.calls, [])
        finally:
            await inst.on_unload()

    async def test_binding_changed_at_runtime_rejects_without_side_effects(self):
        inst = self.build()
        await inst.on_load()
        store, queue = RecordingStore(inst._capture_store), RecordingQueue(inst._capture_queue)
        inst._capture_store, inst._capture_queue = store, queue
        try:
            inst.config["memory_capture"]["owner_user_id"] = "owner-2"
            await inst.capture_private_message(self.message())
            await self.drain()
            await self.assert_silent(store, queue, "stale binding")
        finally:
            await inst.on_unload()

    async def test_accepted_event_makes_every_probe_fire(self):
        """Contrast case: all three probes must fire, otherwise the suite is vacuous.

        Without this case a broken probe would make every `assert...calls == []`
        in the rejection tests pass while observing nothing. Each of the three
        probes is therefore asserted to fire on an accepted event:

        * queue probe   - "enqueue" appears in RecordingQueue.calls;
        * model probe   - model_calls has one entry;
        * store probe   - "add" appears in RecordingStore.calls.

        `MemoryCaptureQueue` captures the store in ``__init__``, so the store probe
        is installed by patching that attribute on the live queue object.
        """
        inst = self.build()
        await inst.on_load()
        inner = inst._capture_queue
        recording_store = RecordingStore(inner.store)
        recording_queue = RecordingQueue(inner)
        inst._capture_queue = recording_queue
        try:
            with patch.object(inner, "store", recording_store):
                await inst.capture_private_message(self.message())
                await asyncio.wait_for(inner.process_one(), 2)
            # Probe 1: the queue proxy observed the enqueue.
            self.assertIn("enqueue", recording_queue.calls, "queue probe never fired")
            # Probe 2: the fake model was called exactly once.
            self.assertEqual(self.model_calls, ["memory_extract"], "model probe never fired")
            # Probe 3: the store proxy observed the write.
            self.assertIn("add", recording_store.calls, "store probe never fired")
            self.assertGreater(recording_store._inner.count(), 0)
        finally:
            await inst.on_unload()


if __name__ == "__main__":
    unittest.main()
