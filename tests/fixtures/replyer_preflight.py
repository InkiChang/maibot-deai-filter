"""P1-05: run only inside a disposable, offline MaiBot v1.4.5 instance."""
import asyncio
import hashlib
import json
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


def check_sources():
    from sys import flags
    if flags.optimize or version("maibot-plugin-sdk") != "2.23.0":
        raise RuntimeError("unexpected runtime")
    expected = {
        "chat/replyer/maisaka_generator_base.py": "c5b068afa59cf9ab090c74dfdb189a31111378eeb5ddb4ee68715907626b55f8",
        "maisaka/builtin_tool/reply.py": "99def941490846735be3b163a109b1c9f85bfa7eeb776bfb75f0d6624da45aa9",
        "maisaka/chat_loop_service.py": "95fac04fc042e7be288085307c78108718f3f6c958a0ab4e09d3efa87aa1ae7b",
        "plugin_runtime/host/hook_dispatcher.py": "f2915286d7a5fa1fde00db5416340e5dd7801ed1b5dc69d77b5065417bd76e3e",
    }
    for name, digest in expected.items():
        assert hashlib.sha256((Path('/MaiMBot/src') / name).read_bytes()).hexdigest() == digest


async def probe(name, action, *, mode="blocking", policy="skip"):
    from src.chat.replyer import maisaka_generator_base as gen
    from src.desktop_pet.service import desktop_pet_service
    from src.maisaka.builtin_tool.reply import _build_reply_failure
    from src.maisaka.chat_loop_service import register_maisaka_hook_specs
    from src.plugin_runtime.host.component_registry import ComponentRegistry
    from src.plugin_runtime.host.hook_spec_registry import HookSpecRegistry
    from src.plugin_runtime.host.hook_dispatcher import HookDispatcher

    hook = "maisaka.replyer." + name
    specs = HookSpecRegistry()
    register_maisaka_hook_specs(specs)
    spec = specs.get_hook_spec(hook)
    assert spec.allow_abort and spec.allow_blocking and spec.default_timeout_ms == 6000
    registry = ComponentRegistry(specs)
    registry.register_plugin_components("synthetic.probe", [{"name": "handler", "component_type": "HOOK_HANDLER",
        "metadata": {"hook": hook, "mode": mode, "order": "early", "error_policy": policy,
                     "timeout_ms": 25 if action == "timeout" else 1000}}])
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    results = {}
    class Supervisor:
        group_name = "external"
        component_registry = registry
        async def invoke_plugin(self, method, pid, component, args, timeout_ms=None):
            assert args["hook_name"] == hook
            entered.set()
            if action in ("wait", "timeout"):
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
                return SimpleNamespace(payload={"action": "continue"})
            return SimpleNamespace(payload={"action": action, "custom_result": {"reason": "synthetic"}})
    dispatcher = HookDispatcher(hook_spec_registry=specs)
    class Manager:
        async def invoke_hook(self, hook_name, **kwargs):
            results[hook_name] = await dispatcher.invoke_hook(hook_name, supervisors=[Supervisor()], **kwargs)
            return results[hook_name]
    counts = {"client": 0, "transport_boundary": 0}
    class Model:
        def __init__(self, **kwargs):
            self.task_name = kwargs['task_name']
        async def generate_response_with_context(self, *, context_factory, options):
            counts["client"] += 1
            await context_factory(self)
            counts["transport_boundary"] += 1
            raise RuntimeError("synthetic_transport_boundary")
    replyer = gen.BaseMaisakaReplyGenerator(llm_client_cls=Model, load_prompt_func=None)
    replyer._get_runtime_manager = lambda: Manager()
    replyer._resolve_prompt_profile = lambda *args: "mai_replier"
    replyer._resolve_enable_visual_message = lambda *args: True
    replyer._build_generation_messages = lambda **kw: []
    async def generate():
        return await replyer.generate_reply_with_context(stream_id="synthetic", chat_history=[])
    try:
        with patch.object(desktop_pet_service, 'notify_thinking', new_callable=AsyncMock), \
                patch('src.common.runtime_loop.run_on_main_loop', side_effect=lambda coro: coro), \
                patch.object(gen.global_config.debug, 'save_maisaka_reasoning', False):
            task = asyncio.create_task(generate())
            try:
                await asyncio.wait_for(entered.wait(), 4)
                if action == 'wait':
                    assert not task.done() and counts['transport_boundary'] == 0
                    release.set()
                ok, result = await asyncio.wait_for(task, 4)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        aborted = mode == 'blocking' and (action == 'abort' or (action == 'timeout' and policy == 'abort'))
        assert not ok and results[hook].aborted == aborted
        if aborted:
            assert result.error_code == 'plugin_aborted'
            details = result.error_details['hook_abort']
            assert details['hook_name'] == hook and details['handler_name'] == 'synthetic.probe.handler'
            if action == 'abort':
                assert details['reason'] == 'synthetic'
            receipt = _build_reply_failure(None, '', result.error_code, details['reason'], {}, details)
            assert not receipt.success and receipt.structured_content['error_code'] == 'plugin_aborted'
            assert counts == {'client': int(name == 'before_model_request'), 'transport_boundary': 0}
        else:
            assert result.error_message == 'synthetic_transport_boundary'
            assert counts == {'client': 1, 'transport_boundary': 1}
        if action == 'timeout':
            assert cancelled.is_set() and results[hook].errors
    finally:
        await dispatcher.stop()


async def main():
    check_sources()
    passed = []
    for name in ('before_request', 'before_model_request'):
        for action, mode, policy in [('abort', 'blocking', 'skip'), ('abort', 'observe', 'skip'),
                                     ('defer', 'blocking', 'skip'), ('wait', 'blocking', 'skip'),
                                     ('timeout', 'blocking', 'skip'), ('timeout', 'blocking', 'abort')]:
            await probe(name, action, mode=mode, policy=policy)
            passed.append(f'{name}:{action}:{mode}:{policy}')
    print('P105_PASS ' + json.dumps(passed))


if __name__ == '__main__':
    asyncio.run(main())
