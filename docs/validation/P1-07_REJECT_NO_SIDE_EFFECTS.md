# P1-07 被拒事件在本插件内零副作用

日期：2026-12-03

## 结论

被拒绝的入站事件在**本插件内**不调用模型、不触发候选存储的任何方法调用、不触碰捕获队列。证据是 4 项测试、28 个拒绝用例，并用 7 种注入副作用的方式反证测试不是空转。

**「零上下文注入」一项是结构性事实，不是测试结论。** 理由见下节，该判断在审查中被独立核实并保留。

## 为什么第三项不是测试结论

P1-07 的原表述是「零状态读取、零上下文注入、零模型调用」。前两项和第三项都有可观察目标，第二项没有：

- **零状态读取**：`MemoryStore` 的方法调用可记录。
- **零模型调用**：`ctx.llm.generate` 可计数。
- **零上下文注入**：需要存在「会把内容注入 Prompt 的路径」才有意义。

核对结果：`state_engine`、`candidate_scoring`、`candidate_intake`、`subq_client`、`candidate_viewer_cli` 均**未被 `plugin.py` 引用**；导入图中无 `importlib`/`__import__`/`exec`/`eval`；插件只有两个钩子，唯一的 Prompt 构造在 `_extract_memory_candidates`，只能经队列 worker 到达。

所以「被拒事件不注入上下文」现在**平凡成立**：不存在注入路径，自然无法注入。写成测试结论会让人误以为验证过一条真实路径。等 P3/P4/P5 引入注入实现后，这一项才具备可测性。

## 探针如何工作

- `RecordingStore` / `RecordingQueue` 用 `__getattr__` **统一记录每一个被命名的属性调用**，不是手写子集。这样将来给 store 加新方法，探针自动覆盖，不会静默漏掉。
- 记录发生在委派之前，所以任何命名调用（包括本测试未预期的）都会留下痕迹。
- **记录范围的已知限制**：`len()`/`bool()` 等走类型查找，绕过 `__getattr__`；`queue.queue` 返回裸 `asyncio.Queue`，其上调用不被记录。当前 `MemoryStore` 无 `__len__`/`__bool__`，故无实际影响。
- 拒绝用例同时把 `queue.store` 替换为记录型 store。活队列在构造时持有自己的 store 引用，若不替换，拒绝路径若写成 `queue.store.add(...)` 会同时躲过两个探针。
- 排空用固定的 `DRAIN_STEPS` 次 `sleep(0)`，不是单次让步——单次只能推进一个任务步，延迟任务会被漏判。

## 测试内容

`tests/test_p1_07_reject_no_side_effects.py`，4 项用例：

| 用例 | 断言 |
| --- | --- |
| `test_rejected_events_touch_nothing` | 28 个拒绝用例逐一验证：模型调用记录为空、store 方法调用记录为空、队列方法调用记录为空 |
| `test_rejection_before_queue_exists_still_touches_nothing` | 捕获未启用（无队列）时事件被拒，store 零调用、模型零调用 |
| `test_binding_changed_at_runtime_rejects_without_side_effects` | 运行时换绑后旧绑定事件被拒且零副作用 |
| `test_accepted_event_makes_every_probe_fire` | 对照：合法事件下**三个探针全部触发**，且逐条断言 `enqueue` 出现在队列记录、模型被调用一次、`add` 出现在 store 记录 |

最后一项是关键。前三项断言「什么都没发生」；如果不验证「同一套探针在有副作用时确实会变」，探针没接上也会让测试全绿。**本组测试两次栽在这里。** 第一版：`MemoryCaptureQueue` 在构造时持有 store，测试在 `on_load` 之后才替换插件字段，导致 `store.add` 从未被记录，而断言因被静默禁用没有暴露。第二版：修好了 store 探针，却没有把队列探针装进对照用例，文档却写着“三个探针全部触发”。现在对照用例同时安装三个探针，并各自显式断言；实测把队列探针故意改坏后，对照用例以 `queue probe never fired` 失败。

## 28 个拒绝用例

共 28 条。按类别：平台/账号/会话/用户不匹配；缺私聊判别键；`message_info` 非字典；`user_info` 非字典；群信息存在；顶层群 ID；`is_group` 真；`is_private` 假；`is_picture`/`is_emoji`/`is_notify` 标志；图片段；空 `raw_message`；`raw_message` 非列表；段本身非字典；段数据结构非法；空白文本；超 4000 字；空消息 ID；非字符串消息 ID；非字典输入；`None`。

其中 8 项是第一轮审查指出后补齐的（`is_private=False`、`is_emoji`、`is_notify`、`>4000`、空 `raw_message`、`message_id` 非字符串、`message_info` 非 dict、段数据非法）；另 3 项（`user_info` 非 dict、`raw_message` 非列表、段非 dict）是第二轮审查指出复合条件里的子条件未被单独隔离后补的；最后 3 项（`message_id` 超过 256、带首尾空白、含不可打印字符）是第三轮审查指出 `_valid_id` 内部子条件未隔离后补的。

## 反证：测试不是空转

在拒绝分支中注入副作用，重跑同一批测试。全部注入点均在 `envelope is None` 的返回之前：

| 注入 | 结果 |
| --- | --- |
| `ctx.llm.generate(...)` | 失败 28 项 |
| `_capture_store.count()` | 失败 28 项 |
| `_capture_store.pending_for_sessions(...)` | 失败 28 项 |
| `_capture_store.find_conflicts(...)` | 失败 28 项 |
| `_capture_store.purge_expired(...)`（写操作） | 失败 28 项 |
| `queue.clear()` | 失败 28 项 |
| `create_task(...)` 延迟一次再调模型 | 失败 28 项 |
| 无注入（基线） | 通过 |

前 3 种是上一版就能抓住的；后 4 种是上一版**漏掉**、经审查指出并修复后新增覆盖的。据此可确认探针覆盖面已从「3 个手写方法」扩展到「任意方法调用」。

## 边界

- 这是**插件内**断言。MaiBot 宿主在把事件交给插件前做了什么（会话规范化、历史写入等）不在范围内，不能据此声称整个入站链路零副作用。
- 本组用例把 `_capture_queue` 换成记录型代理后，`_run_capture_worker` 的循环条件 `while self._capture_queue is queue` 立即不成立，worker 会退出。因此**这些用例覆盖的是钩子入口的拒绝路径，不是活着的捕获管线**；对照用例通过显式调用 `process_one()` 补齐后半段。
- 变异反证是一组临时注入，未作为脚本入库；表中每个数字都可按同样方式在副本上重建，但仓库内没有一键复跑入口。
- 使用 SDK 桩与合成标识（`test-account`、`owner-1`、`wx:owner-1:private`）。未访问 NAS、生产、真实微信。
- 未覆盖：真实宿主是否重复投递同一事件、容器外副作用、宿主级日志。

## 复跑

```bash
.venv/bin/python -m unittest discover -s tests -p test_p1_07_reject_no_side_effects.py -v
```

预期 4 项通过。全套件 `discover -s tests` 为 171 项、168 通过、3 跳过（跳过的是 opt-in 的生命周期 E2E、Hook E2E 与本机 Docker 契约三项）。
