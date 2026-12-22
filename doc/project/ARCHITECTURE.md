---
kind: reference
status: active
scope: runtime.architecture
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-22"
applies_to: codex/vue first-stage working tree with ScopeApplication, Starlette Web and Vue; Qt removed
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 系统架构

本文描述当前代码的组件与线程分工；必须保持的架构约束由 [AGENTS](../../AGENTS.md) 定义。代码基线与验证证据见 [NOW](../current/NOW.md)。

本次核对覆盖 `codex/vue` 第一阶段：`ScopeApplication` 接管后台装配，`scope/web.py` 提供同源 HTTP/WebSocket，Vue 3 前端位于 `frontend/`；`scope/ui/`、Qt 依赖与 Qt 启动入口已删除。证据包含离线/TestClient/构建、真实 Edge 浏览器隔离 mock 闭环与全新无 Qt 临时 venv 闭环，不含实机验收；能力缺口见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。

## 校验职责与合并原则

校验原则与五问统一见 [AGENTS](../../AGENTS.md) 的“基于真实失效模式设计校验”。本节只维护既有校验的保护对象、真实边界与独有故障覆盖。不同公开入口各自承担输入责任；内部已验证值走私有处理路径，不通过调用者的“跳过校验”标志转移责任。

核对新增故障时，先从受支持入口与实际状态变化说明故障可达；仅拼造内部状态不构成新增热路径检查的依据。等待后的许可/代次/时效仍可变，不能因参数未变而省略。验收时的源码摘要固定报告上下文，不能代替协议版本或移到每帧读取路径。配置/证据文件可能独立变化，其完整性与进程内命令完成分别保证；本项目没有 SQLite 事务或站点占用账本，不套用邻仓的数据库信任前提。

下表列出本次从配置输入、采集、测量、反馈到报告复核的校验职责。状态筛选与数值合法性分开：经过等待，数值未变，但许可、版本和时效可能改变。

| 校验位置/内容 | 上游无法排除的故障；处理决定 |
| --- | --- |
| JSON 读取、字段/列表结构、dataclass 构造 | 文件由外部编辑，缺字段、错误类型、非法规格；保留输入检查 |
| MeasurementSpec 单项约束 | 负通道、倒置窗口、自引用、非法平台容差；构造时检查，运行期不重做 |
| MeasurementConfigWorker 主题/编号、规格类型、tag/feature/窗口类型 | EventBus 可由其他发布者直接提交；构造器未覆盖的字段类型、非有限时间与非法类型；保留命令边界检查 |
| MeasurementConfigWorker 重复 tag、删除/跳过标记冲突 | 单项构造器看不到整份快照；保留集合约束 |
| 三类控制入口的关闭/入队确认 | 校验合法不能保证服务仍在或执行队列接收；保留 |
| 命令 completion 与递增序号 | 重复投递、双队列乱序、退出与完成竞争；保留幂等与顺序控制 |
| DeviceSettings.validated | Vue 设备草稿、旧配置文件和直接发布命令均可到达管理器；设备线程应用前统一检查参数、范围、通道一致性和模式约束 |
| Web HTTP/WS 入口（scope/web.py） | 浏览器/本地客户端输入不可信：JSON 结构/类型/大小/未知字段/非有限数、会话 cookie 与 X-Scope-Token、Origin 同源、WS 显示参数范围、每连接发送超时；在传输边界拒绝或关闭，不把非法值交给 Control |
| SettingsStore 配置文档（scope/config/settings.py） | 配置文件可由外部编辑或旧客户端写入：旧字段/未知字段、缺省 feedback 段、显式空列表、损坏 JSON、超限/写盘失败；读取校验并显式报错，保存用临时文件+替换并保留 `.bak`，不自动应用 |
| 显示抽取（scope/web.py decimate_extrema） | 仅浏览器显示：保留分桶极值/窄尖峰、非有限为 None、长度硬上限；不进入测量、PID、反馈或原始帧，不能改变有效结果 |
| RawFrame 构造的维度与采样率 | 驱动产出的实际数据可能不同于请求配置；保留数据入口检查 |
| DeviceManager 帧结构、空帧、来源 | 驱动适配器返回的可变帧可能为空、错误来源或不符合帧约定；保留硬件适配边界检查 |
| DeviceManager 组帧前后会话/状态匹配 | 复制期间可能换代、退出或故障；保留前后状态检查 |
| 重连首帧有限性、独立进度监控 | 驱动启动成功不代表恢复有效采集；有进度也可能不交付帧，无帧也可能是合法触发等待；保留 |
| 测量切片通道、采样率和实际窗口 | 配置合法不保证当前帧覆盖该通道和窗口；普通特征与平台诊断合并使用 _segment，删除各自重复切片检查 |
| 标量结果有限性 | 原始数据可含 NaN/Inf，计算还可能溢出；普通标量检查一次 |
| 平台输入窗口/有限性与诊断结果有限性 | 原始切片不足或含非有限值；有限输入仍可导致均值、峰峰值或容差运算溢出；保留，诊断已验证的均值不再重复走标量检查 |
| 比值源缺失、小分母、除法结果有限性 | 本帧源可能缺失，小分母及除法溢出属于新计算故障；保留。删除对私有标量源池中未变化数值的再次有限性检查 |
| 测量发布前 revision、ScopeApplication/Web/反馈消费 revision | 计算期间或队列等待期间规格可能更新；保留，防止旧结果回流；WS/state 还过滤旧设备代次与旧测量版本 |
| FeedbackWorker.offer/process 有限性 | 两个独立公开入口均可绕过测量处理器；各检查一次，邮箱消费使用私有 _process_value，不再重复检查同一数值 |
| 无效原因按 tag 锁存、worker 独立消费 | 普通队列淘汰可能丢掉暂停原因，一个慢目标可能拖住其他目标；保留 |
| 帧来源/代次/采集时间、测量 tag 版本、手动放行 | 计算有效不代表当前硬件会话与测量定义仍有效；保留 |
| PID 误差保护、趋势保护、sender 映射限幅 | 有限测量值仍可能偏离目标，连续输出仍可能恶化误差；PID 增量映射后可能超设备范围；保留各自业务约束 |
| worker 发前/返回后状态、sender 实际写入前许可 | 建连、设备锁、executor、DAC 远端读取及发送等待期间可撤销；返回时还须防止旧结果更新新运行期；保留 |
| RPyC 查询 worker_id | exposed_get 与 _query 原先重复检查同一参数；合并到 _query，省略参数表示查询全部，显式 None 仍为非法单项请求 |
| RPyC 认证、类型/范围、运行线程设定值入口 | 网络请求身份和授权范围无法由本地入口推断；本地入口也可独立调用；保留各入口责任及等待后的生命周期检查；`ScopeApplication.stop()` 按依赖先关闭入口/完成回执再退出 |
| 验收源码摘要、配置预检后比对、报告交接摘要 | 分别识别未提交源码差异、预检到执行之间的文件变化、交接后的文件变化；保留，无逐帧 hash |
| 验收报告解析、run_id/序列/回执/帧字段复核 | 持久化后可能截断、混批、缺项或结构不合法；保留。摘要格式检查不证明报告来源或内容真实性 |

## 固定测量窗口与平台诊断

第一阶段 Vue 只提供 Mean 的通道/起止时间编辑并提交完整规格；旧 Qt 的稳定 tag 选择、锁定/拖动窗口、定位缩放、Ratio 行编辑和反馈卡片随 `scope/ui/` 删除，其交互属第二阶段待办。任何编辑仍通过 `MeasurementControl` 提交，不直接修改处理器或硬件；定义变化仍触发既有反馈版本保护。Vue 只保存草稿与只读投影，不重新计算波形特征。

Mean 的同窗平稳性诊断集中在 MeasurementProcessor。超限值保持可用于反馈，并携带独立诊断字段（`FittedSnapshot.plateau_quality`）；测量线程负责节流文件记录，`ScopeApplication` 锁存最新 fitted，WebSocket `measurement` 消息按设备代次/测量版本转发诊断载荷。第一阶段没有平台告警弹窗/限流提示，Web 只展示读数和无效原因；旧 Qt 的 30 秒非模态提醒属第二阶段缺口。详情见 [反馈规范](../specs/FEEDBACK_SPEC.md#平台平均值诊断首版仅告警)。

## 硬件错误与一次恢复

DeviceManager 对每次硬件故障建立 incident_id。首次错误经内存状态和 device.status 立即撤销输出许可；ConfigWorker 每轮调用 service_recovery，在 scope-device 线程记录日志、停止并关闭旧设备，再构造一个 ART 实例。旧设备关闭或旧采集线程退出失败时，不创建新 Task，直接交给用户。启动失败同样只有一次自动重连；驱动 rearm 仅执行正常换帧，不做内部重试/reset/后台重连。

重连候选启动后保持 recovering；由采集回调缓存第一帧，设备线程验证有效性与时效后恢复健康并发布该帧。采集恢复不授予真实反馈许可。再次启动/读取/帧组装失败或进度超时锁存 error，关闭候选并停止自动恢复。只有明确的用户操作开启新一轮预算。

[HardwareJournal](../../scope/hardware/hardware_diagnostics.py) 的记录入口只入有界内存队列，设备线程写入 logs/hardware.jsonl（UTF-8，每份约 2 MB，3 个备份）。每条记录包含 UTC 时间、阶段、故障编号、尝试次数、最近生效参数/配置、失败请求的参数/配置、设备代次、最近有效帧和异常堆栈。磁盘错误不会触发额外硬件重连；应用日志报告错误，内存保留最近 256 条，5 秒后重试写入。部分写入后的重试可能重复记录，可按故障编号和阶段复核。

`ScopeApplication` 后台锁存 device/measurement/feedback 状态与最新 fitted，`scope/web.py` 从 `authoritative_state()` 生成只读投影；无新帧、无浏览器连接时状态仍更新。第一阶段 Web 不提供人工 retry/通讯测试路由，`ConfigControl` 的 `action=retry` 仍由核心与 ART 验收工具使用，第二阶段再经具体 Web 路由暴露；Vue 故障提示/去重同样属第二阶段。应用不再调度自动保存或进程重启。离线测试通过 `tests/conftest.py` 把默认硬件诊断路径重定向到每项测试的独立临时目录，或显式传入临时 `diagnostic_path`，防止替身 Task 故障记录混入现场日志。

## 数据和控制路径

```text
ArtDevice / SimulatorDevice
  → DeviceManager → frame.raw ┬→ MeasurementProcessor → frame.fitted ┬→ ScopeApplication 锁存 / Web WebSocket → Vue
                              │                                      └→ FeedbackManager → FeedbackWorker
                              │                                                           → PidController → sender
                              └→ scope/web.py 有界显示队列 → WebSocket waveform → Vue

Vue 设备草稿 / HTTP apply → scope/web.py → scope.application → ConfigControl
  → config.change → ConfigWorker → DeviceManager
ConfigControl / ConfigWorker → config.result → 事件观察者（HTTP 请求以原 completion 为准）
DeviceManager → device.status ┬→ ScopeApplication 锁存 / Web state 投影
                               └→ FeedbackManager / 写入许可检查
Vue 测量编辑 / HTTP measurements → MeasurementControl → measurement.specs.changed / measurement.remove
  → MeasurementConfigWorker → MeasurementProcessor
MeasurementProcessor → measurement.status → ScopeApplication 锁存 / Web state / FeedbackManager
MeasurementControl → measurement.result → 事件观察者（HTTP 请求以原 completion 为准）
RPyC setpoint（第二阶段 Web 反馈编辑亦同）→ FeedbackControl → feedback.worker.command → FeedbackCommandWorker
                                                         → FeedbackManager / Worker
Vue config 保存/读取 ↔ HTTP /api/config → SettingsStore（仅数据，不触达硬件/反馈）
```

采集回调只组装和发布 RawFrame。测量计算属于 MeasurementProcessor，PID 数学属于 PidController，反馈生命周期与网络发送调度属于 FeedbackManager / FeedbackWorker。

## 组件职责

| 组件 | 实现位置 | 职责 |
| --- | --- | --- |
| ScopeApplication | [application.py](../../scope/application.py) | 唯一后台装配与生命周期：EventBus、设备/测量/反馈服务、RPyC、后台异步任务与状态锁存；启动不应用配置/采集，退出按依赖清理 |
| 服务入口 | [scope/main.py](../../scope/main.py) | HTTP/CLI 参数、回环校验、缺前端构建资源时启动前失败；构造 `ScopeApplication`+Web 应用并交给 Uvicorn；根 [main.py](../../main.py) 只转发 |
| Web 接口 | [scope/web.py](../../scope/web.py) | 同源 HTTP 业务路由、会话/Origin 校验、JSON 结构边界、异步等待原 completion（shield，不取消核心）、状态 DTO、每连接有界 WS 订阅与保极值显示抽取、静态资源 |
| Vue 前端 | [frontend/](../../frontend/) | 第一阶段设备草稿/应用、波形、Mean 编辑、配置保存/回读与连接/结果未知提示；不推断健康或直接访问驱动/内部 topic |
| DeviceManager | [device_manager.py](../../scope/hardware/device_manager.py)、[device_settings.py](../../scope/hardware/device_settings.py) | 校验配置、持有设备会话、提交或恢复配置、发布状态和帧、执行通讯测试 |
| StreamWatchdog | [stream_watchdog.py](../../scope/hardware/stream_watchdog.py) | 按 ART 会话记录采集进度，锁存超时，由 DeviceManager 判断状态转换 |
| AcquisitionDevice / DeviceConfig | [device.py](../../scope/hardware/device.py) | 硬件抽象、配置数据类、健康回调 |
| ArtDevice / TriggerDetector | [art_device.py](../../scope/hardware/art_device.py)、[trigger_detector.py](../../scope/hardware/trigger_detector.py) | ART 采集、恢复、连续数据的软件触发帧化 |
| SimulatorDevice | [simulator.py](../../scope/hardware/simulator.py) | 线程驱动模拟采集回调 |
| create_runtime_bus | [topics.py](../../scope/runtime/topics.py) | 为 `ScopeApplication` 和验收工具注册同一组 topic 和队列策略 |
| EventBus | [event_bus.py](../../scope/runtime/event_bus.py) | 进程内多 topic pub/sub，每个订阅独立有界队列 |
| MeasurementProcessor | [measurement_processor.py](../../scope/runtime/measurement_processor.py) | 按规格切片、计算、发布结果 |
| ConfigControl | [config_control.py](../../scope/runtime/config_control.py) | 复制请求、编号、检查目标队列是否接收，关联回执 |
| ConfigWorker | [config_worker.py](../../scope/runtime/config_worker.py) | 专用设备线程，命令去重、顺序调用 DeviceManager、完成回执和关闭；`auto_start=False` 时启动服务不打开设备，首次显式 apply 才启动会话 |
| MeasurementControl | [measurement_control.py](../../scope/runtime/measurement_control.py) | 编辑与删除共享编号、提交完整快照、完成逐条回执 |
| MeasurementConfigWorker | [measurement_config_worker.py](../../scope/runtime/measurement_config_worker.py) | 按序合并两个命令队列，校验、去重并提交规格 |
| FeedbackCommandWorker | [feedback_command_worker.py](../../scope/io/feedback_command_worker.py) | 消费反馈命令并调用 Manager API |
| FeedbackControl | [feedback_control.py](../../scope/io/feedback_control.py) | 控制面/RPyC/第二阶段 Web 反馈操作共用的编号、入队和进程内执行回执 |
| FeedbackRpycServer | [feedback_rpyc_server.py](../../scope/io/feedback_rpyc_server.py) | 本机默认只读，跨主机双向 TLS，授权写入通过命令入口 |
| FeedbackManager / Worker | [manager](../../scope/io/feedback_manager.py)、[worker](../../scope/io/feedback_worker.py) | 共享订阅、无效原因锁存、每通道独立消费、输出许可与发送生命周期 |
| SettingsStore / ConfigManager | [settings.py](../../scope/config/settings.py) | `SettingsStore` 负责用户/默认配置草稿读写、校验、来源与反馈段回退、原子保存与 `.bak`；`ConfigManager` 保留默认路径、JSON 与默认测量数据能力（不接收窗口对象） |

## 线程边界

- Python 主线程运行 Uvicorn/Starlette HTTP 与 WebSocket 服务以及同进程事件循环；Web 请求只做传输、校验、DTO 和等待原 completion，不直接调用驱动/发送器或修改 worker。`scope.main` 导入不启动服务。
- `scope-device` 是 ConfigWorker 的专用线程。打开、配置、启动、通讯测试、故障恢复和关闭由该线程串行执行，不占用 Web/反馈异步线程。设备内部的读数、rearm 和重连仍由驱动管理。
- 采集线程调用 `DeviceManager._on_frame`。控制操作和回调使用不同的锁。状态锁只保护绑定、代次与发布顺序，复制波形、等待驱动和线程退出都在锁外进行。
- MeasurementProcessor 使用独立线程。`ScopeApplication` 的 `async-worker` 线程运行采集进度检查、测量规格、反馈命令、反馈分发和 `runtime.metrics` 发布任务；发送器的阻塞 RPC 通过 executor 执行。`ScopeApplication.stop()` 先关闭命令入口/撤销设备，再停止反馈、测量与异步任务。
- 默认 `127.0.0.1:18864` 的 `feedback-rpyc` 监听线程及逐连接线程。查询切换到 asyncio loop 生成快照，修改经 EventBus 和执行回执；网络线程等待不会阻塞 Web 主循环。启动、关闭和返回语义见 [RPyC 指南](../guides/FEEDBACK_RPYC.md)。
- 每个 WebSocket 连接独立订阅 `device.status`、`measurement.status`、`feedback.status`、`frame.raw`、`frame.fitted` 到有界队列，并在读取权威状态前完成订阅；发布侧经每连接的线程安全合并唤醒只保留至多一个待执行 `call_soon_threadsafe` 回调，状态合并后发完整 state，原始帧按 `hz` 限速保留最新，fitted 仅在与当前设备代次/测量版本匹配时发送。连接断开只退订自身队列并取消接收任务，不停止 app/设备；发送超过 `WS_SEND_TIMEOUT_S` 则关闭该连接，重连取新状态，不回放历史。HTTP 请求超时/客户端取消只结束等待，不取消或提前完成核心 completion。

## 测量规格的提交与生效

1. 第一阶段 Vue 编辑 Mean 时创建不可变 `MeasurementSpec`，删除/清空提交完整剩余快照；Ratio/完整窗口编辑与趋势属第二阶段。无效字段在请求边界被拒绝（400），业务/集合错误由 MeasurementConfigWorker 拒绝整组并保留原生效规格；不再保留未填完控件的 `skipped_tags` 自动裁剪界面。
2. `MeasurementControl` 对两类命令统一编号。`MeasurementConfigWorker` 每轮取出两队列中的命令，按编号校验和应用，晚到的旧命令无法回滚状态。队列满时新快照可以替代旧请求。逐请求终态和广播的区别见 [测量命令契约](../specs/EVENTBUS_SPEC.md#测量命令与回执)。
3. `MeasurementProcessor.set_specs` 在锁内安装规格并发布 `measurement.status`。计算只在取规格和发布结果时持锁。计算期间发生版本切换时，丢弃旧结果并累计 `obsolete_frames`。`state_snapshot()` 在同一把锁内返回 `MeasurementStatus` 与完整 `MeasurementSpec` 定义，Web state 只用这一次配对结果，不能在两次属性读取之间拼出旧 revision 与新定义的组合。
4. `ScopeApplication` 锁存最新 fitted/feedback 与权威 status；`scope/web.py` 的 state 投影只输出设备代次与当前测量版本都匹配的 `latest_fitted`，WS `measurement` 与 `waveform` 也按当前 generation/revision 过滤。反馈各持独立状态订阅，即使中间状态被覆盖，也能用每个 tag 最后改变的版本识别删除、同名重建和比值源变化；无新帧时也能撤销旧输入许可。Web/Vue 与反馈都拒收旧规格版本结果，不从波形或缺帧推断状态。

## 数据模型与计算

`RawFrame` 字段为 `sequence_num`、`data`、`sample_rate`、`timestamp`、`source`、`device_generation`；`data` 是二维 `(channels, samples)` 数组，设备读取数据以伏特为单位。

`MeasurementSpec` 使用 `tag`、0-based `channel`、`start_ms`、`end_ms`、`feature` 与可选 `semantic`。`end_ms=0` 表示帧末。处理器将毫秒转换为采样索引，支持 Vpp / Vmax / Vmin / Mean；无效通道、空窗、未知特征、计算异常或非有限结果登记为无效测量。

v0.9.2 新增 `feature="Ratio"`，通过 `numerator_tag` / `denominator_tag` 引用两个不同的标量规格，不能自引用。MeasurementProcessor 先计算本帧全部标量，再从标量结果副本计算比值，禁止 ratio 引用 ratio。源缺失、NaN 或分母绝对值小于 `RATIO_MIN_DENOM_ABS=1e-9` 时不产出比值，将原因写入 `invalid_reasons[tag]`；同一 tag 的告警按 1 秒节流。比值规格不使用自身通道。

`FittedSnapshot` 包含 `sequence_num`、`event_measurements`、`invalid_reasons`、`timestamp`、`pipeline_latency_ms`、`source`、`device_generation`、`measurement_revision` 和原帧时间 `acquired_at`。无效项不出现在有效测量字典中，`get_invalid(tag)` 读取无效原因。FeedbackManager 遇到无效项时让对应 worker 自动暂停，该帧不进入 PID。测量字典以 `MeasurementSpec.tag` 为 key，不含波形。`get()` 另支持 `meta:seq` / `meta:timestamp` / `meta:latency`；`as_flat_dict()` 只复制测量字典，不为反馈生成旧 `event:` / `raw:` 前缀或 meta 项。

## 采集和配置

DeviceConfig 默认 16 通道、30,000 Sa/s、15,000 点，`acquisition_mode="continuous"`。ART CONTINUOUS 保持采集 Task，通过 TriggerDetector 切出触发帧；FINITE 使用有限采集及 rearm。读取失败立即结束当前采集并报告原始异常；统一的一次重连属于 DeviceManager/ConfigWorker 生命周期，不能移到 Web handler 或回调。驱动层不保留独立重连线程或多层恢复预算。

### 状态机和会话

`DeviceManager` 是采集生命周期的唯一所有者。构造应用/调用 `ScopeApplication()` 不打开设备；`ScopeApplication.start()` 启动线程与异步消费者，但 ConfigWorker 以 `auto_start=False` 运行，不打开 ART/模拟器、不应用配置、不放行输出。初始状态为 `stopped`；只有第一次显式 `ConfigControl.submit(..., action="apply")` 才进入 `starting`。显式 `--mock` 只创建模拟器并进入 `simulating`；普通模式只走 ART，首次失败不构造模拟器，释放失败实例后最多自动恢复一次。

| 状态或事件 | 处理与后继状态 |
| --- | --- |
| `starting` | 绑定独立会话，再打开、配置和启动。成功进入 `healthy` 或 `simulating`，失败进入 `error` |
| `healthy` / `simulating` | 已启动，真实输出还需健康 ART、用户许可和匹配的新帧 |
| `stalled` | ART 采集进度超时，撤销输出许可并保留运行配置；排队一次设备线程重连。旧会话不能恢复健康，也允许显式重配或退出 |
| `recovering` | 首次失败撤销许可，设备线程最多重连一次。新会话收到有效且未过期的帧后恢复健康，心跳/Task 创建成功不能替代首帧 |
| 驱动上报 `stopped` | 排队一次设备线程重连；旧会话的帧和 healthy 均不能解除故障。重连再次失败则 error/ requires_attention 锁存 |
| `reconfiguring` | 撤销旧绑定和输出许可，释放旧设备，再进入 `starting`。未释放成功进入 `error` |
| `error` | 允许新的显式配置请求。若有尚未释放的句柄，先重试关闭，未成功时禁止再建 Task |
| 恢复失败 | error + requires_attention 锁存并清除有效显示；Web/`authoritative_state` 展示故障消息/编号，第一阶段无 UI 弹窗或 retry 路由（第二阶段）；核心仍允许显式 retry 或重新应用配置。保留 fatal 兼容状态，但不自动保存或重启 |
| `stopping` | 请求退出即撤销许可，禁用后续启动。关闭成功进入 `stopped`，若关闭失败则保留 `error`，仅允许重试关闭 |

每次状态转换递增 `generation`，不会因重复健康通知重新授权。启动尚未返回时，同步到达的帧只暂存最新一份。成功提交才给它标记新代次并发布，失败则丢弃。普通帧在复制前记录时间，复制后复核会话及代次，旧回调不能替新设备组帧或恢复许可。读取失败时，连续模式丢弃未完成的触发帧。读故障结束原会话，新恢复会话的首帧通过有效性和时效检查后才恢复健康。有限模式正常等待 DONE 时不提前取数。自动重连先确认旧采集线程已退出，再启动新任务。

### 采集静默断流保护

每次 ART 启动成功开始独立计时，包含首帧前的等待。`DeviceManager.monitor_stream` 在 `async-worker` 异步线程每 100 ms 检查一次单调时钟和内存中的进度，无需新帧、浏览器连接或设备操作锁。检查不调用驱动，不做 ping、复位或自动重启。模拟器和隔离通讯测试不启动运行会话断流判定；等待重连首帧的会话也监控进度超时，再次失败后停止恢复。有限采集正常等待外部触发保留进度，不误报重连失败。

下表中 `F = record_length / sample_rate` 为一帧时长，`B = max(record_length // 8, 1024) / sample_rate` 为连续读取块时长，`R = read_timeout`，单位均为秒。时限随实际启动的配置重新计算。

| 模式 | 时限 | 可刷新进度的事件 |
| --- | --- | --- |
| 连续 | `max(1.5, 3F, 2B, R + 0.5)` | 非空采样块或有效帧。软件触发可能长时间等不到边沿 |
| 有限、启用硬件触发 | `max(1.5, 3F, F + R + 0.5)` | 有效帧，或每 0.5 s 正常返回的 DONE 等待。已有读故障时不计入等待 |
| 有限、关闭硬件触发 | 同上 | 仅有效帧，空等 DONE 不刷新进度 |

默认连续配置的时限为 5.5 s。到达时限即锁存，下一次检查前到达的迟帧也不能掩盖中断。连续模式丢弃跨越间隙的半帧。监控先发布 `stalled` 并排队一次自动重连。设备线程释放原会话，重连候选启动后保持 `recovering`；仅在当前恢复绑定收到来源正确、有效且未过期的帧后恢复 `healthy`，用新代次发布首帧。各次状态转换均换代，`config_revision` 不变。恢复后的真实输出仍需手动放行和放行后的新帧。

等待触发只证明采集线程仍在推进。若硬件一直不产生 DONE 且等待正常返回，软件无法区分外部信号一直未触发和硬件丢失触发。此时旧测量值仍受写前时限保护。检查周期受线程调度影响，不能强制中断已发出的 RPC 或卡住的原生驱动调用。

### 配置应用和通讯测试

1. 第一阶段 Vue 设备表单是草稿；`GET /api/config` 读取的用户/默认文件只回填草稿，不应用硬件。JSON 显式序列化设备数据类；显式 `POST /api/device/apply` 经 `ConfigControl` 提交完整 7 个 `art_params` + 10 个 `DeviceConfig` 字段。
2. `ConfigWorker` 消费 `config.change`，按编号去重。`DeviceManager` 在停机前检查参数、通道与量程。预检拒绝保留当前会话。
3. 合法应用先进入 `reconfiguring`（首次从 `stopped` 直接进入 `starting`）。旧设备停止、关闭后用新实例尝试所请求的配置：显式 mock 启动 `SimulatorDevice` 并进入 `simulating`；非 mock 启动所请求的 ART 配置并进入 `healthy`。成功后更新受管理器保护的配置副本，`config_revision` 增加一次。
4. 非 mock 新设备失败时先释放候选实例。原来运行 ART 时用上次已接受的参数和 DeviceConfig 新建实例恢复。这就是本次故障唯一一次自动重连；无法启动、读取再次失败、首帧无效或进度再次超时则保留需要人工处理的错误状态。恢复保留原版本号，不计入成功应用。任何路径都不触发模拟回退；显式 mock 的失败只进入人工处理，绝不构造 ART。
5. 通讯测试与应用串行，由核心 `ConfigControl`/`ConfigWorker` 保留。同一 ART 设备运行时，临时订阅 `frame.raw` 等待同代次新帧，不对活动 Task 额外读取。故障停止且没有活动会话时用独立测试实例，测试数据和终止故障不会发布到运行会话。显式 `--mock` 拒绝 `test`/`retry` 硬件请求，但允许 `apply` 启动模拟器；第一阶段 Web 不暴露 test/retry 路由。
6. `ScopeApplication.stop()` 先关闭设备/测量/反馈命令入口并撤销许可，使排队请求收到退出/不可用回执；随后停止测量、反馈与异步任务并等待设备线程完成释放。正在调用的原生驱动返回后由设备线程清理；有界等待线程退出，不能强行中断卡死的原生调用。`stop()` 幂等。

配置应用会中断采集，没有帧边界原子切换保证。成功回执确认驱动已接受启动，首帧、硬件读回和物理闭环需分别验证。结果字段和队列语义见 [EventBus 规范](../specs/EVENTBUS_SPEC.md)。

## 启动与文件恢复顺序

第一阶段启动顺序：`ScopeApplication` 构造服务与锁存订阅 → `start()` 启动测量线程、异步消费者/监控/指标与 RPyC → 启动 ConfigWorker（不自动启动设备）→ Web 接受请求。服务就绪不等于已应用配置、已收到首帧或已获准真实输出。`scope.main` 在启动任何后台资源前检查前端构建资源。

配置读取只产生草稿；保存只写用户文件。应用设备、提交测量与（第二阶段）恢复反馈是独立的显式操作，各自有 completion/状态回执，无法跨三者原子回滚。旧 Qt `MainWindow` 的“等待测量回执后恢复反馈批次、旧加载/新编辑取消未投递恢复”编排随 `scope/ui/` 删除，**第一阶段不自动恢复 `feedback_workers`**；`FeedbackControl` 仍保留 `load_batch`、`expected_measurement_revision` 与整批校验语义，第二阶段在 application/Web 层重建恢复编排与取消契约。第一阶段保存/重启后回读的 `feedback_workers` 只是草稿，不连接真实目标、不创建 sender。

## ART 验收路径

[验收工具](../../scripts/art_acceptance.py)与第一阶段服务复用 `create_runtime_bus()`、`ConfigWorker`、`DeviceManager`、`MeasurementConfigWorker` 和 `MeasurementProcessor`。配置预检和报告复核均不启动采集。明确选择实机运行时，管理器从首个会话开始使用经过校验的 `initial_settings`，与 `ScopeApplication` 一样禁止模拟回退，保留一次原 ART 配置恢复路径。验收工具仍把 restored 或任何故障状态判为失败，不以恢复成功替代正常采集证据。

验收进程不构造 `ScopeApplication`、Web 服务、反馈管理器或 RPyC 服务。设备线程执行启动、测试、应用与退出，测量线程计算所有启用通道的均值和峰峰值。主线程运行 asyncio 采集进度检查、测量命令及验收步骤。原始帧订阅只索引帧头，按设备代次、帧号和采集时间配对测量结果。主线程写入 JSONL 并在结束时记录资源回收情况。离线测试仅替换厂商 Task 和外部输出，验证边界见 [ART 采集验收](../guides/ART_ACCEPTANCE.md)。

## 反馈调度与保护

1. MeasurementProcessor 发布结果时，反馈订阅先在测量线程中锁存已订阅 tag 的无效原因。普通测量仍经过原有有界队列。锁存器只更新内存，不调用 worker 或执行 I/O。
2. Manager 在 asyncio 线程优先处理锁存原因，再分发普通值。每个 worker 按需启动至多一个消费协程，发送慢时只保留一个待处理新值。暂停时仍刷新有效读数。
3. 同一设备的任务在异步锁内取最新值、执行 PID 和发送。其他设备继续处理数据。建连、探活、远端代理访问和连接关闭都在 executor 中执行。移除、换目标、重载会先撤销许可，后台回收旧任务，停止 Manager 时等待回收。
4. 实际写入前核对设备代次、原帧采集时间、测量项版本、任务版本和输入保护。网络调用一旦发出无法撤回。

## 差异与历史

当前证据见 [NOW](../current/NOW.md)，后续验收见 [待办](../status/ACTIVE_TODO.md)。`scope/processing/`、FeedbackSlot、DataSubscription、PidFeedbackSlot 和 dispatch_raw 已退出当前架构。Qt UI、`UIBridge`、`MainWindow`、`ScopeApp` 与 Qt 依赖已随 V5 删除，由 Git 历史与旧归档追溯。第一阶段仍未补齐的能力（ART 通讯测试/retry、完整测量/Ratio/窗口/趋势/平台提醒、反馈编辑与自动恢复）列在 [待办](../status/ACTIVE_TODO.md)，不要按本页的保留核心契约推断已存在对应 Web 操作。

topic 参数和队列语义只在 [EventBus 规范](../specs/EVENTBUS_SPEC.md) 维护；反馈行为只在 [反馈规范](../specs/FEEDBACK_SPEC.md) 维护。
