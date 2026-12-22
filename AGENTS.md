# AGENTS.md

Rules for AI agents working in this repository.

## 工作入口与安全前提

- 动手前在仓库根目录核对 `git branch --show-current`、`git rev-parse HEAD`、`git status --short`，保留已有修改和未跟踪文件。仅讨论、盘点或审查时保持只读；用户要求更新文档时只修改所需文档。
- Agent 验证默认离线。未经本次任务明确授权，不连接 ART、启动真实设备服务、触发实物采集或改变 DAC/RF 等输出。分支名、测试标记、脚本存在及历史授权不构成当前实机授权；现有产品默认启动行为与 Agent 的验证授权分别处理。
- 运行前核对入口、导入链与夹具副作用；优先使用项目离线运行器隔离真实 artdaq 和非回环连接，无法排除设备访问时只做静态检查或用受控替身。
- 测试使用独立临时目录、回环地址及动态端口；不得覆盖用户 `~/.digital_scope` 配置、项目默认配置、现场 logs 或已有验收证据。只有明确测试持久化时才写入注入的临时路径。
- 只停止本次任务启动且已核实身份的进程，不按进程名批量结束。设备关闭失败或资源释放未确认时，不得因进程退出/重启就判定设备空闲。

## 工程原则

### 需求驱动与改动范围

- 开发前明确目标、约束、非目标和可独立验证的完成标准；不清楚时说明假设与取舍，不悄悄扩大需求。
- 优先沿用合理的 EventBus、共享 Control、Worker 和设备管理路径；旧设计不合理时明确替换，避免并行系统与重复机制。
- 按纵向用户流程打通端到端能力。不为未经证实的远程、多用户、配方、插件或持久化需求提前构建框架、适配器与异常分支。
- 改动范围与需求匹配；架构重构可以独立立项并同步改调用者，不借小功能进行无关重写。需求明确需要大幅收敛时，不以必须小步或保持内部兼容为由阻止收敛。
- 工期是待验证的估算，不能从文件数、层数、测试数直接推导。区分代码实现、离线/浏览器验证、现场验收与等待，先用实际闭环进展校准剩余工作。

### Deep Module 与单一权威来源

- 模块应隐藏复杂性，提供语义完整的能力；接口同时包括调用顺序、状态约束、错误结果和性能契约，不只看函数签名。
- 设备生命周期/会话由 DeviceManager 裁决，测量定义与结果经 MeasurementControl/Processor，反馈与输出许可由既有 FeedbackManager/Worker 和设备状态约束共同裁决。UI/Web 只维护草稿与只读投影，不另造健康、许可或配置生效状态机。
- 通用运行时、传输和 UI 不依赖具体实验的 tag、时间窗、配方点表或硬件连接细节；具体设备差异留在既有驱动/发送器职责内。
- 新增或评审抽象执行 Deletion Test：删除后复杂性若消失，合并或删除该层；若重新分散到调用者，才有独立边界的理由。真实变化需求或明确隔离价值决定边界，不以层数和文件数评价架构。

### 重构与兼容性分层

| 对象 | 本项目示例 | 演进要求 |
| --- | --- | --- |
| 必须保留的实验事实 | 原始验收报告、执行参数、帧来源/代次、硬件故障记录、未决实机资源 | 不破坏或丢失；必要时显式迁移、版本化读取或通过历史版本追溯 |
| 有真实下游的外部契约 | 用户配置文件、已使用的 RPyC 接口、已承诺的启动方式/报告格式 | 变更前明确消费者和迁移/退役办法，同步更新调用方及文档 |
| 内部实现 | 私有接口、装配、Qt 控件、内部载荷、过渡适配层和实现绑定测试 | 允许破坏性调整；同步改调用者、测试和文档，确认无用途后删除旧实现，不默认保留永久 shim |

升级、重启或历史恢复不得把未知/未决实机占用当作空闲；旧代次帧、过期回执或旧恢复完成不得改变当前会话的健康/许可或资源归属。当前没有跨重启资源账本，不能声称已有自动占用恢复保证，也不因这项原则顺手建设调度/数据库系统。

### 基于真实失效模式设计校验

默认信任权威模块已经接受且未变化的内部事实。先说明矛盾如何从受支持输入、写入路径和实际故障窗口产生；仅手工拼造无法到达的内部状态，不能推定生产缺陷或要求高频重复校验。对可达实机风险无需等待事故发生。

新增或加强校验前必须回答：保护什么不变量；位于什么信任/状态变化边界；能发现什么上游无法可靠发现的故障；何时检查、失败如何处理；权威模块是否已承担。说不清则不新增，内部矛盾优先修复产生它的写入或迁移路径。

外部输入、跨进程传输、可独立变化的证据文件、硬件状态和等待后的可变许可在相应边界校验。避免同一份可信数据逐层重验；不在每帧/频繁读取时执行源码完整性审计，不用源码全文 hash 代替显式接口版本。既有 ART 验收源码摘要用于固定验收上下文，不是热路径校验。

区分连接、初始化、配置、资源分配、采集准备、触发、结果确认与恢复；测量窗编辑或单次触发不能默认重建设备生命周期。配置文件完整性、命令完成和外部证据完整性分别保证，不能相互替代。任何精简不得牺牲实机安全、结果正确性或原始证据可追溯性。

## Project Shape

当前实现是 PyQt6 + EventBus 的 ART USB 数字示波器；现状与证据见 [NOW](doc/current/NOW.md)。`codex/vue` 的目标是用 Vue 替换 Qt，并将 Python 核心独立服务化，方案见 [迁移计划](doc/project/VUE_MIGRATION_PLAN.md)。下面的 Qt 路径描述迁移前实现，不要求新架构永久保留 Qt；对应职责迁出时同步改本文与架构，不把未实现目标描述为现状。

The intended runtime architecture is:

```text
hardware callback -> DeviceManager -> frame.raw -> MeasurementProcessor -> frame.fitted
frame.raw / frame.fitted -> UIBridge -> Qt UI
frame.fitted -> FeedbackManager -> FeedbackWorker

DevicePanel / file apply -> ConfigControl -> config.change -> ConfigWorker -> DeviceManager
DeviceManager -> device.status -> FeedbackManager / UIBridge
ConfigControl / ConfigWorker -> config.result -> UIBridge
MeasurementPanel / file load -> MeasurementControl -> measurement.specs.changed / measurement.remove
    -> MeasurementConfigWorker -> MeasurementProcessor -> measurement.status -> FeedbackManager / UIBridge
MeasurementControl -> measurement.result -> UIBridge
UI command -> EventBus command topic -> runtime worker -> state/data topic -> UI
```

## Non-Negotiable Architecture Rules

- Runtime and business events must use `scope.runtime.EventBus`.
- Qt signals are for local UI interactions and Qt main-thread bridging only.
- Hardware configuration changes and communication tests must use the shared `ConfigControl`, `config.change` and `ConfigWorker`.
- `DeviceManager` owns device lifecycle, state transitions and callback bindings. Run driver operations on the device thread. Only an `applied` receipt confirms that the requested configuration started acquisition.
- Acquisition callbacks must only create/publish `RawFrame` data and perform minimal bridge polling.
- `DeviceManager` checks ART progress independently of UI and frame delivery. Hardware faults receive at most one automatic reconnect on the device thread; no automatic simulator fallback or process restart. Only a fresh valid frame from the current recovery session restores acquisition health. Real outputs still need manual rearming.
- Measurement computation must live in `MeasurementProcessor`.
- Submit complete measurement snapshots through the shared `MeasurementControl`, including deletions. Use `measurement.result` for request outcomes and `measurement.status` for the active revision.
- PID math must live in `PidController`.
- Feedback runtime behavior must live in `FeedbackManager` and `FeedbackWorker`.
- Do not reintroduce `scope/processing/`.
- Do not reintroduce `FeedbackSlot`, `DataSubscription`, `PidFeedbackSlot`, or `dispatch_raw()`.
- Do not add blocking I/O to Qt UI slots, Web request/event loops or feedback processing.

## EventBus Topics

Current required topics:

- `frame.raw`
- `frame.fitted`
- `config.change`
- `config.result`
- `measurement.specs.changed`
- `measurement.remove`
- `measurement.result`
- `measurement.status`
- `feedback.worker.command`
- `feedback.status`
- `runtime.metrics`
- `device.status`

`frame.fitted` 的 `invalid_reasons` 按 tag 锁存，普通帧淘汰不能丢失暂停原因。每个 worker 独立消费最新值。真实输出要求 `device.status` 为健康 ART、帧来源和代次匹配、采集时间有效、测量定义仍有效、worker 已启用。模拟、重建、故障或退出时禁止真实输出，恢复后需手动放行。远程设定值不得改写误差保护。

## UI Rules

迁移期间：Qt signals 仅用于仍存在的 Qt 本地交互；Vue 通过具体业务接口接入共享 Control/EventBus，不暴露任意 Python 方法或 topic 透传，不直接访问驱动。后端状态与回执不能依赖新帧或浏览器连接；显示抽取不能改变核心测量/反馈输入。删除 Qt 时迁出有效行为，不建设长期双前端或第二套后端。

- UI panels may publish business commands to EventBus.
- UI panels must not directly call hardware methods.
- UI panels must not directly mutate runtime workers except through approved command APIs.
- `UIBridge` delivers frames, device, measurement and feedback status, and device and measurement command results on a Qt timer. Do not rely on new frames to update status.
- Keep local widget interactions as Qt signals/slots.

## Config Rules

- Device runtime configuration is `scope.hardware.DeviceConfig`.
- JSON persistence must explicitly serialize/deserialize dataclasses.
- Loading a config file may update UI state, but applying hardware changes must still publish `config.change`.

## Testing Rules

每个测试场景须说明触发条件、错误行为、可观察结果与独有覆盖；同入口同故障合并，源码形状检查改为行为验证。不得复制生产逻辑测试复制品，异常与时序测试须确保实际进入目标故障阶段。模块职责与合并依据见 [回归测试职责](doc/guides/REGRESSION_TESTS.md)。

按测试目的组织核心逻辑、接口契约、代表性端到端、抽象能力、风险恢复与性能回归六类；这些是设计维度，不要求复制现有运行器分组或为每类建立框架。核心算例需有独立参考；替身建立在真实接口契约上；端到端走实际采集/测量/配置或反馈路径。只有新增真实抽象时才用全新模拟功能验证扩展能力，不虚构配方需求。

优先公开能力的可观察结果，不用私有方法、内部字典形状和调用次序阻止重构；调用次数或状态属于明确安全/性能契约时可验证，例如换窗不能重建采集会话。性能回归在同负载下对比完整有效结果数、端到端耗时、资源与生命周期操作次数。允许删除仅绑定废弃实现的测试，但有效行为与安全契约必须保留或有等效替代，不能降要求换全绿。

- 后续修改优先定向回归：按改动模块选择分类、测试文件或具体节点；跨模块只增加受影响的相邻边界测试。选择范围与覆盖理由应向用户简要说明。
- **全量回归必须先向用户说明具体理由、执行范围、预期耗时/成本与定向回归无法覆盖的风险，并获得用户明确授权后才能运行。** “修改/修复/验证”不自动包含全量授权；此前任务的一次授权不沿用为后续任务的永久授权。
- 无授权不得运行 `--full`、裸 `pytest` / `pytest tests`，也不得通过分批执行所有分类等方式变相全量。定向失败先定位故障，不能自动升级全量。
- 纯文档修改只做文档治理与 diff 检查。共享基础设施或跨模块改动也先完成定向验证；只有确有剩余风险时才申请全量。用户明确要求全量时，说明理由与范围后直接执行，无需重复询问。
- 使用项目 `.venv\Scripts\python.exe`，优先使用带离线保护的分类入口：

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --list
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group measurement
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_pid_controller.py::test_pid_step_basic
```

分类、改动影响映射和经授权的全量命令见[回归测试职责](doc/guides/REGRESSION_TESTS.md)。`--e2e` 选择完整端到端子集，仅在应用流程相关时运行；定向 E2E 可指定文件/节点。命令行显式选择不代替会话授权。实物操作与证据另按 [ART 验收](doc/guides/ART_ACCEPTANCE.md) 执行。

Current test baseline and evidence: [`doc/current/NOW.md`](doc/current/NOW.md).

If the project environment cache/temp directories deny access, use the dedicated temporary-directory command in [`doc/guides/ENVIRONMENT.md`](doc/guides/ENVIRONMENT.md).

## Documentation Rules

- Documentation navigation: [`doc/README.md`](doc/README.md).
- Current committed project state and test evidence: [`doc/current/NOW.md`](doc/current/NOW.md), the single current-state authority.
- Metadata, classification, lifecycle and authority: [`doc/governance/DOCUMENT_METADATA.md`](doc/governance/DOCUMENT_METADATA.md).
- If architecture changes, update `doc/project/ARCHITECTURE.md`.
- If topics change, update `doc/specs/EVENTBUS_SPEC.md` and the topic list above.
- If feedback behavior changes, update `doc/specs/FEEDBACK_SPEC.md`.
- If project status changes, update `doc/current/NOW.md`; maintain outstanding work only in `doc/status/ACTIVE_TODO.md`. Update `doc/status/ROADMAP.md` when development direction changes.
- New documents must have governance front matter and an index entry. Root documentation is limited to README.md, AGENTS.md and optional CONTEXT.md; dependency manifests remain runtime assets.
- Keep archived/superseded/deprecated material out of current authority. Preserve history under `doc/archive/`; dated records belong under `doc/status/`.
- Do not refresh `last_verified` merely because a file moved; separate offline evidence and hardware observations.
- Pure documentation changes require governance validation and `git diff --check`:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1
git diff --check
```

## Validation Rules

校验原则见本文“基于真实失效模式设计校验”；各既有校验的保护对象与保留理由见 [架构校验职责表](doc/project/ARCHITECTURE.md#校验职责与合并原则)。新增/删除校验需更新该表并说明真实路径，不在多个文档维护第二套裁决逻辑。

## 职责定位与交付

| 修改范围 | 权威入口与实现 | 相邻风险 |
| --- | --- | --- |
| 设备采集/恢复 | [架构](doc/project/ARCHITECTURE.md)、DeviceManager、ConfigWorker、ART 驱动 | 设备线程、当前代次首帧、一次恢复、释放失败与输出撤销 |
| 测量/窗口/版本 | [EventBus 规范](doc/specs/EVENTBUS_SPEC.md)、MeasurementControl/Processor | 完整快照、删除/Ratio 依赖、旧结果与无效原因锁存 |
| PID/反馈/发送器 | [反馈规范](doc/specs/FEEDBACK_SPEC.md)、FeedbackControl/Manager/Worker、PidController | 当前许可、时效、版本、在途撤销与目标协议 |
| UI/配置/服务化 | [迁移计划](doc/project/VUE_MIGRATION_PLAN.md)、scope/main.py、scope/config/settings.py、现有 scope/ui | 草稿与生效、配置回读/恢复、非阻塞请求、浏览器断连 |
| 测试与证据 | [回归职责](doc/guides/REGRESSION_TESTS.md)、scripts/run_offline_tests.py、[ART 验收](doc/guides/ART_ACCEPTANCE.md) | 分类映射、导入/网络隔离、真实接口与现场授权 |

- 跨模块重构或改动安全/持久化边界后做有界审查：只检查本次调用链及相邻边界的权威状态、重复机制、取消/超时、退出清理与证据去向；不要升级成全仓审计或全量回归。
- 代码与测试变化同步更新当前架构和接口；提案不是已实现契约，邻仓代码不证明本项目部署行为。严格区分静态检查、离线模拟、浏览器流程和实机观察。
- Vue 项目实际建立后，对变更运行项目声明的类型检查、构建与必要浏览器流程；当前没有 frontend 时不执行不存在的命令。Python 保持本仓 `.venv` 和离线入口，不照搬邻仓 uv/回归脚本。
- 交付前复查 `git status --short`、`git diff --check`，说明改动、实际验证范围及结果、耗时、未执行项和原因。文档只报告文档校验，不把历史测试数计作本次通过；有验收结论时附版本、工作区差异、输入和环境。

## Forbidden Patterns

- No direct hardware control from `DevicePanel` or `ScopeApp`.
- No runtime polling of UI state as the long-term mechanism for measurement specs.
- No new long-running work in the Qt main thread.
- No broad rewrites unrelated to the requested change.
