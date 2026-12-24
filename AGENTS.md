# AGENTS.md

Rules for AI agents working in this repository.

## 工作入口与安全前提

- 动手前在仓库根目录核对 `git branch --show-current`、`git rev-parse HEAD`、`git status --short`，保留已有修改和未跟踪文件。仅讨论、盘点或审查时保持只读；用户要求更新文档时只修改所需文档。
- Agent 验证默认离线。未经本次任务明确授权，不连接 ART、启动真实设备服务、触发实物采集或改变 DAC/RF 等输出。分支名、测试标记、脚本存在及历史授权不构成当前实机授权；现有产品默认启动行为与 Agent 的验证授权分别处理。
- 运行前核对入口、导入链与夹具副作用；优先使用项目离线运行器隔离真实 artdaq 和非回环连接，无法排除设备访问时只做静态检查或用受控替身。
- 测试使用独立临时目录、回环地址及动态端口；不得覆盖现场用户配置（默认 `<repo>/config/config.json`，可用 `SCOPE_CONFIG_DIR` 让测试/smoke 隔离到临时目录）、项目默认配置 `config/default_config.json`、现场 logs 或已有验收证据。只有明确测试持久化时才写入注入的临时路径。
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

当前实现是 `codex/vue` 分支：独立 Python 服务（`ScopeApplication` + Starlette HTTP/WebSocket）和 Vue 3 前端，Qt 运行依赖、`scope/ui/` 与 Qt 专用入口/测试已删除。已实现设备通讯测试/人工 retry 与故障提示、完整标量/Ratio/窗口/趋势/平台告警、反馈完整编辑与启动/显式配置恢复，以及首版长期测量记录（后台记录器 + 按 UTC 月分库的 SQLite）与独立只读回放（独立进程/端口与 `history.html`）；现场实机验收、性能对照、发布交付及未关闭事项见 [ACTIVE_TODO](doc/status/ACTIVE_TODO.md)。现状与证据见 [NOW](doc/current/NOW.md)，阶段范围见 [迁移计划](doc/project/VUE_MIGRATION_PLAN.md)，历史契约见 [HISTORY_SPEC](doc/specs/HISTORY_SPEC.md)。Qt 实现只由 Git 历史保留，不维护长期双前端或内部兼容层。

The intended runtime architecture is:

```text
hardware callback -> DeviceManager -> frame.raw -> MeasurementProcessor -> frame.fitted
frame.raw / frame.fitted -> ScopeApplication 状态锁存 / Web 显示投影
frame.fitted -> FeedbackManager -> FeedbackWorker

Vue draft / HTTP apply|test|retry -> ScopeApplication -> ConfigControl -> config.change -> ConfigWorker -> DeviceManager
DeviceManager -> device.status -> ScopeApplication / Web 投影 / FeedbackManager
ConfigControl / ConfigWorker -> config.result -> 观察者（HTTP 以原 completion 为准）
HTTP measurements -> MeasurementControl -> measurement.specs.changed / measurement.remove
    -> MeasurementConfigWorker -> MeasurementProcessor -> measurement.status -> FeedbackManager / Web 投影
MeasurementControl -> measurement.result -> 观察者（HTTP 以原 completion 为准）
HTTP feedback / RPyC setpoint -> ScopeApplication -> FeedbackControl -> feedback.worker.command
    -> FeedbackCommandWorker -> FeedbackManager -> FeedbackWorker
Startup / HTTP config restore -> ScopeApplication 恢复编排 -> measurements applied 且取得实际 revision
    -> FeedbackControl.load_batch(expected_measurement_revision)（不应用 device、不自动放行真实输出）
HTTP/WS -> scope/web.py 具体业务接口与有界显示流；Vue 不直接访问驱动或任意 topic
frame.fitted / measurement.status / feedback.status / device.status
    -> HistoryRecorder（既有 EventBus 的额外订阅，独立容量/有界队列）-> 有界写队列 -> history-writer -> SQLite 月库
SQLite 月库 -> python -m scope.history_viewer（独立只读进程/回环端口）-> history.html（只读 /api/history/*）
```

## Non-Negotiable Architecture Rules

- Runtime and business events must use `scope.runtime.EventBus`.
- Vue 通过 `scope/web.py` 的具体业务接口接入共享 Control/EventBus；不开放任意 Python 方法、任意 topic 发布或回传内部对象。`ScopeApplication` 是唯一后台装配与生命周期入口，Web 层只做传输、序列化、输入边界与显示投影。
- Hardware configuration changes and communication tests must use the shared `ConfigControl`, `config.change` and `ConfigWorker`. `POST /api/device/test` uses the submitted draft (`action=test`) without committing config, generation or `config_revision`; `POST /api/device/retry` (`action=retry`, body `{}`) uses only the last applied configuration and never reads a draft. Neither is a pause/resume; retry is admitted only when the core's state allows it and `--mock` rejects both hardware requests.
- `DeviceManager` owns device lifecycle, state transitions and callback bindings. Run driver operations on the device thread. Only an `applied` receipt confirms that the requested configuration started acquisition.
- Acquisition callbacks must only create/publish `RawFrame` data and perform minimal bounded wakeups; no device calls, blocking I/O or display work in callbacks.
- `DeviceManager` checks ART progress independently of UI and frame delivery. Hardware faults receive at most one automatic reconnect on the device thread; no automatic simulator fallback or process restart. Only a fresh valid frame from the current recovery session restores acquisition health. Real outputs still need manual rearming.
- Measurement computation must live in `MeasurementProcessor`.
- Submit complete measurement snapshots through the shared `MeasurementControl`, including deletions. Use `measurement.result` for request outcomes and `measurement.status` for the active revision.
- PID math must live in `PidController`.
- Feedback runtime behavior must live in `FeedbackManager` and `FeedbackWorker`.
- Feedback editing, target changes, pause/resume/remove and batch restore must go through the shared `FeedbackControl` (Web/启动恢复与 RPyC 共用)；PID/目标业务校验留在 Manager。`expected_pid_revision`/`expected_measurement_revision` 在核心执行边界校验，旧版本拒绝且不改 worker。`update_target` 的 `target=null` 显式移除目标；目标更新后 worker 暂停等待人工恢复；`resume` 回执只是人工放行请求，不授予许可，运行状态仍由核心健康、时效、版本与输出许可决定。
- Configuration restore orchestration lives in `ScopeApplication` (not in Web/Vue): 只恢复 `measurements` 与 `feedback_workers`，不应用 `device`、不打开设备、不等待帧；只有测量 completion `applied` 且取得实际 `status.revision` 后才以该 revision 提交 `load_batch(expected_measurement_revision)`；测量失败/超时/取消不投递旧批次，反馈批次失败整批保留原 worker；新恢复或手动反馈操作取消尚未投递的旧恢复；旧恢复完成/取消不得覆盖新恢复状态。恢复的真实目标保持 `require_resume` 暂停、不创建 sender 或探测目标，直到本地操作员手动放行。恢复不新增 EventBus topic；阶段经 `GET /api/state` 的 `restore` 暴露（前端在 `applying_*` 期间有限轮询，不依赖新帧）。
- 长期测量记录由 `ScopeApplication` 管理的 `HistoryRecorder`（`scope/history/`）经既有 EventBus 消费 `frame.fitted`、`measurement.status`、`feedback.status`、`device.status`，不新增 topic、不参与测量计算/设备健康/反馈许可。`MeasurementStatus` 可带与 `tag_versions` 同版本的 `specs` 定义快照，`EventBus.subscribe(..., maxsize=)` 仅覆盖该订阅者容量。记录器只做有界内存统计，磁盘写入在独立 `history-writer` 线程按 UTC 自然月 SQLite 事务完成；写盘/重试/退出等待不得阻塞采集回调、测量、反馈或 Web 循环。`--mock` 不创建/更新历史库；`ScopeApplication` 未显式收到 `history_config` 默认禁用且不读取真实 `~/.digital_scope`。正常退出先停止实时生产者，再封存尾段、限时刷盘并回收记录/写盘线程。记录失败只进入 `state.history` 与日志，不改变输出许可。
- 历史回放只经独立只读入口 `python -m scope.history_viewer` 读取已提交 SQLite 月库：独立进程/回环端口/独立 `history.html` 前端，不导入或启动 `ScopeApplication`、设备、反馈、RPyC、实时 Web，不访问记录器内存、不请求强制提交、不接入实时页面/WS，不发送写请求。回放只显示已提交数据，未提交的最近区间允许暂不可见；`scope.history_viewer` 的静态入口缺失时启动前明确失败。契约见 [HISTORY_SPEC](doc/specs/HISTORY_SPEC.md)。
- Do not reintroduce `scope/processing/`.
- Do not reintroduce `FeedbackSlot`, `DataSubscription`, `PidFeedbackSlot`, or `dispatch_raw()`.
- Do not reintroduce Qt/PyQt6/pyqtgraph/qasync as runtime or test dependencies, or add a second UI/backend path. Display decimation must never modify `RawFrame`, measurement, PID or feedback inputs.
- Do not add blocking I/O to Web request/event loops, device/measurement threads, feedback processing or acquisition callbacks. Wait on a core completion asynchronously without cancelling or completing the core future on timeout/client disconnect.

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

历史记录器只消费上述既有 topic（`frame.fitted`、`measurement.status`、`feedback.status`、`device.status`），不新增 topic、不发布 topic；`EventBus.subscribe` 的 `maxsize` 覆盖只作用于该订阅队列，其他订阅者仍用 topic 默认容量。详见 [EventBus 规范](doc/specs/EVENTBUS_SPEC.md#长期测量记录消费者)。

## Web / UI Rules

- Vue keeps only drafts, selection, colors, trend/alert view state and view state; it must not infer device health, output permission or applied measurement revision from waveforms or lack of frames. Read `GET /api/state` / `/api/config` / `GET /api/feedback` and explicit receipts; a timeout or disconnect means outcome unknown and must not auto-retry writes. Trends are display-only and never write back; platform alerts never pause workers or clear valid measurements.
- `scope/web.py` exposes concrete business routes (`/api/state`, `/api/config`, `/api/config/restore`, `/api/device/apply|test|retry`, `/api/measurements`, `/api/feedback` 查询与 workers/pid/target/pause/resume/remove/batch, `/api/stream`) and validates JSON structure/length/unknown fields at the request boundary. Field business legality remains with existing Controls/Workers. No arbitrary topic/Python passthrough and no browser access to drivers, senders or private workers.
- Write requests require the local session cookie plus matching `X-Scope-Token`; if `Origin` is present it must match the request origin. WebSocket requires the cookie and same-origin Origin (absent Origin allowed only for local non-browser clients). Listen on loopback only; no CORS or remote access in this phase.
- Backend state and command receipts must not depend on new frames or browser connections. `ScopeApplication` and `ScopeApplication.authoritative_state()` are the projection source; per-connection subscriptions/queues are bounded, coalesce replaceable state and are cleaned up on disconnect without stopping acquisition/measurement.
- Display decimation (extrema-preserving, non-finite as `None`, bounded length) lives only in the Web display path. It never changes core measurement/feedback input.
- 第二阶段通过现有共享 API 提供完整反馈编辑/CRUD、人工确认 resume、启动/显式配置恢复与设备 test/retry；不要把这些操作做成绕过核心许可的入口。由启动/显式恢复（`load_batch` `require_resume`）或 `update_target` 得到的带真实目标 worker 保持暂停，需人工确认 `resume` 且核心许可成立；健康 ART 上经 `FeedbackControl` 直接 `add` 的真实目标按 Manager 既有 `add_worker(require_resume=False)` 规则运行，模拟/无输出许可/故障时保持暂停（与 [FEEDBACK_SPEC](doc/specs/FEEDBACK_SPEC.md#生命周期与保护) 一致）。`resume` 只能作为放行请求，回执成功不表示正在运行或已许可，页面以 `state.feedback`/`GET /api/feedback` 为准。设备故障按 `requires_attention`/`incident_id` 非模态提示，同一故障编号不重复刷屏；未知结果重读状态、不自动重试。没有自动输出放行/禁用输出许可的额外接口，不把测试通过、应用回执、恢复成功或帧到达解释为真实输出已放行。
- 历史回放页面是独立只读入口（`/api/history/meta|items|series|summary|export.csv`），不复用实时 `store.ts`/WebSocket/写操作，不请求 `/api/state`、`/api/feedback`、`/api/stream`，不发送写请求；只显示已提交数据并标注最后提交时间、显示时区与只读语义。浏览器内存趋势与后台历史互不替代；回放前端不能控制设备/反馈，也不修改历史库。配置/启动/故障排查见 [环境指南](doc/guides/ENVIRONMENT.md#长期测量记录与独立回放)。

## Config Rules

- Device runtime configuration is `scope.hardware.DeviceConfig`.
- JSON persistence must explicitly serialize/deserialize dataclasses.
- 默认配置目录是仓库 `config/`（与 `scope/` 同级）：用户草稿 `config/config.json`、备份 `config/config.json.bak`、项目默认 `config/default_config.json`；`SCOPE_CONFIG_DIR` 可覆盖用户配置目录（测试/浏览器回归/演示隔离用），项目默认路径不受它影响。
- `SettingsStore` reads legacy `channels/device/measurements/feedback_workers` documents and writes drafts atomically (temporary file + replace, old file kept as `.bak`). User file wins over project default; a missing `feedback_workers` key falls back to project default, explicit `[]` is preserved; unknown fields are kept. Reading never creates files or applies hardware/feedback.
- Saving a config draft is independent from applying it. Applying device changes must still go through `scope.hardware.DeviceConfig` and publish `config.change` via ConfigControl; measurement changes go through MeasurementControl. Do not infer applied state from a saved draft or read the draft to apply silently.
- Configuration restore (启动或 `POST /api/config/restore`) is an explicit action owned by `ScopeApplication`: `ScopeApplication(restore_config_on_start=False)` 默认不读取真实用户配置（默认 `<repo>/config/config.json`）、不自动恢复；`scope.main` 默认 `restore_config_on_start=True` 并与 Web 共用同一 `SettingsStore`。它只恢复 `measurements` 与 `feedback_workers`，不应用 `device`、不写文件；`feedback_workers` 缺失时不提交批次、显式 `[]` 清空任务，真实目标保持暂停。恢复进行中不得把未终态当作完成，也不得把恢复成功当作设备已应用或输出已放行。

## Testing Rules

每个测试场景须说明触发条件、错误行为、可观察结果与独有覆盖；同入口同故障合并，源码形状检查改为行为验证。不得复制生产逻辑测试复制品，异常与时序测试须确保实际进入目标故障阶段。模块职责与合并依据见 [回归测试职责](doc/guides/REGRESSION_TESTS.md)。

按测试目的组织核心逻辑、接口契约、代表性端到端、抽象能力、风险恢复与性能回归六类；这些是设计维度，不要求复制现有运行器分组或为每类建立框架。核心算例需有独立参考；替身建立在真实接口契约上；端到端走实际采集/测量/配置或反馈路径。只有新增真实抽象时才用全新模拟功能验证扩展能力，不虚构配方需求。

优先公开能力的可观察结果，不用私有方法、内部字典形状和调用次序阻止重构；调用次数或状态属于明确安全/性能契约时可验证，例如换窗不能重建采集会话。性能回归在同负载下对比完整有效结果数、端到端耗时、资源与生命周期操作次数。允许删除仅绑定废弃实现的测试，但有效行为与安全契约必须保留或有等效替代，不能降要求换全绿。

- 后续修改优先定向回归：按改动模块选择分类、测试文件或具体节点；跨模块只增加受影响的相邻边界测试。级别与最小充分范围见[回归测试职责](doc/guides/REGRESSION_TESTS.md#验证分级与最小充分范围)，选择范围与覆盖理由应向用户简要说明。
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

离线运行器不再设置 Qt 环境；测试进程与夹具不得导入 PyQt6/pyqtgraph/qasync/`scope.ui`。`RUNTIME_THREADS` 审计包含设备、测量、异步服务、模拟器、反馈 RPyC 与历史记录/写盘线程（`history-recorder`、`history-writer`）；新增后台线程须纳入并验证退出清理。

第二阶段后端契约/恢复安全回归归入 `phase2` 分类（`test_phase2_web.py`、`test_phase2_restore.py`）；浏览器 smoke 覆盖设备 test/retry/故障、完整测量/趋势/平台告警、反馈 CRUD/目标暂停/人工 resume 与配置恢复。运行方式仍是定向选择，具体结果与覆盖只在 [NOW](doc/current/NOW.md) 维护。

首版长期测量记录与独立回放回归归入 `history` 分类（`test_history_recorder.py`、`test_history_viewer.py`、`test_history_integration.py`、`test_history_e2e.py`）；只使用临时目录、注入时钟/替身与合成数据，不写 `~/.digital_scope` 或现场历史库，不连接真实 ART/反馈目标。回放前端由 `frontend/scripts/history.mjs`（合成只读 API）与 `frontend/scripts/history-e2e.mjs`（真实只读 viewer + 独立跨月 SQLite 夹具 + 构建产物）做真实浏览器检查；`frontend/dist` 同步须整包同步（新 `index.html` 引用新的 `index-*` 共享 chunk）。具体结果与未验证边界只在 [NOW](doc/current/NOW.md) 维护。

Current test baseline and evidence: [`doc/current/NOW.md`](doc/current/NOW.md).

If the project environment cache/temp directories deny access, use the dedicated temporary-directory command in [`doc/guides/ENVIRONMENT.md`](doc/guides/ENVIRONMENT.md).

## Documentation Rules

- Documentation navigation: [`doc/README.md`](doc/README.md).
- Current committed project state and test evidence: [`doc/current/NOW.md`](doc/current/NOW.md), the single current-state authority.
- Metadata, classification, lifecycle and authority: [`doc/governance/DOCUMENT_METADATA.md`](doc/governance/DOCUMENT_METADATA.md).
- If architecture changes, update `doc/project/ARCHITECTURE.md`.
- If topics change, update `doc/specs/EVENTBUS_SPEC.md` and the topic list above.
- If feedback behavior changes, update `doc/specs/FEEDBACK_SPEC.md`.
- If history recording, SQLite storage or read-only replay behavior changes, update `doc/specs/HISTORY_SPEC.md` and the corresponding [plan](doc/project/MEASUREMENT_HISTORY_PLAN.md)/[implementation agreement](doc/project/MEASUREMENT_HISTORY_IMPLEMENTATION.md) status and links.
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
| 设备采集/恢复 | [架构](doc/project/ARCHITECTURE.md)、DeviceManager、ConfigWorker、ART 驱动 | 设备线程、当前代次首帧、一次恢复、释放失败与输出撤销；test/retry 经 ConfigControl、retry 用最后生效配置 |
| 测量/窗口/版本 | [EventBus 规范](doc/specs/EVENTBUS_SPEC.md)、MeasurementControl/Processor | 完整快照、删除/Ratio 依赖、旧结果与无效原因锁存 |
| PID/反馈/发送器 | [反馈规范](doc/specs/FEEDBACK_SPEC.md)、FeedbackControl/Manager/Worker、PidController | 当前许可、时效、版本、在途撤销与目标协议；Web 编辑/CRUD 与恢复只经共享 Control，`resume` 不授予许可 |
| UI/配置/服务化 | [迁移计划](doc/project/VUE_MIGRATION_PLAN.md)、scope/main.py、scope/application.py、scope/web.py、scope/config/settings.py、frontend/ | 草稿与生效、启动/显式恢复顺序与取消、非阻塞请求、客户端取消/超时、浏览器断连与每连接队列有界、`restore` 阶段轮询 |
| 长期记录与独立回放 | [历史记录规范](doc/specs/HISTORY_SPEC.md)、scope/history/、scope/history_viewer.py、frontend/src/history/ | `--mock` 零写入与显式 `history_config`、定义/会话/分段/缺口与时间语义、有界队列/写失败/退出尾段与线程回收、只读不建库不改库、独立回放不请求实时接口/不启动设备反馈、月库容量与不自动清理 |
| 测试与证据 | [回归职责](doc/guides/REGRESSION_TESTS.md)、scripts/run_offline_tests.py、[ART 验收](doc/guides/ART_ACCEPTANCE.md) | 分类映射、导入/网络隔离、真实接口与现场授权 |

- 跨模块重构或改动安全/持久化边界后做有界审查：只检查本次调用链及相邻边界的权威状态、重复机制、取消/超时、退出清理与证据去向；不要升级成全仓审计或全量回归。
- 代码与测试变化同步更新当前架构和接口；提案不是已实现契约，邻仓代码不证明本项目部署行为。严格区分静态检查、离线模拟、浏览器流程和实机观察。
- Vue 项目已建立于 `frontend/`；对变更运行项目声明的类型检查、构建与必要浏览器流程，静态资源需先构建再启动 Python 服务。Python 保持本仓 `.venv` 和离线入口，不照搬邻仓 uv/回归脚本。
- 交付前复查 `git status --short`、`git diff --check`，说明改动、实际验证范围及结果、耗时、未执行项和原因。文档只报告文档校验，不把历史测试数计作本次通过；有验收结论时附版本、工作区差异、输入和环境。

## Forbidden Patterns

- No direct hardware control from Web handlers, `ScopeApplication` callers or Vue.
- No runtime polling of UI state as the long-term mechanism for measurement specs.
- No new long-running work in the Web request/event loop, ASGI WebSocket send path or device thread.
- No Qt/PyQt6/pyqtgraph/qasync imports or dependencies, `scope/ui/` restoration, `UIBridge`/MainWindow/ScopeApp compatibility layer, or second backend.
- No broad rewrites unrelated to the requested change.
