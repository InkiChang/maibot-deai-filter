# P2-05 生产升级与部署记录（v1.4.5 → v1.4.9）

日期：2026-12-03

## 结论

生产实例已从 **MaiBot v1.4.5 升级到 v1.4.9**，并部署 HEAD `5202117` 时的仓库工作树（注：该提交只改文档与 `.gitignore`，未动插件代码；插件代码自 `7290929` 起未变）。容器运行正常，插件加载成功。

**这是一份「部署完成、验收未完成」的记录。** 真实微信收发验证尚未进行，需用户完成微信换绑后由真实对话触发。

## 一、P1 结论的跨版本有效性

初稿曾写「Hook 契约相同，故 P1-04/P1-05 结论继续有效」。**该推理不成立，已撤回。** HookSpec 只是契约元数据；P1-04 实测的执行顺序、位置、参数采纳、错误分层由实现代码承载。

按两个夹具**实际断言**的 8 个文件逐一比对（数据见 [`P2-05_UPGRADE_EVIDENCE.json`](P2-05_UPGRADE_EVIDENCE.json)）：

| 文件 | 归属 | v1.4.5 → v1.4.9 | 判定 |
| --- | --- | --- | --- |
| `maisaka/builtin_tool/context.py` | P1-04 | `80645bc18f158167` → 同 | **相同** |
| `chat/utils/utils.py` | P1-04 | `2c014b628cb13f9a` → 同 | **相同** |
| `plugin_runtime/host/hook_dispatcher.py` | P1-04 + P1-05 | `f2915286d7a5fa1f` → 同 | **相同** |
| `plugin_runtime/host/component_registry.py` | P1-04 | `682cfa60a6ecb102` → 同 | **相同** |
| `plugin_runtime/host/hook_spec_registry.py` | P1-04 | `4471369de6a4773d` → 同 | **相同** |
| `maisaka/chat_loop_service.py` | P1-04 + P1-05 | `95fac04fc042e7be` → `3d5d9ade1398a275` | **不同** |
| `chat/replyer/maisaka_generator_base.py` | P1-05 | `c5b068afa59cf9ab` → `9a8c9352f4302774` | **不同** |
| `maisaka/builtin_tool/reply.py` | P1-05 | `99def94149084673` → `c08799877e95b471` | **不同** |

**SDK 版本经实测未变**：两个镜像及运行中容器内 `maibot-plugin-sdk` 均为 `2.23.0`。

### 三个变化文件的核查

| 文件 | 差异行数 | 对 P1 关键符号的检索结果 |
| --- | --- | --- |
| `chat_loop_service.py` | 177 | 未命中 `after_split` / `transform_reply` / `merge` / `segment`（该组检索词只覆盖 **P1-04** 侧） |
| `maisaka_generator_base.py` | 382 | 未命中三个 Hook 名的调用结构改动；另确认 P1-05 依赖的 8 个符号在 1.4.9 中**全部存在**（见下） |
| `builtin_tool/reply.py` | 87 | 未命中 `hook_abort` / `_build_reply_failure` / `plugin_aborted` |

对 `maisaka_generator_base.py` 做了专门的调用点分析：两版中 `maisaka.replyer.before_request` 的实际调用均为 **1 处**，都在 `generate_reply_with_context` 内，传入的 **13 个关键字参数完全相同**（`attempt`/`extra_prompt`/`match_text`/`max_retries`/`model_name`/`reply_message_id`/`reply_reason`/`reply_tool_args`/`request_type`/`retry_count`/`selected_expression_ids`/`session_id`/`task_name`）。

**P1-05 依赖符号在 1.4.9 中的存在性**（于容器内 `grep -c` 计数，全部非零）：
`BaseMaisakaReplyGenerator=2`、`generate_reply_with_context=1`、`_get_runtime_manager=4`、`_resolve_prompt_profile=6`、`_resolve_enable_visual_message=2`、`_build_generation_messages=2`、`plugin_aborted=3`、`hook_abort=6`。

**未核的三处**：夹具还 patch `desktop_pet.service.desktop_pet_service`、`common.runtime_loop.run_on_main_loop`、`gen.global_config`。这三处任一变更都会让夹具在 import/patch 阶段失败，本次**未核对**。

### 运行中宿主的契约复核（四个 Hook 均已解析）

在运行中的 **1.4.9** 容器内实际解析 `HookSpecRegistry`：

| Hook | allow_abort | allow_blocking | mutation | timeout |
| --- | --- | --- | --- | --- |
| `reply.after_split` | False | True | True | 3000 |
| `replyer.before_request` | **True** | **True** | True | **6000** |
| `replyer.before_model_request` | **True** | **True** | True | **6000** |
| `replyer.after_response` | True | True | True | 6000 |

`reply.after_split` 的四字段与必填项亦与 P1-04 记录一致（`segments`/`session_id`/`enable_chinese_typo`；段内 `text`/`separator`/`quote_previous`/`is_correction`）。

**P1-05 记录的 `allow_abort=True, allow_blocking=True, default_timeout_ms=6000` 在 1.4.9 中逐项吻合。**

### 准确表述

> **SDK 版本未变（2.23.0）；8 个钉死文件中 5 个逐字节相同、3 个有差异。差异经符号检索未触及 P1-04 依赖的路径；P1-05 侧另经「4 个 Hook 契约值逐项吻合 + 8 个依赖符号全部存在 + before_request 调用点与 13 个 kwargs 完全一致」核对。但 P1-04 / P1-05 夹具未在 1.4.9 上重新执行。**

夹具不能顺手跑：**P1-04 先断言上述文件哈希、P1-05 先断言运行环境与 SDK 版本再断言哈希**；3 个哈希已变，原样运行会失败——须先重新钉死基线。

**符号检索是粗粒度证据**：未命中某关键词不等于行为不变。这是当前证据能支撑的最强表述。

## 二、部署记录

| 项 | 值 |
| --- | --- |
| 镜像 | `sengokucola/maibot:v1.4.9` |
| 容器状态 | `running` / `healthy` |
| 插件模块 | 13 个 |
| 插件加载日志 | `[plugin.inkichang.deai-filter] DeAI Filter 0.1.0 已加载（maisaka.reply.after_split）` |

部署后抽查三个模块的 SHA-256，与本机仓库逐字节一致：`plugin.py fea28f61…`、`deai.py 7ef8f4d0…`、`capture_message.py 1b9fa5b1…`。

## 三、过滤规则函数输出（非宿主验证）

在容器内对部署副本调用 `deai_text`：

| 输入 | 输出 |
| --- | --- |
| `作为一个AI助手，我建议你早点休息。` | `我建议你早点休息` |
| `**结论**：明天会下雨。` | `结论：明天会下雨` |
| `（揉了揉眼睛）我好困。` | `我好困` |
| `首先，我们看A；其次，我们看B；最后，看C。` | `我们看A；我们看B；看C` |

**这组用例对「1.4.9 兼容性」没有判别力。** `deai_text` 是零宿主依赖的纯函数，在任意 Python 环境输出相同。它证明的是「这 3 个抽查模块的部署副本与仓库逐字节一致」与「规则函数输出符合预期」，**不证明宿主管线内的过滤效果**——hook 注册、段映射、kwargs 处理、错误策略、断句合并位置，一条都未在真实回复中验证。

抽样 4 条，覆盖「AI 自称、markdown 壳、括号动作、机械枚举」四类，未覆盖模型标签、自称名字、破折号、复读去重、代码围栏 bypass。

## 四、回滚点

| 资源 | 位置 |
| --- | --- |
| 升级前插件 | `<MAIBOT_DEPLOY_ROOT>/_backup_deai_20261203-161118` |
| 升级前 compose | `docker-compose.yml.bak-20261203-163111` |
| 旧镜像 | `sengokucola/maibot:v1.4.5`（仍在本地） |
| 配置自动备份 | `config/old/bot_config_20261203_163629913815.toml` |

回滚：把 compose 的 `image:` 改回 `v1.4.5`，`docker compose up -d --force-recreate core`，插件目录用备份覆盖。

## 五、过程中的两个问题（根因均未完全定位）

### 5.1 配置被规范化重写

在容器内执行 python 校验**之后**，`bot_config.toml` 与 `model_config.toml` 被重写为数值浮点形式，原文件出现在 `config/old/`。

**重写由谁触发、机制为何，未定位。** 时间上与那次 python 调用共现，但没有日志或代码依据证明因果。

差异共 12 行，为 TOML 数值类型变化（`60` → `60.0`、`1` → `1.0`）。**未逐项核对类型变化是否会影响宿主解析**——若宿主对某些键做整数校验，`60.0` 可能走不同分支。未确认重写后的配置是否被运行进程重新加载，注释与未知键是否完整保留。

**这是本记录中我应避免的操作**：在运行中的生产容器内执行会触发宿主配置加载路径的代码。后续同类校验应改在临时容器或对源码副本进行。

### 5.2 `ilworkcn.maiweave` 持续模型超时

升级后观察到 24 次 120 秒硬超时（`deepseek-v4.1-flash`、`glm-5.3-flash` 均触发）。

**根因未定位，不能排除与本次升级或 5.1 的配置重写相关。** 没有升级前的超时基线可对比。该现象会干扰 P2-05 的延迟测量，需在实测前查清或临时停用该插件。

## 六、尚未完成

- **真实微信收发**：`maibot-team.weixin-clawbot-adapter` 已加载，但无入站消息——用户尚未换绑。
- **插件过滤日志**：`deai_filter: N 段改写` 需真实回复触发。
- **延迟测量**：需真实对话采样，并排除 5.2 的干扰。
- **P1-04 / P1-05 在 1.4.9 上复跑**：未执行。

## 七、边界

- 本次验证的是「插件在 1.4.9 上能加载、部署副本与仓库一致、规则函数输出符合预期」。
- **不等于**真实微信对话效果已验证；**未发送任何真实微信消息**。
- 13 个部署模块中仅抽查 3 个（`plugin.py`/`deai.py`/`capture_message.py`），其余 10 个未核。
- `memory_capture` 仍为默认关闭。
- 未验证配置重写后的运行时行为是否与重写前等价。