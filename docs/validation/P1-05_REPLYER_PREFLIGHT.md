# P1-05：取消一次生成，不等于暂缓并恢复回复

2026-11-30 在授权的临时禁网容器中运行[专用夹具](../../tests/fixtures/replyer_preflight.py)。启动时核对四个公开宿主源码文件的 SHA-256 和 `maibot-plugin-sdk==2.23.0`，宿主基线是 MaiBot `v1.4.5`，提交 `478f671e64467121fd3e39205c8d3507b5ce0bd6`。本次没有注册生产拦截插件。

## 两个调用位置

`maisaka.replyer.before_request` 在 Replyer 进入本次模型客户端前运行。`maisaka.replyer.before_model_request` 则在模型客户端的 context factory 中运行，已经开始构造请求。两个点均允许 blocking 和 abort，HookSpec 默认超时为 6000 ms；这不是可持久化的等待窗口。见[注册定义](https://github.com/Mai-with-u/MaiBot/blob/478f671e64467121fd3e39205c8d3507b5ce0bd6/src/maisaka/chat_loop_service.py#L292-L455)和[实际调用方](https://github.com/Mai-with-u/MaiBot/blob/478f671e64467121fd3e39205c8d3507b5ce0bd6/src/chat/replyer/maisaka_generator_base.py#L1137-L1167)。这两者都不是 P1-04 的断句后 Hook。

## 隔离实测：每个位置六种场景，共 12 项通过

| 场景 | 在两个位置的结果 |
| --- | --- |
| blocking 返回 `abort` | 生成结果中的 `hook_abort` 含 hook、处理器名和合成原因；单独调用回执构造函数，断言回执失败且错误码为 `plugin_aborted`。早期点的客户端入口计数为 0；后期点为 1，两者均未到达模拟传输边界。 |
| observe 返回 `abort` | 观察处理器确实运行，其返回值不能中止主流程。 |
| blocking 返回未知动作 `defer` | 当前调用未被推迟，继续到模拟传输边界。夹具未观察其他组件的队列或跨重启恢复。 |
| blocking 等待一个事件，再返回 continue | 放行前原协程未完成且传输边界计数为 0；放行后同一次调用继续。不是“先返回再恢复”。 |
| 超时，错误策略 SKIP | 用 25 ms 处理器超时触发；回调收到取消，分发记录错误，当前调用继续。 |
| 超时，错误策略 ABORT | 同一超时条件下当前生成失败，处理路径与 `plugin_aborted` 回执一致。 |

实际执行真实 HookSpec、ComponentRegistry、Dispatcher、Replyer 生成控制流和失败回执构造函数。Supervisor/IPC、提醒、历史、提示构造、模型客户端为测试替身。模拟客户端到达传输边界后刻意报错，以证明“已继续”而不调用任何模型。上层 reply 工具收到失败时选择失败回执而非发送，依据[调用方源码](https://github.com/Mai-with-u/MaiBot/blob/478f671e64467121fd3e39205c8d3507b5ce0bd6/src/maisaka/builtin_tool/reply.py#L698-L712)；未运行完整 Planner/发送链。不能由此推断整个入站事件零副作用、Planner 不会另起一轮、所有模型后端都没有准备成本或用户最终看到什么。

## 设计决定与复跑

本版本的 [Dispatcher 动作协议](https://github.com/Mai-with-u/MaiBot/blob/478f671e64467121fd3e39205c8d3507b5ce0bd6/src/plugin_runtime/host/hook_dispatcher.py) 只识别 continue/abort。没有在此 Hook 契约中找到暂缓凭据、持久队列、幂等恢复或跨重启交付保证。首版禁止将取消、sleep、超时或自行重放设计成静默暂缓；SubQ 的决策草案不是拦截授权。失败原因会进入回执，必须使用固定原因码，不得携带用户文本或身份值。

容器使用已有镜像、禁网、只读根文件系统、丢弃全部 capabilities、no-new-privileges、临时文件系统、无宿主数据挂载。通过标准输入运行夹具，仅导出场景结果；未使用真实会话、凭据内容、模型或微信消息。容器删除后核对临时资源不存在、生产容器状态前后一致。可在具有同版镜像的独立本机执行：

```bash
docker run --rm -i --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --no-healthcheck --memory 2g --cpus 2 --pids-limit 128 \
  --tmpfs /tmp:rw,size=128m --tmpfs /sandbox:rw,size=256m,mode=755 \
  -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/MaiMBot -e MAIBOT_INSTANCE_DIR=/sandbox/instance \
  -w /sandbox --entrypoint /MaiMBot/.venv/bin/python sengokucola/maibot:v1.4.5 - \
  < tests/fixtures/replyer_preflight.py
```

成功标记为 `P105_PASS` 和 12 个合成场景名。普通 unittest/CI 不自动连接 Docker 或 NAS 执行此夹具；不要将原始宿主输出提交到仓库。
