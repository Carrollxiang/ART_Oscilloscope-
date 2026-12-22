---
kind: reference
status: active
scope: feedback.contract
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-22"
applies_to: codex/vue first-stage working tree; feedback core unchanged, Qt editing UI removed
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 反馈系统规范

本规范描述 Worker 架构、v0.9.2 比值反馈及 v0.9.3 的 DAC 读取行为。核对依据是 [FeedbackManager](../../scope/io/feedback_manager.py)、[FeedbackWorker](../../scope/io/feedback_worker.py)、[PidController](../../scope/runtime/pid_controller.py) 与 sender 实现；代码/测试状态见 [NOW](../current/NOW.md)。

本规范继续描述保留的反馈核心契约；`codex/vue` 第一阶段删除了 Qt 反馈卡片/面板与自动恢复编排，尚未提供新的反馈编辑 Web 路由（属第二阶段）。本轮核对证据限于离线核心/回执/RPyC 与 Web 非反馈接口测试，不包含实机输出验收。

## 输入校验归属

Worker 的公开 offer 和 process 各自拒绝非有限测量值。offer 的单槽邮箱只保存已验证数值，消费时通过私有 _process_value 处理，不重复验证未变化的数值。取得设备锁后的会话、测量版本、时效及执行前许可仍须复查，以覆盖等待期间的撤销。全部校验职责见[架构校验表](../project/ARCHITECTURE.md#校验职责与合并原则)。

## 平台平均值诊断（首版仅告警）

Mean 可配置 `plateau_check`、`plateau_abs_v`（V）、`plateau_rel`（比例）。未配置时检查关闭，容差编辑初值为 0.01 V 和 5%，仅为起始值，不代表硬件噪声标定。用户须主动启用并按实测调整。

MeasurementProcessor 对同一窗口计算 Mean 与原始 Vpp，`Vpp > plateau_abs_v + plateau_rel * abs(Mean)` 为超限；等于阈值通过。超限信息进入 `frame.fitted.plateau_quality`，平均值仍进入有效测量集合，比值源继续有效。**首版超限不产生 invalid_reasons、不跳过 PID、不暂停或重置反馈**。现有设备健康、时效、误差、趋势保护保持适用，可能因各自条件暂停。超限会在后台日志和 WS `measurement` 载荷中体现；迁移前 Qt 的“反馈继续运行”非模态弹窗与限制提醒随 UI 删除，第一阶段无 Web 提醒界面，提醒交互属第二阶段待办。

启用检查的窗口必须完整覆盖指定范围，至少两个采样点且所有样本有限；窗口不完整、样本不足、非有限值或计算非有限仍为无效测量，走既有无效暂停路径。`end_ms=0` 保持到帧末尾的语义。窗口采用起点包含、终点不包含的采样切片，诊断包含实际采样范围和点数。

后台测量线程写入 `logs/plateau.log`（UTF-8，每份约 2 MB，保留 3 份轮转备份），同时输出应用 warning；记录时间、tag、通道、帧号、设备代次、测量版本、实际窗口、Mean、Vpp、阈值、来源和采集时间。持续超限同 tag 每 5 秒最多记录一次，正常后再次超限立即记录；不是逐帧完整采集档案。日志创建失败会报告应用错误，采集继续。

迁移前 Qt 提醒同 tag 最短间隔 30 秒、多个项目合并窗口且关闭弹窗不更改反馈状态；该 30 秒限流与弹窗语义需在第二阶段 Vue 中承接（不得影响反馈状态）。当前后台日志与 `plateau_quality` 载荷独立保留；超出有界队列留存范围的瞬时异常仍可能只留后台日志。第一阶段不展示此类弹窗。

平台平稳性通过不证明窗口位于正确平台。自动定位、统一平移和超限自动暂停均不属于首版。现场判断及待办见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。

## 数据与命令

Manager 共享一个 `frame.fitted` 订阅，按 `measurement_key == MeasurementSpec.tag` 分发。每个 worker 只有一个待处理普通值和一个按需运行的消费协程。新值覆盖未处理值时增加 `frames_coalesced`，有效读数和最近误差持续更新。相对误差超限另计入 `frames_skipped`。没有测量值也没有无效原因的 tag 本帧跳过。

无效测量在入队前按已订阅 tag 锁存最新原因，普通帧淘汰不会清除保护。在 asyncio 线程中，Manager 让匹配的全部 worker 自动暂停并清空待处理值，其他通道独立运行。多个任务共享同一设备时按目标类型、IP、端口及 AD9910 device_id 或 RTMQ card_index 串行，DAC 按 IP 和端口串行。获得锁后才提取最新值和执行 PID，DAC 的读改写在同一锁内完成。锁只协调本进程的任务。

控制面调用方通过共享 FeedbackControl 发布 `feedback.worker.command`，FeedbackCommandWorker 消费后调用 Manager；当前实际外部入口为 RPyC 设定值服务与本机受控调用（第一阶段无 Web 反馈编辑路由），网络线程和其他调用方不直接修改 worker。编号分配与发布有序，命令以 change_id 去重：

| action | 所需额外字段 | 行为 |
| --- | --- | --- |
| add | config: FeedbackConfig | 创建并启动 worker |
| pause / resume / remove | worker_id | 暂停、恢复或停止并移除 |
| update_pid | pid_config | 替换 PID 配置/控制器 |
| set_setpoint | setpoint | 只修改测量设定值，保留误差保护和运行状态 |
| update_target | config 且 target 非空 | 撤销旧任务，使用新目标建立待确认任务 |
| load_batch | config_list，恢复调用方携带 expected_measurement_revision | 校验规格版本和完整列表，整批替换，真实目标先暂停 |

### 配置恢复与拒绝

- **第一阶段不自动恢复反馈任务**：启动/读取配置只回读草稿，不向 FeedbackControl 投递 `load_batch` 或创建 sender。旧 `MainWindow` 的“等待测量回执、延迟恢复、取消旧恢复”编排随 Qt 删除，第二阶段需在 application/Web 层重建并验证；当前没有反馈编辑/恢复界面。
- 配置数据层仍保留旧语义：`feedback_workers: []` 显式空列表保留为空，缺失该键时才回退项目默认段（`SettingsStore`）；保存为草稿不应用。恢复调用方（第二阶段）必须显式使用这些结果，不能把草稿默认值偷偷投递给真实目标。
- 供第二阶段与核心测试使用的恢复批次契约保留：等待本次测量请求成功/匹配终态，不依赖首帧或固定延时；投递前若出现另一份文件、更新测量请求或手动反馈操作，应取消未投递的旧恢复；若生产者未连接、测量失败或请求被替代，批次不进入队列。命令运行时若有 `expected_measurement_revision`，必须与当前 `measurement.status.revision` 相同。批次须为列表，任务 ID 非空且不重复，测量 key 非空，PID 参数为有限数，窗口合法，目标类型与连接参数可解析。拒绝整批时保留原任务并返回失败原因；之前已生效的测量改动仍有效，旧任务也可能因测量变化被暂停。
- 成功时一次替换任务表，立即撤销旧任务许可并异步释放连接。同 ID 替换推进 `pid_revision`，防止旧编辑提交覆盖新配置。真实目标和缺少有效输入的任务保持暂停。恢复批次不会自动创建发送器。

### 反馈配置与标识

`FeedbackConfig` 包含 worker_id、measurement_key、pid_config 和可选 target。状态通过 `feedback.status` 快照发布；`ScopeApplication` 锁存最新快照，Web state/RPyC 查询读取该只读投影。第一阶段无反馈卡片。

迁移前 Qt 面板用本地递增计数器生成 `wN` 并跳过已有编号，且禁止多个 worker 订阅同一测量项；这些交互随 UI 删除，第二阶段的 Vue 反馈编辑界面应保留等效约束。核心 Manager 的 worker 数量没有固定的 12 个上限。

## 生命周期与保护

- 无目标的任务可以在模拟模式运行和计算 PID。真实目标要求健康 ART、用户启用、匹配的帧来源与代次、有效的输入定义和采集时间。显式模拟不会创建新的反馈发送器或启动目标探测（第一阶段也不会自动恢复/探测配置中的真实目标）。硬件失败后保持 ART 故障状态，自动重连一次，失败后等待人工处理，不生成模拟帧。模拟期间提交恢复会被核心拒绝（第一阶段无 Web 恢复操作）。
- 健康 ART 上经控制面直接新增的任务可运行。从文件或启动配置恢复的真实目标、换目标后的任务默认暂停（该恢复编排属第二阶段）。设备重建、故障、重新触发失败或退出即撤销许可。自动重连后只有当前新会话有效帧才能恢复采集健康，恢复健康后仍由本地操作员核对并手动恢复真实输出。
- `DeviceManager` 在停旧设备前发布 `reconfiguring`。成功应用和恢复原配置都会产生新代次，均需手动恢复真实输出。应用回执不授予输出许可。读取失败后，仅重建 Task 无法恢复设备健康状态，还须成功读到数据。队列拒绝、预检不通过和独立通讯测试本身不会改变设备代次。测试帧不会送入反馈。
- ART 采集超时进入 `stalled`，无新帧时也暂停真实任务。设备换代清掉旧读数与待处理值，纯显示任务只接受当前代次的数据。普通健康通知不能解锁。静默断流进入统一的一次重连；旧会话的迟到帧不能清除故障。新恢复会话的有效帧只恢复采集显示。若状态队列跳过了中间的断流通知，代次变化仍会撤销输出许可。正常触发等待的判定见 [静默断流保护](../project/ARCHITECTURE.md#采集静默断流保护)。
- `FittedSnapshot.acquired_at` 随最新测量值一起传递。分发、取得发送锁后计算 PID 前，以及 AD9910、RTMQ、DAC 写入前都检查时效。有效窗口为 `acquired_at <= now < acquired_at + silence_timeout_s`。过期数据不因后续心跳或等待触发而续期。
- `measurement.status` 与 `frame.fitted.measurement_revision` 共同约束输入。移除 tag 会暂停相关任务，缺失期间拒绝恢复。修改定义或改变比值源时清除受影响任务的缓存、趋势与 PID 历史，真实输出需手动恢复。删除后重新添加同一 tag 也要重新确认。写入前核对本次计算使用的 tag 版本，其他测量项的编辑不撤销无关任务的许可。
- 暂停清除待处理值，继续刷新有效读数。恢复清空原因和趋势窗口，设备代次与测量定义均未变化时保留 PID 历史，跨代次重置 PID。只接受恢复后到达的新帧，边界时间相同也拒绝。
- 移除、重载或换目标先使旧任务 idle，命令回执确认状态切换。后台等待已有调用收尾后释放 sender 和池引用。Manager 停止时移除订阅并等待回收。禁止用逐帧取消中断运行中的同步 RPC。
- 写操作开始前再次核对许可，覆盖连接池等待、DAC 读取和 executor 排队期间的状态变化。已经发出的调用可能完成。暂停、改值或更换目标前的在途结果不能改变新趋势窗口。成功发送按产生该调整量时的误差计入趋势。

- `_processing` 防止重入发送；发送失败或异常后冷却 5 秒，再有数据才会继续尝试。
- 当 max_error_ratio>0 且目标绝对值>1e-9，单帧相对误差超限则跳过并增加 frames_skipped；目标接近零时不执行此相对保护。
- 每 trend_window 次成功反馈比较窗口首末误差绝对值，末误差增大则自动暂停。trend_window=0 禁用；等待人工恢复，不自动恢复。

## RPyC 测量设定值控制

[FeedbackRpycServer](../../scope/io/feedback_rpyc_server.py) 默认监听 `127.0.0.1:18864`，本机默认只读。非回环监听需双向 TLS。查询提供 `list_feedback_workers()`、`get_feedback_worker(worker_id)`，在 asyncio 线程生成独立快照。写操作 `set_feedback_setpoint(worker_id, value, token)` 需要通过令牌校验和 worker 范围检查，再经 EventBus 提交。无远程恢复、创建、删除、修改保护或文件保存接口。具体环境变量、迁移示例及拒绝原因见 [RPyC 指南](../guides/FEEDBACK_RPYC.md)。

- worker_id 必须为非空字符串，value 必须为有限实数，拒绝布尔值。写令牌不进入命令、回执或日志。写入审计包含来源、worker、请求编号、原值、请求值和结果，时间由日志格式提供。
- 设定值变化时重建 PID 控制器并清空待处理值和趋势窗口。其他 PID 参数包含 max_error_ratio 全部保留。同值请求返回 changed=false，保留 PID 历史和版本。误差阈值只由本地 PID 配置修改。
- 保持 RUNNING / PAUSED / IDLE、暂停原因、sender、设备定位、计数和发送失败冷却；last_error 用最新目标与最近测量值重新计算，没有测量时为 None。
- 保留输出/积分限幅、无效测量暂停及趋势保护。目标变化不会自动恢复已暂停 worker，也不保证大范围切换一定收敛。
- pid_revision 在 PID 配置实际更新时递增。正在等待的旧设备发送允许完成；其完成结果不能加入新版本的趋势窗口。成功回执不是旧指令撤回或物理稳定确认。
- RPyC 成功结果含 ok、request_id、worker_id、previous_value、preset_value、max_error_ratio、status、changed；请求按实际执行顺序生效，后执行者覆盖先执行者。
- 非法值、worker 不存在、队列满、执行异常和退出有失败回执。默认等待 3 秒；超时返回 error=timeout、outcome=unknown，不取消、不自动重试。退出先关闭入口和待处理回执，再停止命令消费者和运行线程；断开中的客户端也可能收到连接关闭异常。
- 后台状态经 `feedback.status` 由 `ScopeApplication` 锁存，并可经 Web state/RPyC 只读查询；第一阶段无反馈编辑窗口。共享 FeedbackControl 保留 `expected_pid_revision` 等并发保护，第二阶段的编辑界面须携带并在冲突时拒绝旧编辑。
- RPyC 设定值修改不自动写配置文件；保存用户配置草稿是独立的显式操作（`SettingsStore`），不会应用或重建反馈任务。第一阶段保存草稿中的 `feedback_workers` 仍只是草稿。

服务关闭用 `--no-rpyc`，地址和端口用 `--rpyc-host` / `--rpyc-port`；`--no-rpyc` 只关闭监听，RPyC 仍是核心依赖（服务装配导入反馈模块），不能以 `--no-rpyc` 推断无需安装 rpyc。第一阶段不会自动投递反馈恢复批次；通过其他受控入口添加 worker 后，测量回执和反馈批次生效前客户端可能读到空列表，以实际查询结果为准。端口绑定失败会明确记错误，Python 服务继续运行。只开放上述 exposed 方法，禁止公开/任意属性访问、远程 setattr/delattr 和 pickle，不启用网络自动发现。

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

迁移前反馈面板允许 Kp/Ki/Kd 在 ±10000、DAC scale 在 ±1000 范围输入；第一阶段无反馈编辑界面，这些输入范围需在第二阶段 Vue 编辑器中保留（不得在界面外声称已有范围校验）。负增益或负 scale 可反转反馈方向，二者同时翻转则相互抵消；方向应按实际被控系统确认。

v0.9.3 的 DAC 读取优先使用 `b_voltage`；该字段为 None 时回退解析 `device_response` 中的 `B=540mV` 等串口回显，支持 mV/V，避免误匹配 `ZEROB`。非 success 响应、非法电压或无法解析时不发送，由 worker 执行失败冷却；这与 `use_set_ab` 的发送方式选择相互独立。

## 比值反馈（v0.9.2）

`MeasurementSpec(tag="ratio", feature="Ratio", numerator_tag="m1", denominator_tag="m2")` 将两个不同标量测量项的同帧比值作为被控量；不能自引用或引用另一个比值。处理器先算标量，再算比值，源缺失、NaN 或分母绝对值小于 `1e-9` 时，将原因写入 `FittedSnapshot.invalid_reasons[tag]`，不产出该比值。

Manager 将无效原因交给 `FeedbackWorker.report_invalid()`：RUNNING 转为 PAUSED，`stop_reason` 为“输入无效: <原因>”；PAUSED 只刷新原因，IDLE 忽略。该帧不执行 PID 或发送。用户 resume 后清空原因与趋势窗口；若下一帧仍无效会再次暂停。有效帧仍按原有死区、误差保护、趋势检测和冷却规则处理。

迁移前测量面板的比值行下拉、候选源/缺失提示、A/B 自动名称与通道隐藏随 Qt 删除；第一阶段 Vue 仅提供 Mean 编辑，Ratio 编辑器属第二阶段。核心 Ratio 定义、`numerator_tag`/`denominator_tag` 配置读写与旧标量配置兼容仍保留（不因无 UI 而删除）。

目标值表示期望比值（无量纲）；反馈极性可翻转增益或 DAC scale 其中之一。比值离目标较远时可能触发默认 `max_error_ratio=0.30` 的单帧保护。迁移前非 DAC 链路选择比值时 UI 给出非阻断提示，第一阶段无该编辑/提示界面（第二阶段承接）；本次离线测试不构成任何链路的物理闭环验收。

## 连接池与持久化

[RpycConnectionPool / ConnectionPoolManager](../../scope/io/rpyc_pool.py) 按 ip/port 共享池、引用计数，最后引用释放时关闭；max_size 限制连接数，min_size 与 idle_timeout 尚未实现保底和回收。同步建连、探活、响应解析及关闭在 executor 内完成，池锁内只操作借还状态，连接级超时不修改全局 socket 默认值。发送返回成功表示调用路径成功，不等于物理闭环验收。

目标显式用 target_to_dict / target_from_dict 转换，JSON 中包含类型标记 Ad9910Target / RtmqTarget / DACTarget。Manager 的 get_config/load_config 显式处理 PidConfig、target 和 worker 配置；`SettingsStore` 用 `feedback_workers` 字段保存草稿，第一阶段不自动应用/恢复；第二阶段恢复通过 load_batch 命令路径并校验测量版本。

## 验证入口

[输出隔离](../../tests/test_feedback_safety.py)、[独立调度](../../tests/test_feedback_isolation.py)、[远程权限/生命周期](../../tests/test_feedback_rpyc_server.py)、[PID](../../tests/test_pid_controller.py)、[Worker](../../tests/test_feedback_worker.py)、[Manager](../../tests/test_feedback_manager.py)、[命令](../../tests/test_feedback_command_worker.py)、[AD9910](../../tests/test_ad9910_sender.py)、[RTMQ](../../tests/test_rtmq_sender.py)、[DAC](../../tests/test_dac_sender.py)、[连接池](../../tests/test_rpyc_pool.py)。[比值测量回归](../../tests/test_ratio_measurement.py) 保留同帧计算、分母保护与无效暂停；[平台诊断](../../tests/test_plateau_measurement.py) 保留同窗/日志行为；旧反馈/测量/通道面板测试随 Qt 删除，第一阶段行为由 [test_web.py](../../tests/test_web.py)、[test_application.py](../../tests/test_application.py) 与 [e2e/test_web_flow.py](../../tests/e2e/test_web_flow.py) 的配置/测量/显示流接替，反馈编辑界面在第二阶段补齐。DAC 回归包含读取回退解析。离线回归与实机证据分开见 [NOW](../current/NOW.md)；未完成事项只在 [待办](../status/ACTIVE_TODO.md) 维护。旧 Slot 方案见 [归档索引](../archive/INDEX.md)。
