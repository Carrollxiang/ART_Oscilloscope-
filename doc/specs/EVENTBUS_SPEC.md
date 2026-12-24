---
kind: reference
status: active
scope: runtime.eventbus-contract
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue working tree; ScopeApplication + Starlette Web + Vue, Qt removed; device test/retry, feedback Web editing, config restore and local measurement history recorder consumer added
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# EventBus 接口与队列语义

以 [ScopeApplication 和验收工具共用的 topic 注册](../../scope/runtime/topics.py) 和 [EventBus 实现](../../scope/runtime/event_bus.py) 核对。架构约束见 [AGENTS](../../AGENTS.md)，线程分工见 [架构](../project/ARCHITECTURE.md)。

本次核对覆盖 `codex/vue` 的设备 test/retry、Web 反馈编辑、配置恢复编排与首版本地测量历史记录器；topic 集合未增加，记录器只作为现有 topic 的额外订阅者使用独立容量。行为契约见 [历史记录规范](HISTORY_SPEC.md)，证据范围与结果见 [NOW](../current/NOW.md)，不包含实机验收。

## 长期测量记录消费者

历史记录器（`scope/history/`，由 `ScopeApplication` 管理 `HistoryRecorder`）只消费既有 topic：`frame.fitted`、`measurement.status`、`feedback.status`、`device.status`。它不是新的 topic，不参与测量计算、设备健康判断或反馈许可；记录失败只体现在 `GET /api/state.history` 与日志。

- `EventBus.subscribe(topic, *, on_publish=None, maxsize=None)` 支持可选的单订阅者容量覆盖。记录器使用独立容量（`frame.fitted` 1024，`measurement.status`/`feedback.status`/`device.status` 各 64；测试可注入更小值），其他订阅者继续使用 topic 注册的默认容量；该覆盖只作用于该订阅队列，不修改 topic 注册或既有订阅者。
- 记录器通过既有 `on_publish` 捕获 `measurement.status`/`feedback.status`/`device.status` 的实际发布单调时刻，与 `frame.fitted.acquired_at` 同基准（`time.perf_counter`）交错处理；明显不同基准（>300 s）时回退观测时刻。`MeasurementStatus` 另带 `timestamp: float = time.perf_counter`（`compare=False`，与 `specs` 同为加性字段）供该排序；无发布时刻的手工状态仍按状态优先处理，旧 revision 帧不会被误套新定义。
- 记录器订阅使用丢弃回调统计 `queue_drop` 缺口，回调只做有界内存统计，不执行 I/O。队列满时仍按 topic 的 `drop_oldest` 策略淘汰旧项；`measurement.status` 被合并导致事件内定义无法匹配时记录 `unknown_definition` 并跳过该帧，不按最新定义猜测旧帧。
- 记录器不新增控制 topic，也不发布任何 topic；它不向测量/反馈/设备链路写回状态。

## 平台诊断载荷

不新增 topic。`MeasurementSpec` 增加 `plateau_check: bool = False`、`plateau_abs_v: float = 0.01`、`plateau_rel: float = 0.05`；容差必须非负且有限。配置文件显式保存这些字段，经原有 MeasurementControl 完整快照提交。

`frame.fitted` 的 `FittedSnapshot.plateau_quality` 是 tag → PlateauQuality，包含 `mean`、`vpp`、`limit`、`sample_count`、`start_ms`、`end_ms`、`exceeded`。只为启用检查且可计算的 Mean 生成。超限仅是诊断，不加入 `invalid_reasons`，不从 `event_measurements` 删除值。既有无效测量语义及按 tag 锁存保持不变。

超限只作为 `plateau_quality` 诊断随 `FittedSnapshot`/WS `measurement` 消息传递，不承担反馈业务。Vue 对当前设备代次与测量 revision 匹配快照中的 `exceeded` 项显示非模态平台告警（均值、Vpp、阈值、窗口），同 tag 30 秒内不重复提示，并提示“反馈继续运行，请核对窗口位置”；不暂停 worker、不清除有效测量，旧快照不触发提醒。`ScopeApplication` 与 Web 只透传诊断字段，不重新计算平台特征。显示读数只在来源、代次与当前测量版本匹配时配对，不从波形或缺帧推断状态。

## 现行 topics

maxsize 是每个订阅队列的容量，不是全 topic 共用容量。

| Topic | Payload | maxsize | 策略 | 生产者 → 消费者 |
| --- | --- | --- | --- | --- |
| `frame.raw` | RawFrame | 2 | drop_oldest | DeviceManager → MeasurementProcessor、每连接 WebSocket 波形投影、临时通讯测试订阅 |
| `frame.fitted` | FittedSnapshot | 2 | drop_oldest | MeasurementProcessor → ScopeApplication 状态锁存、WebSocket 测量投影、FeedbackManager、历史记录器（独立容量覆盖） |
| `config.change` | ConfigChange | 8 | block | Web 设备接口（apply/test/retry）、验收工具和通讯测试 → ConfigControl → ConfigWorker |
| `config.result` | ConfigResult | 32 | drop_oldest | ConfigControl / ConfigWorker → 事件观察者（Web 以原请求 completion 为准） |
| `measurement.specs.changed` | MeasurementSpecsChanged | 4 | drop_oldest | MeasurementControl → MeasurementConfigWorker，编辑或整体替换 |
| `measurement.remove` | MeasurementSpecsChanged | 8 | drop_oldest | MeasurementControl → MeasurementConfigWorker，单行删除后的完整快照 |
| `measurement.result` | MeasurementResult | 32 | drop_oldest | MeasurementControl → 事件观察者（Web 以原请求 completion 为准） |
| `measurement.status` | MeasurementStatus | 1 | drop_oldest | MeasurementProcessor → ScopeApplication/Web state、FeedbackManager、历史记录器（独立容量覆盖）和写前检查 |
| `feedback.worker.command` | FeedbackCommand | 32 | block | RPyC / Web 反馈操作与配置恢复 / 共享控制入口 → FeedbackControl → FeedbackCommandWorker |
| `feedback.status` | FeedbackStatusSnapshot | 2 | drop_oldest | FeedbackManager → ScopeApplication 锁存 → Web state / `GET /api/feedback` / RPyC 查询、历史记录器（独立容量覆盖） |
| `device.status` | DeviceStatus | 1 | drop_oldest | DeviceManager → ScopeApplication/Web state、FeedbackManager、历史记录器（独立容量覆盖）和 worker 写前检查 |
| `runtime.metrics` | RuntimeMetricsSnapshot | 2 | drop_oldest | ScopeApplication 周期任务 → 诊断消费者（如 scripts/mem_profiler.py） |

`device.status` 使用不可变的 [DeviceStatus](../../scope/runtime/device_status.py)，由 DeviceManager 发布。字段包括 `generation`、`source`、`state`、`message`、`config_revision`、`active` 和 `silence_timeout_s`。状态转换规则见 [设备状态机](../project/ARCHITECTURE.md#状态机和会话)。

表中 maxsize 是 topic 的默认注册容量；历史记录器的容量覆盖只作用于自己的订阅队列（见上文“长期测量记录消费者”），其他订阅者不受影响，也不表示 topic 容量被提高了。

- 每次状态转换递增 `generation`。只有正代次、`source=art` 且 `state=healthy` 才具备真实输出的设备条件。FeedbackManager 通过自己订阅队列的 `snapshot()` 读取最新状态，不出队。中间状态被覆盖也会因代次改变撤销旧许可。
- `config_revision` 从 0 开始，仅成功应用新配置才递增。`active` 在健康、模拟、断流或恢复中提供已启动配置的只读摘要，包括设备名、通道、采样率、每帧点数、模式及适用的 ART 触发和读取参数。其他状态为 `None`。应用失败后请同时核对来源和状态。
- `silence_timeout_s` 是当前 ART 的静默时限，也是实际写入时原帧的最长有效时间。无活动 ART 配置时为 0。`stalled` 和恢复各自换代，均保留配置版本。计算方式见 [采集静默断流保护](../project/ARCHITECTURE.md#采集静默断流保护)。
- `incident_id` 将一次失败、自动重连及最终结果关联；`recovery_attempt` 为 0 或 1。`requires_attention=True` 表示恢复已停止，需人工处理。最终错误包含首次与再次失败原因和日志路径，不依赖 UI 收到每一条中间状态。`fatal` 不再触发程序重启；生产恢复失败使用锁存的 `error`。
- 自动恢复由 ConfigWorker 调用 DeviceManager，在设备线程执行；不新增 EventBus topic。采集线程健康回调只报告故障，UI 只提交命令和展示状态。硬件模式始终不回退模拟器。
- `runtime.metrics.device` 包含 `state` 和累计 `stalls`。有 ART 会话时另含 `phase`（`starting`、`samples`、`waiting_trigger` 或 `frame`）、`silence_timeout_s`、`progress_age_s`、`frame_age_s`。没有帧时帧龄为空，正常等待触发期间帧龄可以大于进度年龄。
- Web 每连接投影和反馈使用独立有界队列。此状态 topic 不重放历史，也不替代逐请求的 `config.result`；无浏览器连接时 `ScopeApplication` 仍锁存状态。

第二阶段新增的设备、反馈与恢复路由没有增加 topic：恢复阶段由 `ScopeApplication` 在进程内记录并经 `GET /api/state` 投影（前端在 `applying_*` 期间轮询），不发布新的 EventBus 事件。

## API 与背压

- `register_topic(topic, maxsize, on_drop)` 幂等；重复注册保留首次配置。
- `subscribe(topic, *, on_publish=None, maxsize=None)` 返回独立 BoundedQueue；未注册 topic 抛 KeyError。`maxsize` 缺省使用 topic 默认注册容量，提供时仅覆盖该订阅队列（正整数；历史记录器用它获取独立较大容量），不修改 topic 注册或其他订阅者。`unsubscribe(topic, queue)` 幂等移除订阅；topic 注册保留。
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

Web 现行设备入口：`POST /api/device/apply`（完整 7 个 `art_params` + 10 个 `DeviceConfig` 字段，action=apply）、`POST /api/device/test`（与 apply 相同请求体，action=test；测试成功不提交配置，不改变设备代次与 `config_revision`）、`POST /api/device/retry`（请求体必须为 `{}`，以空参数与默认 `DeviceConfig` 提交 action=retry，由核心使用最后已生效配置，绝不读取页面草稿）。三者均经共享 `ConfigControl` 异步等待原 completion；`test_passed` 不能解释为配置生效或设备健康，`retry` 在模拟模式或无故障上下文返回 `mock`/`invalid` 等业务结果。显式 `--mock` 拒绝 `test`/`retry` 硬件请求，但允许 `apply` 启动模拟器。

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

`measurement.status` 承载已生效的完整只读状态。`revision` 是处理器的提交版本，`tag_versions` 把仍存在的 tag 映射到其定义最后发生变化的版本。比值的分子或分母定义变化时同步换版。首版历史记录在这些字段之外增加带默认值的 `specs: tuple[MeasurementSpec, ...] = ()` 与 `timestamp: float`（默认 `time.perf_counter()`，均 `compare=False`）：`MeasurementProcessor.set_specs` 在同一把锁内发布与 `tag_versions` 同一版本的完整不可变定义快照和发布时刻，供记录器按版本关联定义并和帧 `acquired_at` 排序；既有 HTTP/WS 状态渲染仍只输出 `revision/tag_versions`，不改变既有响应形状，`specs` 缺失而 `tag_versions` 非空时记录器按 `unknown_definition` 处理而不猜测（`specs` 与 `tag_versions` 均空表示删除全部定义）。`ScopeApplication` 锁存最新状态，Web state/WS 与反馈按最新版本清除或过滤旧数据，不依赖逐条删除通知或新帧。Web state 所读的版本与完整定义必须来自 `MeasurementProcessor.state_snapshot()` 的同一次加锁快照，不能分别读取 status/specs 后拼成可能跨版本的组合。`runtime.metrics.measurement_config_worker` 返回取出、应用、跳过数 `changes_received` / `changes_applied` / `changes_skipped`、两队列待处理总数 `queue_size` 和包含拒绝、替代、退出在内的终态计数 `outcomes`。

### 反馈命令与状态

`FeedbackCommand` 支持 add / pause / resume / remove / update_pid / update_target / load_batch / set_setpoint。按动作携带 `config`、`raw_config`（Web add 由 Manager `parse_worker_config` 权威校验）、`pid_config`、`target`（`update_target` 可为 `null` 显式移除；未提供时兼容旧调用从 `config.target` 读取）、`config_list`、`setpoint`、`expected_pid_revision` 或 `expected_measurement_revision`。`request_id` 关联进程内 `completion` Future。Future 不进入 RPyC 返回值或 JSON 配置。

`FeedbackCommandWorker` 持有业务订阅并提供绑定该队列的 `FeedbackControl`。UI、启动恢复、文件加载与 RPyC 共用此入口。入口在同一锁内编号和发布，通过 `confirm` 单独确认消费者接收。旁听者接收不能掩盖队列满或业务订阅缺失。未入队、退出、跳过、失败和成功都完成回执。等待超时不会取消已提交的命令。

Web 现行反馈入口（写操作全部经 `FeedbackControl`，不直接调用 Manager 写方法）：

| 路由 | 请求体 | 对应 action / 语义 |
| --- | --- | --- |
| `GET /api/feedback` | — | 从 Manager 当前 worker 对象读取完整编辑数据：`{ok, workers:[{worker_id, measurement_key, status, pid_revision, pid_config(10 字段), target:null\|目标对象}], running_count, total_count}`；不依赖旧状态或草稿 |
| `POST /api/feedback/workers` | `{worker_id, measurement_key, pid_config, target}` | `add`；重复 ID、非法 PID/目标由 Manager 权威拒绝 |
| `PUT /api/feedback/workers/{worker_id}/pid` | `{pid_config, expected_pid_revision}` | `update_pid`；旧版本或非法值拒绝且不改 worker、不递增版本 |
| `PUT /api/feedback/workers/{worker_id}/target` | `{target: null\|目标对象, expected_pid_revision}` | `update_target`；`null` 显式移除目标；旧版本拒绝；成功后暂停等待人工恢复 |
| `POST /api/feedback/workers/{worker_id}/pause`、`/resume` | `{}` | `pause` / `resume`；`resume` 只是人工放行请求，不授予许可，能否运行仍由核心健康、时效、版本与输出许可决定 |
| `DELETE /api/feedback/workers/{worker_id}` | 无 body | `remove` |
| `POST /api/feedback/batch` | `{configs, expected_measurement_revision}` | `load_batch`；整批原子校验，失败保留原任务，执行时校验实际测量 revision |

反馈响应统一为 `{ok, action, worker_id, request_id, change_id, error_code: str|null, message}`（7 字段）；成功时 `error_code=null`。业务拒绝返回 HTTP 200 `ok:false`、`queue_full`/`service_stopping` 返回 503，均不携带 `outcome`；只有等待超时返回 504，在此 7 字段之外另带 `outcome:"unknown"`、`error_code:"wait_timeout"`，保留请求编号，核心命令不被取消。写请求沿用 cookie、同源 Origin 与 `X-Scope-Token`，并做严格 JSON/大小边界检查；`GET` 不要求写令牌。`GET /api/feedback` 提供完整编辑数据，实时运行状态仍以 `feedback.status` 的 state 投影为准；resume 回执成功不表示 worker 正在运行。

恢复编排由 `ScopeApplication` 拥有，启动恢复与 `POST /api/config/restore` 共用同一实现，不依赖浏览器连接或新帧：

- 启动恢复：`scope.main` 以 `restore_config_on_start=True` 构造并让 Web 共用同一 `SettingsStore`；`ScopeApplication` 构造默认 `False`（不读取真实用户配置，默认 `config/config.json`，供单测/嵌入调用方显式开启）。只恢复配置中的 `measurements` 与 `feedback_workers`，不应用 `device`、不打开设备、不等待帧；真实目标 worker 保持暂停、不创建 sender，直到本地操作员手动放行。
- 显式恢复：`POST /api/config/restore` 请求体精确 `{config, restore_feedback}`；只恢复 `measurements` 与（`restore_feedback=true` 时）`feedback_workers`，不保存文件、不应用 `device`。
- 顺序与失败：提交完整测量快照，只有 completion `applied` 且取得实际 `status.revision` 后才以该 revision 提交 `load_batch(expected_measurement_revision=实际 revision)`；测量失败、超时或取消不投递反馈并保留原 worker；反馈批次失败整批保留原 worker；`feedback_workers` 缺失时不提交批次、显式 `[]` 提交空批次；配置读取失败使恢复进入失败终态但服务继续运行。
- 取消与并发：新的恢复或任一 Web 手动反馈写操作在恢复锁内取消“尚未投递反馈”的旧恢复，并保证检查与投递之间不被插入；已投递的批次不撤回，按 EventBus 顺序与 `expected_measurement_revision` 执行；旧恢复的取消或完成不覆盖新恢复状态与 worker；服务退出取消未完成恢复。每阶段恢复等待上限为 `ScopeApplication.restore_timeout_s`（默认 10 s），与 Web `action_timeout_s`（默认 10 s）为两层。HTTP 等待超时：反馈尚未投递时取消该恢复并返回 `outcome=unknown`、`error_code=wait_timeout`；已投递时只结束等待并返回未知，不撤回核心命令；超时/expired 不补投反馈。
- 响应：`{ok, restore_id, outcome, message, measurement_revision, measurement, feedback, [error_code]}`；`outcome` 可为 `applied`、`measurement_invalid`、`measurement_<outcome>`、`feedback_failed`、`cancelled`、`unknown` 以及启动加载失败的 `config_invalid`/`config_load_failed`；`measurement` 同 `PUT /api/measurements` 结果体，`feedback` 同反馈命令响应。`applied` 为 HTTP 200 `ok:true`；`cancelled`/`measurement_*`/`feedback_failed` 等失败终态为 HTTP 200 `ok:false`；只有 `unknown`（含等待超时）为 HTTP 504 并附 `error_code:"wait_timeout"`。
- 状态：`GET /api/state` 与 WS `state` 增加只读 `restore`：`{known:true, restore_id, source:"startup|web|none", phase:"idle|applying_measurements|applying_feedback|applied|failed|cancelled", outcome, message, measurement_revision}`；初始 `idle`/`restore_id=0`。恢复不增加 EventBus topic，WS 不单独推送恢复阶段变化，仅在初始 `state` 与既有状态事件触发重读时携带最新 `restore`；前端在 `applying_*` 期间有限轮询 `GET /api/state` 直到终态，不依赖新帧。

任务批次语义见 [反馈规范](FEEDBACK_SPEC.md)；实现入口见 [application.py](../../scope/application.py) 的 `start_restore`/`_execute_restore`、`cancel_pending_restore`/`expire_restore` 与 `submit_feedback_command`。

`FeedbackStatusSnapshot` 包含 workers、running_count、total_count 和 timestamp；各 worker 状态包括读数、误差、PID 参数、目标信息、sender_error、stop_reason、frames_skipped、frames_coalesced 和 pid_revision。帧分发触发的全量快照限至 10 Hz，控制变更立即发布。`ScopeApplication` 在 `start()` 后独立订阅并锁存最新快照，无采集帧/无浏览器连接时也更新 `authoritative_state()`。`ScopeApplication` 默认不恢复 `feedback_workers`，`scope.main` 默认只恢复测量/反馈且不放行真实输出；`feedback.known:false` 不得默认成空闲。

## 验证与修改规则

跨线程路径见 [Web 端到端用例](../../tests/e2e/test_web_flow.py) 和 [ART 验收用例](../../tests/e2e/test_art_acceptance.py)。设备用例见 [test_device_manager.py](../../tests/test_device_manager.py) 和 [test_application.py](../../tests/test_application.py)。Web/配置契约见 [test_web.py](../../tests/test_web.py)、[test_phase2_web.py](../../tests/test_phase2_web.py)、[test_phase2_restore.py](../../tests/test_phase2_restore.py)、[test_offline_tests.py](../../tests/test_offline_tests.py)、[test_config_manager.py](../../tests/test_config_manager.py)。历史记录消费者与 `subscribe` 容量覆盖见 [test_history_recorder.py](../../tests/test_history_recorder.py)、[test_history_viewer.py](../../tests/test_history_viewer.py)、[test_history_integration.py](../../tests/test_history_integration.py)、[test_history_e2e.py](../../tests/test_history_e2e.py)（`--group history`）；其他相关回归文件包括 [test_event_bus.py](../../tests/test_event_bus.py)、[test_measurement_control.py](../../tests/test_measurement_control.py)、[test_feedback_command_worker.py](../../tests/test_feedback_command_worker.py) 和 [test_feedback_manager.py](../../tests/test_feedback_manager.py)。测试范围及最新结果只在 [NOW](../current/NOW.md) 维护。

topic 改动须同时更新本表、生产/消费路径、必要测试和 AGENTS 的 topic 列表；实机和端到端验收见 [待办](../status/ACTIVE_TODO.md)。
