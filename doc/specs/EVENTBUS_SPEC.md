---
kind: reference
status: active
scope: runtime.eventbus-contract
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-22"
applies_to: codex/vue first-stage working tree; ScopeApplication + Starlette Web + Vue, Qt removed
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# EventBus 接口与队列语义

以 [ScopeApplication 和验收工具共用的 topic 注册](../../scope/runtime/topics.py) 和 [EventBus 实现](../../scope/runtime/event_bus.py) 核对。架构约束见 [AGENTS](../../AGENTS.md)，线程分工见 [架构](../project/ARCHITECTURE.md)。

本次核对覆盖 `codex/vue` 第一阶段的设备、测量、反馈、服务化与验收流程；topic 集合和队列契约未变，Qt 消费端由 `ScopeApplication` 锁存与 `scope/web.py` 投影接替。证据包含离线/TestClient/构建、真实 Edge 浏览器隔离 mock 闭环与全新无 Qt 临时 venv 闭环，不包含实机验收。

## 平台诊断载荷

不新增 topic。`MeasurementSpec` 增加 `plateau_check: bool = False`、`plateau_abs_v: float = 0.01`、`plateau_rel: float = 0.05`；容差必须非负且有限。配置文件显式保存这些字段，经原有 MeasurementControl 完整快照提交。

`frame.fitted` 的 `FittedSnapshot.plateau_quality` 是 tag → PlateauQuality，包含 `mean`、`vpp`、`limit`、`sample_count`、`start_ms`、`end_ms`、`exceeded`。只为启用检查且可计算的 Mean 生成。超限仅是诊断，不加入 `invalid_reasons`，不从 `event_measurements` 删除值。既有无效测量语义及按 tag 锁存保持不变。

超限只作为 `plateau_quality` 诊断随 `FittedSnapshot`/WS `measurement` 消息传递，不承担反馈业务。第一阶段 Web 不提供平台告警弹窗或 30 秒限流提醒（旧 Qt 行为随 UI 删除，属第二阶段）；`ScopeApplication` 与 Web 显示只展示读数/无效原因，不重新计算平台特征。显示读数只在来源、代次与当前测量版本匹配时配对，不从波形或缺帧推断状态。

## 现行 topics

maxsize 是每个订阅队列的容量，不是全 topic 共用容量。

| Topic | Payload | maxsize | 策略 | 生产者 → 消费者 |
| --- | --- | --- | --- | --- |
| `frame.raw` | RawFrame | 2 | drop_oldest | DeviceManager → MeasurementProcessor、每连接 WebSocket 波形投影、临时通讯测试订阅 |
| `frame.fitted` | FittedSnapshot | 2 | drop_oldest | MeasurementProcessor → ScopeApplication 状态锁存、WebSocket 测量投影、FeedbackManager |
| `config.change` | ConfigChange | 8 | block | Web 设备接口、验收工具和通讯测试 → ConfigControl → ConfigWorker |
| `config.result` | ConfigResult | 32 | drop_oldest | ConfigControl / ConfigWorker → 事件观察者（Web 以原请求 completion 为准） |
| `measurement.specs.changed` | MeasurementSpecsChanged | 4 | drop_oldest | MeasurementControl → MeasurementConfigWorker，编辑或整体替换 |
| `measurement.remove` | MeasurementSpecsChanged | 8 | drop_oldest | MeasurementControl → MeasurementConfigWorker，单行删除后的完整快照 |
| `measurement.result` | MeasurementResult | 32 | drop_oldest | MeasurementControl → 事件观察者（Web 以原请求 completion 为准） |
| `measurement.status` | MeasurementStatus | 1 | drop_oldest | MeasurementProcessor → ScopeApplication/Web state、FeedbackManager 和写前检查 |
| `feedback.worker.command` | FeedbackCommand | 32 | block | RPyC / 共享控制入口（第二阶段 Web 反馈操作）→ FeedbackControl → FeedbackCommandWorker |
| `feedback.status` | FeedbackStatusSnapshot | 2 | drop_oldest | FeedbackManager → ScopeApplication 锁存 → Web state / RPyC 查询 |
| `device.status` | DeviceStatus | 1 | drop_oldest | DeviceManager → ScopeApplication/Web state、FeedbackManager 和 worker 写前检查 |
| `runtime.metrics` | RuntimeMetricsSnapshot | 2 | drop_oldest | ScopeApplication 周期任务 → 诊断消费者（如 scripts/mem_profiler.py） |

`device.status` 使用不可变的 [DeviceStatus](../../scope/runtime/device_status.py)，由 DeviceManager 发布。字段包括 `generation`、`source`、`state`、`message`、`config_revision`、`active` 和 `silence_timeout_s`。状态转换规则见 [设备状态机](../project/ARCHITECTURE.md#状态机和会话)。

- 每次状态转换递增 `generation`。只有正代次、`source=art` 且 `state=healthy` 才具备真实输出的设备条件。FeedbackManager 通过自己订阅队列的 `snapshot()` 读取最新状态，不出队。中间状态被覆盖也会因代次改变撤销旧许可。
- `config_revision` 从 0 开始，仅成功应用新配置才递增。`active` 在健康、模拟、断流或恢复中提供已启动配置的只读摘要，包括设备名、通道、采样率、每帧点数、模式及适用的 ART 触发和读取参数。其他状态为 `None`。应用失败后请同时核对来源和状态。
- `silence_timeout_s` 是当前 ART 的静默时限，也是实际写入时原帧的最长有效时间。无活动 ART 配置时为 0。`stalled` 和恢复各自换代，均保留配置版本。计算方式见 [采集静默断流保护](../project/ARCHITECTURE.md#采集静默断流保护)。
- `incident_id` 将一次失败、自动重连及最终结果关联；`recovery_attempt` 为 0 或 1。`requires_attention=True` 表示恢复已停止，需人工处理。最终错误包含首次与再次失败原因和日志路径，不依赖 UI 收到每一条中间状态。`fatal` 不再触发程序重启；生产恢复失败使用锁存的 `error`。
- 自动恢复由 ConfigWorker 调用 DeviceManager，在设备线程执行；不新增 EventBus topic。采集线程健康回调只报告故障，UI 只提交命令和展示状态。硬件模式始终不回退模拟器。
- `runtime.metrics.device` 包含 `state` 和累计 `stalls`。有 ART 会话时另含 `phase`（`starting`、`samples`、`waiting_trigger` 或 `frame`）、`silence_timeout_s`、`progress_age_s`、`frame_age_s`。没有帧时帧龄为空，正常等待触发期间帧龄可以大于进度年龄。
- Web 每连接投影和反馈使用独立有界队列。此状态 topic 不重放历史，也不替代逐请求的 `config.result`；无浏览器连接时 `ScopeApplication` 仍锁存状态。

## API 与背压

- `register_topic(topic, maxsize, on_drop)` 幂等；重复注册保留首次配置。
- `subscribe(topic, *, on_publish=None)` 返回独立 BoundedQueue；未注册 topic 抛 KeyError。`unsubscribe(topic, queue)` 幂等移除订阅；topic 注册保留。
- `publish(topic, item, *, confirm=None)` 在总线锁外依次入队，默认返回成功接收的订阅队列数，没有订阅返回 0。指定 `confirm=queue` 时仍广播，只统计该订阅队列的接收结果，返回 0 或 1。返回值只确认入队，不确认业务执行，不提供多订阅者事务。EventBus 不做 payload 类型检查。
- DROP_OLDEST 满时丢旧保新，DROP_NEWEST 满时拒绝新项。`set_drop_callback` 的回调在队列更新并释放内部锁后运行，允许读取队列和发送回执。
- BLOCK 只有调用 `BoundedQueue.put(item, timeout>0)` 才会等待。`EventBus.publish` 使用默认 timeout=0，满队列立即拒绝。设备配置和反馈控制入口都检查入队结果并显式报告拒绝，不自动重试。
- `get_nowait()` 空时返回 None；`get(timeout)` 等待至有数据或超时。消费者自行轮询。可选的 `on_publish` 在发布线程按订阅同步执行，发生在尝试入队之前，只用于有界内存锁存，不执行设备调用、I/O 或 worker 状态变更。
- `metrics()` 返回各订阅 QueueStats：队列长度、put/get/drop 次数、最高长度、平均队列延迟。该延迟不是完整硬件闭环时延。

EventBus 是线程安全的进程内 pub/sub，没有网络或跨进程传输功能。RPyC 既用于反馈发送器，也用于默认开启的入站设定值服务；入站业务修改仍走上述 EventBus 命令链。

## 测量结果载荷

`frame.raw` 的 RawFrame 和 `frame.fitted` 的 FittedSnapshot 传递相同的 `source`、`device_generation`。默认 `unknown` 和代次 0 不可放行真实输出。两个载荷的 timestamp 分别记录到帧和测量完成的 `time.perf_counter()`，FittedSnapshot.acquired_at 复制原帧时间。只在本进程内比较。两者还携带 sequence_num，测量结果另有 `pipeline_latency_ms` 和 `measurement_revision`。后者对应本帧计算时的规格版本，独立于设备代次和设备配置版本。

处理器用 `event_measurements: dict[str, float]` 表示有效值，`invalid_reasons: dict[str, str]` 记录无效标量或比值的原因。`as_flat_dict()` 返回有效值副本，`get_invalid(tag)` 读取原因。反馈订阅按已跟踪的 tag 各保留一个最新原因，在 asyncio 线程处理前，后续有效帧和队列淘汰均不能清除它。锁存只覆盖已产出的测量结果，无法判断计算前被淘汰的原始帧。暂停、恢复和单槽调度详见 [反馈规范](FEEDBACK_SPEC.md)。

## 控制载荷

### 设备命令与回执

[ConfigChange / ConfigResult](../../scope/runtime/config_change.py) 在进程内关联命令和终态。面板、文件应用和通讯测试共享 ConfigWorker 提供的 [ConfigControl](../../scope/runtime/config_control.py)。`submit(params, config, action="apply")` 复制参数与设备配置，分配递增的 `change_id` 和唯一的 `request_id`，生成带 `timestamp`、`action`、`device_config`、`art_params` 和 `completion` 的命令。`action` 取 `apply`、`test` 或 `retry`。`retry` 仅在 `requires_attention` 时接收，忽略载荷中的草稿参数，使用管理器最近生效配置开启新的显式连接流程；模拟模式拒绝。ConfigWorker 是唯一业务消费者，额外订阅者接收命令不代表它已入队。

终态包含 `change_id`、`request_id`、`action`、`outcome`、`message`、`status`。`status` 是处理时的设备快照，入队前被拒绝时为空。`ok` 仅对 `applied` 和 `test_passed` 为真。

| outcome | 语义 |
| --- | --- |
| `applied` | 请求的 ART 配置已启动采集，版本递增。尚未证明收到新帧、设备读回一致或物理反馈已稳定 |
| `restored` | 请求失败，唯一一次自动恢复已用原配置启动 ART，状态为 recovering，尚待新会话有效帧验证；不计应用成功 |
| `failed` | 启动和恢复失败、释放失败、执行异常或其他未能完成的请求 |
| `test_passed` / `test_failed` | 收到新帧且测试完成，或测试、等待及清理失败。均不提交新配置 |
| `invalid` / `mock` | 参数或动作不合法；显式模拟模式拒绝 `test`/`retry` 等硬件访问（`apply` 合法启动模拟器并返回 applied） |
| `stale` | 编号不高于上次处理的命令，跳过执行。同一命令对象重复投递不会产生第二条终态 |
| `queue_full` / `unavailable` | 目标队列未接收，或设备服务当前不可用 |
| `shutdown` | 入口已关闭、命令排队时退出或正在执行的操作因退出被中止 |

`completion` 是单请求的进程内 Future，不写入 JSON。观察者可通过 `config.result` 收到同一份结果；Web 请求以原 `completion` 为准，异步等待时使用 shield，超时/客户端取消不取消或提前完成核心 Future。请以最新 `device.status` 显示运行配置，避免将历史回执当作当前设备状态；Web 超时返回 `outcome=unknown` 后要求重读状态、不自动重试。

`runtime.metrics.config_worker` 提供 `changes_received`、`changes_applied`、`changes_skipped`、`changes_rejected`、`outcomes` 和 `queue_size`。其中 applied 只统计成功应用，skipped 统计重复或过期，rejected 统计未入队，outcomes 按已取出命令的终态分类。命令排队成功不能计为应用成功。

### 测量命令与回执

应用内使用 `MeasurementConfigWorker.control` 提供的 [MeasurementControl](../../scope/runtime/measurement_control.py)；Web 层调用 `ScopeApplication.measurement_control`。单独嵌入/其他调用方也需使用这个共享入口。只有旁听者或没有绑定消费者时，入口返回 `unavailable`。调用 `submit(specs, removed_tag="", skipped_tags=(), source="ui")`，获取 [MeasurementSpecsChanged](../../scope/runtime/measurement_change.py)；Web 使用 `source="web"`。`change_id` 跨编辑和删除单调递增，`request_id` 唯一关联请求，`timestamp` 记录进程单调时间。`specs` 是冻结的 MeasurementSpec 元组，与源列表分离。改动规格时请新建实例或使用 `dataclasses.replace`。

- `replace` 通过 `measurement.specs.changed` 提交全量快照。批量加载或清空只发一次，空列表表示清空。
- `remove` 通过 `measurement.remove` 提交删除后的完整快照和非空的 `removed_tag`。旧式裸字符串不能代表一份完整配置，消费者会记录并忽略，外部发布者应迁移到共享入口。
- 每个请求只进入一个命令 topic。入口核对目标消费者的入队结果。Worker 合并两条队列，按序号处理，忽略已完成对象及过期编号。后续请求须包含此前编辑结果，不能只发差量。
- `skipped_tags` 列出 UI 尚未填完或不合法的草稿。应用的是有效规格子集，草稿对应的旧运行项会移除。重复标识、非法规格或与移除标识冲突则拒绝整个请求。已有比值引用的源被移除时，保留该比值定义，计算阶段报告缺失源。

`MeasurementResult` 含 `change_id`、`request_id`、`action`、`outcome`、`message`、`status`、`removed_tag` 和 `skipped_tags`。只有 `applied` 的 `ok` 为真，携带提交时的 `MeasurementStatus`。其余结果的 `status` 为空。

| outcome | 语义 |
| --- | --- |
| `applied` | 处理器已安装快照，版本递增。首个有效测量值仍需等待新数据 |
| `superseded` | 目标队列满，排队中的请求被后续快照替代，尚未执行 |
| `stale` | 编号不高于已经处理的请求，不回滚现状 |
| `invalid` / `failed` | 命令或规格校验失败，或处理器应用异常 |
| `queue_full` / `unavailable` | 目标队列未接收，或没有可用服务。当前默认队列满时淘汰旧项，拒绝策略也有终态 |
| `shutdown` | 入口已关闭或退出时请求还在等待执行 |

`completion` 是单请求的进程内 Future。取消等待不取消命令。每个对象只完成一次，`measurement.result` 广播同一终态，广播次序不保证等于提交次序。Web 请求等待原 completion（shield），超时返回 504 `outcome=unknown` 不取消核心；客户端重读状态而不是按缓存 revision 拒绝后续草稿。命令和回执均不写入配置文件。

`measurement.status` 承载已生效的完整只读状态。`revision` 是处理器的提交版本，`tag_versions` 把仍存在的 tag 映射到其定义最后发生变化的版本。比值的分子或分母定义变化时同步换版。`ScopeApplication` 锁存最新状态，Web state/WS 与反馈按最新版本清除或过滤旧数据，不依赖逐条删除通知或新帧。Web state 所读的版本与完整定义必须来自 `MeasurementProcessor.state_snapshot()` 的同一次加锁快照，不能分别读取 status/specs 后拼成可能跨版本的组合。`runtime.metrics.measurement_config_worker` 返回取出、应用、跳过数 `changes_received` / `changes_applied` / `changes_skipped`、两队列待处理总数 `queue_size` 和包含拒绝、替代、退出在内的终态计数 `outcomes`。

### 反馈命令与状态

`FeedbackCommand` 支持 add / pause / resume / remove / update_pid / update_target / load_batch / set_setpoint。按动作携带 `config`、`pid_config`、`config_list`、`setpoint`、`expected_pid_revision` 或 `expected_measurement_revision`。`request_id` 关联进程内 `completion` Future。Future 不进入 RPyC 返回值或 JSON 配置。

`FeedbackCommandWorker` 持有业务订阅并提供绑定该队列的 `FeedbackControl`。UI、启动恢复、文件加载与 RPyC 共用此入口。入口在同一锁内编号和发布，通过 `confirm` 单独确认消费者接收。旁听者接收不能掩盖队列满或业务订阅缺失。未入队、退出、跳过、失败和成功都完成回执。等待超时不会取消已提交的命令。

反馈恢复编排（在测量回执后提交带 `load_batch.expected_measurement_revision` 的批次、旧恢复取消）在旧 Qt 面板中实现，第一阶段尚未迁入 Web/application，列第二阶段待办；`FeedbackControl` 与 Manager 的批次校验/过期版本拒绝语义仍保留，第二阶段的调用方必须等待匹配的测量回执再提交。任务批次语义见 [反馈规范](FEEDBACK_SPEC.md)。

`FeedbackStatusSnapshot` 包含 workers、running_count、total_count 和 timestamp；各 worker 状态包括读数、误差、PID 参数、目标信息、sender_error、stop_reason、frames_skipped、frames_coalesced 和 pid_revision。帧分发触发的全量快照限至 10 Hz，控制变更立即发布。`ScopeApplication` 在 `start()` 后独立订阅并锁存最新快照，无采集帧/无浏览器连接时也更新 `authoritative_state()`；第一阶段 Web 不自动恢复 `feedback_workers`，`known:false` 不得默认成空闲。

## 验证与修改规则

跨线程路径见 [Web 端到端用例](../../tests/e2e/test_web_flow.py) 和 [ART 验收用例](../../tests/e2e/test_art_acceptance.py)。设备用例见 [test_device_manager.py](../../tests/test_device_manager.py) 和 [test_application.py](../../tests/test_application.py)。Web/配置契约见 [test_web.py](../../tests/test_web.py)、[test_offline_tests.py](../../tests/test_offline_tests.py)、[test_config_manager.py](../../tests/test_config_manager.py)。其他相关回归文件包括 [test_event_bus.py](../../tests/test_event_bus.py)、[test_measurement_control.py](../../tests/test_measurement_control.py)、[test_feedback_command_worker.py](../../tests/test_feedback_command_worker.py) 和 [test_feedback_manager.py](../../tests/test_feedback_manager.py)。测试范围及最新结果只在 [NOW](../current/NOW.md) 维护。

topic 改动须同时更新本表、生产/消费路径、必要测试和 AGENTS 的 topic 列表；实机和端到端验收见 [待办](../status/ACTIVE_TODO.md)。
