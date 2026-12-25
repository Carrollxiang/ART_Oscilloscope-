---
kind: reference
status: active
scope: feedback.contract
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue second-stage working tree; feedback core unchanged, Web feedback editing/restore and Vue UI added
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 反馈系统规范

本规范描述 Worker 架构、v0.9.2 比值反馈及 v0.9.3 的 DAC 读取行为。核对依据是 [FeedbackManager](../../scope/io/feedback_manager.py)、[FeedbackWorker](../../scope/io/feedback_worker.py)、[PidController](../../scope/runtime/pid_controller.py) 与 sender 实现；代码/测试状态见 [NOW](../current/NOW.md)。

本规范继续描述保留的反馈核心契约；`codex/vue` 第二阶段通过具体 Web 路由重新提供反馈编辑、暂停/恢复、目标变更与整批恢复，并在 `ScopeApplication` 重建启动/显式配置恢复编排（见下文“配置恢复与拒绝”）。证据范围与结果见 [NOW](../current/NOW.md)，限于离线/回环/TestClient 与浏览器 mock，不包含实机输出验收。

## 输入校验归属

Worker 的公开 offer 和 process 各自拒绝非有限测量值。offer 的单槽邮箱只保存已验证数值，消费时通过私有 _process_value 处理，不重复验证未变化的数值。取得设备锁后的会话、测量版本、时效及执行前许可仍须复查，以覆盖等待期间的撤销。全部校验职责见[架构校验表](../project/ARCHITECTURE.md#校验职责与合并原则)。

## 平台平均值诊断（首版仅告警）

Mean 可配置 `plateau_check`、`plateau_abs_v`（V）、`plateau_rel`（比例）。未配置时检查关闭，容差编辑初值为 0.01 V 和 5%，仅为起始值，不代表硬件噪声标定。用户须主动启用并按实测调整。

MeasurementProcessor 对同一窗口计算 Mean 与原始 Vpp，`Vpp > plateau_abs_v + plateau_rel * abs(Mean)` 为超限；等于阈值通过。超限信息进入 `frame.fitted.plateau_quality`，平均值仍进入有效测量集合，比值源继续有效。**首版超限不产生 invalid_reasons、不跳过 PID、不暂停或重置反馈**。现有设备健康、时效、误差、趋势保护保持适用，可能因各自条件暂停。超限会在后台日志和 WS `measurement` 载荷中体现；Vue 对当前设备代次与测量 revision 匹配的快照显示非模态平台告警，提示“反馈继续运行，请核对窗口位置”，不改变反馈状态。

启用检查的窗口必须完整覆盖指定范围，至少两个采样点且所有样本有限；窗口不完整、样本不足、非有限值或计算非有限仍为无效测量，走既有无效暂停路径。`end_ms=0` 保持到帧末尾的语义。窗口采用起点包含、终点不包含的采样切片，诊断包含实际采样范围和点数。

后台测量线程写入 `logs/plateau.log`（UTF-8，每份约 2 MB，保留 3 份轮转备份），同时输出应用 warning；记录时间、tag、通道、帧号、设备代次、测量版本、实际窗口、Mean、Vpp、阈值、来源和采集时间。持续超限同 tag 每 5 秒最多记录一次，正常后再次超限立即记录；不是逐帧完整采集档案。日志创建失败会报告应用错误，采集继续。

Vue 平台提醒同 tag 最短间隔 30 秒、只对当前设备代次与测量 revision 匹配的快照提醒，关闭提示不更改反馈状态；不暂停 worker、不清除有效测量值，旧快照不提醒。后台日志与 `plateau_quality` 载荷独立保留；超出有界队列留存范围的瞬时异常仍可能只留后台日志。

平台平稳性通过不证明窗口位于正确平台。自动定位、统一平移和超限自动暂停均不属于首版。现场判断及待办见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。

## 数据与命令

Manager 共享一个 `frame.fitted` 订阅，按 `measurement_key == MeasurementSpec.tag` 分发。每个 worker 只有一个待处理普通值和一个按需运行的消费协程。新值覆盖未处理值时增加 `frames_coalesced`，有效读数和最近误差持续更新。相对误差超限另计入 `frames_skipped`。没有测量值也没有无效原因的 tag 本帧跳过。

无效测量在入队前按已订阅 tag 锁存最新原因，普通帧淘汰不会清除保护。在 asyncio 线程中，Manager 让匹配的全部 worker 自动暂停并清空待处理值，其他通道独立运行。多个任务共享同一设备时按目标类型、IP、端口及 AD9910 device_id 或 RTMQ card_index 串行，DAC 按 IP 和端口串行。获得锁后才提取最新值和执行 PID，DAC 的读改写在同一锁内完成。锁只协调本进程的任务。

控制面调用方通过共享 FeedbackControl 发布 `feedback.worker.command`，FeedbackCommandWorker 消费后调用 Manager；当前实际外部入口为 RPyC 设定值服务、Web 反馈路由与配置恢复编排，网络线程和其他调用方不直接修改 worker。编号分配与发布有序，命令以 change_id 去重：

| action | 所需额外字段 | 行为 |
| --- | --- | --- |
| add | config: FeedbackConfig；Web 以 raw_config 由 Manager 校验 | 创建并启动 worker |
| pause / resume / remove | worker_id | 暂停、请求人工恢复或停止并移除 |
| update_pid | pid_config；编辑方携带 expected_pid_revision | 替换 PID 配置/控制器；旧版本或非法值拒绝且不修改 worker、不递增版本 |
| set_setpoint | setpoint | 只修改测量设定值，保留误差保护和运行状态 |
| update_target | target（可为 null 显式移除目标；兼容旧调用从 config.target 读取）及 expected_pid_revision | 旧版本或非法目标拒绝且不改原 worker；撤销旧任务，使用新目标建立待确认任务，更新后暂停等待人工恢复 |
| load_batch | config_list，恢复调用方携带 expected_measurement_revision | 校验规格版本和完整列表，整批替换，真实目标先暂停 |

### 配置恢复与拒绝

- **启动恢复**：`scope.main` 默认以 `restore_config_on_start=True` 构造 `ScopeApplication` 并让 Web 共用同一 `SettingsStore`；`ScopeApplication(..., settings=None, restore_config_on_start=False, restore_timeout_s=10.0)` 构造默认 `False`（不读取真实用户配置，默认 `config/config.json`，由单测/嵌入调用方显式开启）。启动后读取配置，只把 `measurements` 与 `feedback_workers` 提交给核心：不应用 `device`、不打开设备、不等待新帧、不写配置文件。真实目标 worker 保持暂停且不创建 sender，直到本地操作员手动放行。
- **显式恢复**：`POST /api/config/restore`（body 精确 `{config, restore_feedback}`）只恢复测量与（请求时）反馈；不保存文件、不应用 `device`。`restore_feedback=false` 时只提交测量。恢复由 `ScopeApplication` 拥有，不依赖浏览器连接或新帧。
- **顺序与失败**：恢复先提交完整测量快照，只有 completion `applied` 且取得实际 `status.revision` 后，才以该 revision 提交 `load_batch(expected_measurement_revision=实际 revision)`；测量失败、超时或取消不投递反馈并保留原任务；反馈批次失败整批保留原任务；`feedback_workers` 缺失时不提交批次、显式 `[]` 提交空批次；配置文件损坏使恢复进入失败终态但服务继续运行。恢复不依赖首帧或固定延时。
- **取消与并发**：新的恢复或任一 Web 手动反馈写操作（add/update_pid/update_target/pause/resume/remove/batch）会取消尚未投递反馈的旧恢复；“是否已取消”的检查与提交 `load_batch` 之间原子串行化。已投递的批次不撤回，按 EventBus 顺序与执行时 `expected_measurement_revision` 生效；旧恢复的取消或完成不得覆盖新恢复状态与 worker。服务退出取消未完成恢复。每阶段恢复等待上限为 `restore_timeout_s`（默认 10 s），与 Web `action_timeout_s` 为两层；HTTP 等待超时若反馈尚未投递则取消本次恢复并返回 `outcome=unknown`/`error_code=wait_timeout`，已投递则只结束等待、不撤回核心命令；超时/expired 不补投反馈。
- **回执与状态**：`POST /api/config/restore` 返回 `{ok, restore_id, outcome, message, measurement_revision, measurement, feedback}`；`outcome` 可为 `applied`、`measurement_invalid`、`measurement_<outcome>`、`feedback_failed`、`cancelled`、`unknown`（启动加载失败另有 `config_invalid`/`config_load_failed`）；`measurement` 为 `PUT /api/measurements` 结果体，`feedback` 为反馈命令响应。`applied` 为 HTTP 200 `ok:true`；`cancelled`/`measurement_*`/`feedback_failed` 等失败终态为 HTTP 200 `ok:false`；只有 `unknown`（含等待超时）为 HTTP 504 并附 `error_code:"wait_timeout"`。`GET /api/state` 与 WS `state` 的 `restore` 为 `{known:true, restore_id, source:"startup|web|none", phase:"idle|applying_measurements|applying_feedback|applied|failed|cancelled", outcome, message, measurement_revision}`；WS 不单独推送恢复阶段变化（不新增 topic，仅初始 state 与既有状态事件时携带最新值），前端在 `applying_*` 期间轮询 `GET /api/state` 至终态。
- **配置数据层语义**：`feedback_workers: []` 显式空列表保留为空，缺失该键时才回退项目默认段（`SettingsStore`）；保存为草稿不应用。恢复调用方显式使用读取结果，不把草稿默认值偷偷投递给真实目标。显式恢复处理传入文档时：缺少 `feedback_workers` 键不提交批次、保持现有任务；显式 `[]` 提交空批次清空任务。
- **批次校验**：命令运行时若有 `expected_measurement_revision`，必须与当前 `measurement.status.revision` 相同。批次须为列表，任务 ID 非空且不重复，测量 key 非空，PID 参数为有限数且窗口合法，目标类型与连接参数可解析。拒绝整批时保留原任务并返回失败原因；之前已生效的测量改动仍有效，旧任务也可能因测量变化被暂停。
- **成功替换**：成功时一次替换任务表，立即撤销旧任务许可并异步释放连接。同 ID 替换沿用旧任务 `pid_revision` 精确 +1，防止旧编辑提交覆盖新配置。同一 Manager 生命周期内仅对已移除任务保留其最后 `pid_revision`：直接移除或批次排除后同名重建从该版本 +1 继续，不复用旧版本；首次创建仍为 0；失败批次不消耗保留版本；该记录仅为 Manager 内存态，不跨重启。真实目标和缺少有效输入的任务保持暂停。恢复批次不会自动创建发送器或探测目标。

### 反馈配置与标识

`FeedbackConfig` 包含 worker_id、measurement_key、pid_config 和可选 target。状态通过 `feedback.status` 快照发布；`ScopeApplication` 锁存最新快照，Web state/RPyC 查询读取该只读投影。完整编辑数据（`worker_id`、`measurement_key`、`status`、`pid_revision`、`pid_config`、`target`）经 `GET /api/feedback` 从 Manager 当前 worker 对象读取；写操作全部经 `FeedbackControl`。

Vue 反馈编辑器生成未占用的 `wN`（跳过已有编号），并禁止多个 worker 订阅同一测量项；业务合法性仍由 Manager 权威裁决。核心 Manager 的 worker 数量没有固定的 12 个上限。

## 生命周期与保护

- 无目标的任务可以在模拟模式运行和计算 PID。真实目标要求健康 ART、用户启用、匹配的帧来源与代次、有效的输入定义和采集时间。显式模拟不会创建新的反馈发送器或启动目标探测；启动/显式恢复也不会探测配置中的真实目标，带真实目标的恢复任务保持暂停。硬件失败后保持 ART 故障状态，自动重连一次，失败后等待人工处理，不生成模拟帧。
- 健康 ART 上经控制面直接新增的任务可运行。由启动配置或显式恢复得到的真实目标、换目标后的任务保持暂停，需本地操作员核对后通过 resume 人工放行；resume 只是请求，核心仍按健康、时效、版本与输出许可决定能否运行。设备重建、故障、重新触发失败或退出即撤销许可。自动重连后只有当前新会话有效帧才能恢复采集健康，恢复健康后仍由本地操作员核对并手动恢复真实输出。
- `DeviceManager` 在停旧设备前发布 `reconfiguring`。成功应用和恢复原配置都会产生新代次，均需手动恢复真实输出。应用回执不授予输出许可。读取失败后，仅重建 Task 无法恢复设备健康状态，还须成功读到数据。队列拒绝、预检不通过和独立通讯测试本身不会改变设备代次。测试帧不会送入反馈。
- ART 采集超时进入 `stalled`，无新帧时也暂停真实任务。设备换代清掉旧读数与待处理值，纯显示任务只接受当前代次的数据。普通健康通知不能解锁。静默断流进入统一的一次重连；旧会话的迟到帧不能清除故障。新恢复会话的有效帧只恢复采集显示。若状态队列跳过了中间的断流通知，代次变化仍会撤销输出许可。正常触发等待的判定见 [静默断流保护](../project/ARCHITECTURE.md#采集静默断流保护)。
- `FittedSnapshot.acquired_at` 随最新测量值一起传递。分发、取得发送锁后计算 PID 前，以及 AD9910、RTMQ、DAC 写入前都检查时效。有效窗口为 `acquired_at <= now < acquired_at + silence_timeout_s`。过期数据不因后续心跳或等待触发而续期。
- `measurement.status` 与 `frame.fitted.measurement_revision` 共同约束输入。移除 tag 会暂停相关任务，缺失期间拒绝恢复。修改定义或改变比值源时清除受影响任务的缓存、趋势与 PID 历史，真实输出需手动恢复。删除后重新添加同一 tag 也要重新确认。写入前核对本次计算使用的 tag 版本，其他测量项的编辑不撤销无关任务的许可。
- 暂停清除待处理值，继续刷新有效读数。恢复清空原因和趋势窗口，设备代次与测量定义均未变化时保留 PID 历史，跨代次重置 PID。只接受恢复后到达的新帧，边界时间相同也拒绝。
- 移除、重载或换目标先使旧任务 idle，命令回执确认状态切换。后台等待已有调用收尾后释放 sender 和池引用。Manager 停止时移除订阅并等待回收。禁止用逐帧取消中断运行中的同步 RPC。
- 写操作开始前再次核对许可，覆盖连接池等待、DAC 读取和 executor 排队期间的状态变化。已经发出的调用可能完成。暂停、改值或更换目标前的在途结果不能改变新趋势窗口。成功发送按产生该调整量时的误差计入趋势。

- `_processing` 防止重入发送；发送失败或异常后冷却 5 秒，再有数据才会继续尝试。
- 当存在发送目标（`target` 非空）、max_error_ratio>0 且目标绝对值>1e-9，单帧相对误差超限则跳过并增加 frames_skipped；目标接近零时不执行此相对保护。无目标（仅测试，不产生任何真实输出）worker 不执行该保护：跳帧没有保护对象，照常计算 PID、刷新读数且不累计 frames_skipped。保护告警首次立即打印 WARNING，持续超限时按 5 秒间隔汇总并附期间被限流的次数，恢复正常计算时补一条 INFO 汇总；日志抑制不改变跳帧计数与输出许可判断。
- 每 trend_window 次成功反馈比较窗口首末误差绝对值，末误差增大则自动暂停。trend_window=0 禁用；等待人工恢复，不自动恢复。

## RPyC 测量设定值控制

[FeedbackRpycServer](../../scope/io/feedback_rpyc_server.py) 默认监听 `127.0.0.1:18864`；2026-12-25 起已移除双向 TLS、写令牌与 worker 范围限制，仓库根 `start.bat` 默认以 `--rpyc-host 0.0.0.0 --rpyc-port 18864` 开放为可信局域网内的明文服务（手工 `python -m scope.main` 需自行加 `--rpyc-host`；不要暴露到互联网）。查询提供 `list_feedback_workers()`、`get_feedback_worker(worker_id)`，在 asyncio 线程生成独立快照。写操作 `set_feedback_setpoint(worker_id, value)` 校验参数后经 EventBus 提交，仍受核心输出许可、误差保护与限幅约束。无远程恢复、创建、删除、修改保护或文件保存接口。启动示例与失败原因见 [RPyC 指南](../guides/FEEDBACK_RPYC.md)。

- worker_id 必须为非空字符串，value 必须为有限实数，拒绝布尔值。写入审计包含来源、worker、请求编号、原值、请求值和结果，时间由日志格式提供。
- 设定值变化时重建 PID 控制器并清空待处理值和趋势窗口。其他 PID 参数包含 max_error_ratio 全部保留。同值请求返回 changed=false，保留 PID 历史和版本。误差阈值只由本地 PID 配置修改。
- 保持 RUNNING / PAUSED / IDLE、暂停原因、sender、设备定位、计数和发送失败冷却；last_error 用最新目标与最近测量值重新计算，没有测量时为 None。
- 保留输出/积分限幅、无效测量暂停及趋势保护。目标变化不会自动恢复已暂停 worker，也不保证大范围切换一定收敛。
- pid_revision 在 PID 配置实际更新时递增。正在等待的旧设备发送允许完成；其完成结果不能加入新版本的趋势窗口。成功回执不是旧指令撤回或物理稳定确认。
- RPyC 成功结果含 ok、request_id、worker_id、previous_value、preset_value、max_error_ratio、status、changed；请求按实际执行顺序生效，后执行者覆盖先执行者。
- 非法值、worker 不存在、队列满、执行异常和退出有失败回执。默认等待 3 秒；超时返回 error=timeout、outcome=unknown，不取消、不自动重试。退出先关闭入口和待处理回执，再停止命令消费者和运行线程；断开中的客户端也可能收到连接关闭异常。
- 后台状态经 `feedback.status` 由 `ScopeApplication` 锁存，并可经 Web state、`GET /api/feedback` 与 RPyC 只读查询；Web 反馈编辑使用同一共享 `FeedbackControl`。编辑提交必须携带 `expected_pid_revision`，旧版本或冲突被拒绝且不修改 worker；移除或批次排除后同名重建仍是新任务，旧任务遗留的 `expected_pid_revision` 不能修改它。Web 同时修改 PID 与目标时，PID 成功后仅以本次更新精确 +1 的版本提交 target；若刷新版本包含其他修改或同名重建则不自动重试目标并提示重开编辑表单。
- PID 与目标分两条命令提交。PID 已确认后，目标可能未发送、被拒绝或结果未知。页面保留已确认的 PID 回执，同时分别说明目标结果，不推断回滚或重试。原表单保留输入并禁止继续提交，显式重读最新编辑数据或重新打开任务后再核对。状态与编辑数据均只读刷新，目标是否获准输出仍由核心裁决。
- RPyC 设定值修改不自动写配置文件；保存用户配置草稿是独立的显式操作（`SettingsStore`），不会应用或重建反馈任务。草稿中的 `feedback_workers` 只在显式 `POST /api/config/restore` 或产品入口的启动恢复时经测量回执后投递。

服务关闭用 `--no-rpyc`，地址和端口用 `--rpyc-host` / `--rpyc-port`；`--no-rpyc` 只关闭监听，RPyC 仍是核心依赖（服务装配导入反馈模块），不能以 `--no-rpyc` 推断无需安装 rpyc。`ScopeApplication(restore_config_on_start=False)` 默认不自动投递反馈恢复批次；`scope.main` 默认启动恢复（仅测量+反馈，不应用设备、不放行输出），并在完成前通过 `state.restore` 暴露阶段；启动恢复进行中客户端可能读到空列表或旧结果，以实际查询与终态为准。端口绑定失败会明确记错误，Python 服务继续运行。只开放上述 exposed 方法，禁止公开/任意属性访问、远程 setattr/delattr 和 pickle，不启用网络自动发现。

## PID 数学

误差为 `preset_value - measured_value`。`step(value)` 在 `abs(error)<deadband` 时返回 None；否则计算 `kp*error + ki*sum(有限误差窗口) + kd*(error-last_error)`。I 项限制到 ±i_limit，最终输出限制到 ±output_limit。

这里是逐测量步计算，没有乘/除采样时间 dt，也不需要等窗口填满。PidConfig 默认 kp=0.03、ki=kd=0、i_limit=output_limit=0.1、window_size=10、deadband=0、max_error_ratio=0.30、trend_window=5；preset_value 必填。数学必须留在 PidController，保护与运行状态留在 Worker。

## 目标设备与发送行为

| target | 默认端口 | sender 与远端行为 |
| --- | --- | --- |
| None | — | 计算并记录 delta，不发送 |
| Ad9910Target | 3251 | [Ad9910Sender](../../scope/io/ad9910_sender.py)：频率路径计算绝对频率；幅度路径调用服务端 adjust_amplitude(device_id, profile, delta)，由服务端做增量和限幅 |
| RtmqTarget | 18861 | [RtmqSender](../../scope/io/rtmq_sender.py)：set_sideband(card_index, sbg_channel, delta)，delta 直接作为目标值；真实服务契约仍需验证 |
| DACTarget | 18863 | [DACSender](../../scope/io/dac_sender.py)：read() 获取 b_voltage，叠加 delta*scale 并限至 0–5 V，默认 set_ab(0, new_voltage) |

2026-12-03 修正 AD9910 返回值处理：set_frequency、set_amplitude 和 adjust_amplitude 的远端布尔结果均传回 sender 调用方；返回 False 或 RPC 异常视为发送失败，不能仅按调用无异常记录成功。被拒绝的设置不更新本地最后成功频率/幅度。Worker 沿用 5 秒失败冷却，不计入成功反馈趋势；冷却结束后由后续测量帧触发新的反馈计算与发送，不重放旧增量。

DAC 默认调用会同时将 A 通道设为 0 V。sender 的 `use_set_ab=False` 改用 set_b；这是构造参数，不是当前 DACTarget/配置字段，不能理解为远端失败后自动回退。每次调整重新读取设备电压；读与写不是远端原子事务，并发外部写入仍可能竞争。

第二阶段 Vue 编辑器保留旧 Qt 面板的前端输入范围约束：preset_value ±1000、Kp/Ki/Kd ±10000、i_limit/output_limit/deadband 0–1000、DAC scale ±1000、`window_size` 1–10000、`trend_window` 0–1000、`max_error_ratio` 0–1，以及端口 1–65535、AD9910 profile 0–7 与 device_id 十六进制、RTMQ card_index/sbg_channel 0–255。违反时在 `feedback-add-validation` / `feedback-edit-validation` 提示且不发送请求；这些只是表单提示/校验，业务合法性仍由 Manager 的有限数/窗口/目标校验裁决。负增益或负 scale 可反转反馈方向，二者同时翻转则相互抵消；方向应按实际被控系统确认。

v0.9.3 的 DAC 读取优先使用 `b_voltage`；该字段为 None 时回退解析 `device_response` 中的 `B=540mV` 等串口回显，支持 mV/V，避免误匹配 `ZEROB`。非 success 响应、非法电压或无法解析时不发送，由 worker 执行失败冷却；这与 `use_set_ab` 的发送方式选择相互独立。

## 比值反馈（v0.9.2）

`MeasurementSpec(tag="ratio", feature="Ratio", numerator_tag="m1", denominator_tag="m2")` 将两个不同标量测量项的同帧比值作为被控量；不能自引用或引用另一个比值。处理器先算标量，再算比值，源缺失、NaN 或分母绝对值小于 `1e-9` 时，将原因写入 `FittedSnapshot.invalid_reasons[tag]`，不产出该比值。

Manager 将无效原因交给 `FeedbackWorker.report_invalid()`：RUNNING 转为 PAUSED，`stop_reason` 为“输入无效: <原因>”；PAUSED 只刷新原因，IDLE 忽略。该帧不执行 PID 或发送。用户 resume 后清空原因与趋势窗口；若下一帧仍无效会再次暂停。有效帧仍按原有死区、误差保护、趋势检测和冷却规则处理。

Vue 测量编辑器提供 Ratio 草稿行：分子/分母从本快照内可用的标量测量 tag 选择，不能自引用或相同；Ratio 不使用通道与时间窗编辑，提交完整 11 字段快照。核心 Ratio 定义、`numerator_tag`/`denominator_tag` 配置读写与旧标量配置兼容仍保留。

目标值表示期望比值（无量纲）；反馈极性可翻转增益或 DAC scale 其中之一。比值离目标较远时可能触发默认 `max_error_ratio=0.30` 的单帧保护。Vue 反馈新增/编辑表单在测量项为 Ratio 且链路为 AD9910 或 RTMQ 时显示非阻断链路提示（`feedback-ratio-chain-warning` / `feedback-edit-ratio-chain-warning`：“比值反馈目前只在 DAC 链路（B 通道电压）上使用，当前链路可能无法收敛”），不阻止保存、不写入校验错误；无目标、DAC 与标量测量不显示。本次离线/浏览器 mock 测试不构成任何链路的物理闭环验收。

## 连接池与持久化

[RpycConnectionPool / ConnectionPoolManager](../../scope/io/rpyc_pool.py) 按 ip/port 共享池、引用计数，最后引用释放时关闭；max_size 限制连接数，min_size 与 idle_timeout 尚未实现保底和回收。同步建连、探活、响应解析及关闭在 executor 内完成，池锁内只操作借还状态，连接级超时不修改全局 socket 默认值。发送返回成功表示调用路径成功，不等于物理闭环验收。

目标显式用 target_to_dict / target_from_dict 转换，JSON 中包含类型标记 Ad9910Target / RtmqTarget / DACTarget。Manager 的 get_config/load_config 显式处理 PidConfig、target 和 worker 配置；`SettingsStore` 用 `feedback_workers` 字段保存草稿，保存不应用；启动/显式恢复通过 load_batch 命令路径并在测量回执后校验实际版本。

## 验证入口

[输出隔离](../../tests/test_feedback_safety.py)、[独立调度](../../tests/test_feedback_isolation.py)、[远程协议与生命周期](../../tests/test_feedback_rpyc_server.py)、[PID](../../tests/test_pid_controller.py)、[Worker](../../tests/test_feedback_worker.py)、[Manager](../../tests/test_feedback_manager.py)、[命令](../../tests/test_feedback_command_worker.py)、[AD9910](../../tests/test_ad9910_sender.py)、[RTMQ](../../tests/test_rtmq_sender.py)、[DAC](../../tests/test_dac_sender.py)、[连接池](../../tests/test_rpyc_pool.py)。[比值测量回归](../../tests/test_ratio_measurement.py) 保留同帧计算、分母保护与无效暂停；[平台诊断](../../tests/test_plateau_measurement.py) 保留同窗/日志行为。第二阶段 Web 反馈编辑/回执/版本/超时与恢复安全见 [test_phase2_web.py](../../tests/test_phase2_web.py)、[test_phase2_restore.py](../../tests/test_phase2_restore.py)；Vue 反馈编辑/范围校验/Ratio 链路提示/趋势/平台告警/恢复交互由真实 Edge 隔离 mock 的 `frontend/scripts/smoke.mjs` 与 frontend-p2 的最终构建浏览器验证覆盖（见 [前端说明](../../frontend/README.md)），不等于 Python 测试或实机验收。DAC 回归包含读取回退解析。离线回归与实机证据分开见 [NOW](../current/NOW.md)；未完成事项只在 [待办](../status/ACTIVE_TODO.md) 维护。旧 Slot 方案见 [归档索引](../archive/INDEX.md)。
