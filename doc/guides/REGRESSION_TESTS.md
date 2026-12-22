---
kind: reference
status: active
scope: verification.regression-responsibilities
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-21"
applies_to: 2026-12-21 working tree regression cleanup, offline evidence only
source: project-maintained
source_commit: 9f6e579467f81732e04765e9875fb8b0fc61c1e3
---

# 回归测试职责与合并依据

每个测试场景必须能说明：触发条件、可能发生的错误、可观察结果，以及相对于保留场景的独有覆盖。不能仅凭名称相近、命中同一代码行或测试数量判断重复。当前执行结果只在 [NOW](../current/NOW.md) 维护。

## 测试目的与本项目落点

行为测试原则统一见 [AGENTS](../../AGENTS.md)。下列六类是设计目的，不是新增六套执行入口；现有 TEST_GROUPS 仍是选测分类唯一来源，同一场景可同时保护多个目的，但不因此复制。

| 目的 | 本项目判据/代表范围 | 不应固化的细节 |
| --- | --- | --- |
| 核心逻辑 | PID、Mean/Ratio、触发与显示抽取，使用独立算例/参考值 | 用待测函数反算期望，复制一份生产算法 |
| 接口契约 | Control 回执、EventBus 载荷与真实 sender/RPyC 协议；未来 Web 在实际建立后验证 | 私有字段布局、无契约意义的调用顺序 |
| 代表性端到端 | 当前采集→测量→配置保存/恢复及反馈流程；Vue 替换后对应浏览器链路 | 为每个控件或目标重复同一流程、只接前端专用假后端 |
| 抽象能力 | 仅有实际扩展接口变更时，加入一个新的模拟测量项/目标验证能力 | 为迁移凭空创建配方框架或穷举已有功能 |
| 风险恢复 | 一次恢复、超时/断连、旧代次/重复消息、缺失数据、资源释放失败 | 无法从支持路径到达的内部拼造矛盾冒充生产故障 |
| 性能回归 | 同负载下的有效结果数、端到端耗时、CPU/内存和设备重建次数 | 只看测试数/覆盖率或降低有效结果数换速度 |

每个新增场景先写清触发、错误、可观察结果和相对现有场景的独有覆盖，再决定文件/节点。故障用例需确认实际进入故障窗口；独立判据不能调用待验证逻辑。替身来自真实驱动/服务契约，但不能把离线通过解释为实物验收。

Qt 删除时分类、运行器与实际测试同步调整，不为保留私有方法或控件结构增加 shim。删除实现绑定测试前，核对其有效行为是否由核心/契约/新端到端等效承接；尚未承接的明确列为能力缺口，不用 skip 或降低要求制造完整通过印象。

## 功能分类与定向入口

主分类由 [离线运行器 TEST_GROUPS](../../scripts/run_offline_tests.py) 维护，每个测试文件只归入一个主分类；用例可以覆盖相邻模块。保留现有文件与夹具位置，通过运行入口分类。新增测试文件必须登记分类，tooling 组验证分类无遗漏、无重复。

| 分类 | 功能/文件 | 常见修改后的补充边界 |
| --- | --- | --- |
| foundation | RawFrame、模拟器与 EventBus（test_phase0、test_event_bus） | 消息/队列变化补 measurement_control 或反馈命令的具体节点 |
| hardware | 触发检测、ArtDevice、DeviceManager | 生命周期/恢复变化补 feedback-safety；显示变化补 device_config_ui |
| measurement | 测量命令、比值、平台诊断 | 规格/有效性变化补相关 feedback-safety、measurement_panel 节点 |
| pid | PID 数学、窗口、限幅 | 参数保护变化补 feedback_worker / feedback_setpoint 对应节点 |
| feedback | Worker、Manager、命令、设定值 | 异步/撤销变化补 feedback-safety；远程入口变化补 remote |
| feedback-safety | 独立消费、并发隔离与真实输出许可 | 按具体 sender 与撤销原因选参数化节点，不默认跑全部组 |
| remote | RPyC 服务、连接池、回环协议 | 池变化补受影响 sender；设定值变化补 feedback_setpoint |
| outputs | AD9910、DAC、RTMQ 协议适配 | 优先单个 sender 文件；写许可变化补相应安全节点 |
| ui | 通道、测量、反馈面板与设备配置 Qt 集成 | 优先对应面板文件；启动/保存恢复连接变化补 e2e-ui 节点 |
| config | 配置文件读取、默认配置 | 启动回退变化补 e2e-ui 的恢复节点 |
| tooling | 离线拦截、分类完整性与范围选择 | 运行器改动定向执行此组，列表命令可只读检查 |
| e2e-ui | 真实 ScopeApp / Qt 启动与保存恢复 | 优先相关流程节点，按实际连接关系扩展 |
| e2e-art | ART 验收 CLI、替身驱动与报告复核 | 按预检、采集、报告或清理节点选择；不能替代实机验收 |

```powershell
# 只列分类，不执行测试
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --list
# 定向模块；--group 可以重复，但不能借此变相全量
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group measurement
# 定向文件或节点（保留离线审计、临时目录与线程检查）
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_dac_sender.py
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_pid_controller.py::test_pid_step_basic
```

运行器无范围参数时直接报错，不再默认执行完整套件。多个组/重复文件会去重；更细的范围使用 pytest 节点。`--e2e` 对应 e2e-ui + e2e-art，不等于项目全量，也不应成为每次修改的默认步骤。

## 全量回归授权

后续修改默认只执行与改动有关的定向回归，先简要说明选择依据。纯文档改动只做治理及 diff 检查。定向失败先定位，不自动扩大为全量；跨模块改动也应先跑有关模块及其边界。

需要全量时，先完成可独立进行的定向验证，再向用户说明：

1. 改动影响哪些共享基础或连接关系，以及定向验证仍缺少什么覆盖。
2. 准备执行的范围（含不含端到端）、具体命令、根据近期记录估计的耗时/成本。
3. 全量预期能额外发现什么故障。

取得当前任务的用户明确授权后再执行。用户已明确要求全量时，说明上述理由与范围即可执行，不重复询问。此前任务的一次授权不是以后每次修改的永久授权。不得通过裸 pytest、批量遍历所有分类或其他入口绕过这条规则。

```powershell
# 仅在用户已明确授权当前任务的全量回归后执行
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --full
```

`--full` 仅防止无意选中全部测试，脚本不能判断聊天授权，执行者仍须遵守 [AGENTS](../../AGENTS.md)。没有全量授权时，报告本次定向范围和结果，不把它表述为完整基线已重新通过。

## 保留与合并规则

- 同一入口、同一状态、同一故障和相同观察结果，合并搭建与断言。新增数字本身不是新增故障覆盖。
- 参数化保留不同故障类别：零与接近零分母、NaN 与正负无穷、相等与严格更旧序号、三种实际 sender、不同撤销原因及启动/文件恢复入口。
- 单元测试负责计算或局部契约；集成测试负责真实总线、队列、线程与回执；端到端负责实际应用启动和 Qt 事件流。后两者只有新增连接关系或时序故障时才独立保留。
- 不测试任意源码形状（例如禁止 return、禁止某私有属性名）。测试实际输入、输出、状态和副作用。
- 不在测试里复制生产分支再断言复制品。调用真实入口，只替换硬件、远端或用于控制时序的依赖。
- 异常测试必须实际注入异常，并观察隔离、回执或后续可用性。只执行正常值而声称覆盖异常应删除。
- 对状态积累使用同一对象；用事件确认进入目标阶段。取消、恢复、重启不能仅依靠 sleep 后“不抛异常”。
- 限幅要断言正确的饱和值和符号，避免恒定零也通过。序列化既核对持久化格式，也验证恢复，避免往返双方一起写错仍通过。
- 明确属于公开默认行为与兼容性的默认值测试可保留；私有配置赋值检查应优先合并到实际行为场景。

## 全量模块的独有职责

本轮检查原有 29 个测试模块的 457 个测试函数及其参数化场景；合并后为 28 个模块、404 个函数。模块数变化来自移除重复的 MeasurementConfigWorker 文件，以及将 ChannelPanel 源码测试改名为行为测试。函数数与 pytest 收集的参数化用例数不是同一指标。

下表包含全部模块；未修改的模块也列明了保留原因。表内文件名均相对于 tests/。

| 模块 | 应发现的独有故障；本轮决定 |
| --- | --- |
| test_phase0.py | RawFrame 维度/采样率、时间轴；规格约束；快照查询；模拟数据形状、幅度、循环和故障注入；将模拟启停合并为逐会话回调与线程回收行为 |
| test_trigger_detector.py | 上升/下降沿、帧内锁定、跨块拼接、多帧和非法参数；reset 后使用新内容证明旧半帧不混入 |
| test_art_device.py | 驱动调用参数、实际读取/帧元数据、有限/连续模式、rearm、错误传播、释放失败与断流；移除重复 smoke/reset 和私有属性名限制，保留真实失败次数与副作用断言 |
| test_device_manager.py | 生命周期归属、一次恢复、首帧确认、旧回调、回滚、时效、退出、日志、手动重试与设备线程执行；故障位置和会话不同，保留 |
| test_event_bus.py | 独立消费、退订不影响旁听者、未知对象、非阻塞入队结果；退订与统计、队列容量合并观察 |
| test_measurement_control.py | 双 topic 顺序、溢出回执、关闭/取消、非法完整快照、tag 版本依赖和计算中换规格；接收旧 worker 文件的应用/跳过指标断言 |
| test_measurement_config_worker.py（已合并） | 直接 _apply_change 的两例由上行真实命令流覆盖；相等与严格更旧编号均保留，避免仅测相等漏掉错误比较运算符 |
| test_ratio_measurement.py | 引用约束、缺源、小分母、负分母、NaN、同帧源池、无效原因及暂停/恢复；同一处理器跨帧交换数值；同一处理器验证告警节流与到期重新告警 |
| test_plateau_measurement.py | 同窗原始切片、输入无效、容差、超限仍反馈、警告帧身份、交互锁定、定位、配置往返与日志释放；并非普通 Mean 或 Ratio 的重复 |
| test_pid_controller.py | P/I/D、积分窗口、积分限幅、输出限幅、死区、重置和指标；限幅双向精确验证，避免恒定零假通过 |
| test_feedback_worker.py | 直接公开入口、状态转换、PID 历史、sender 选择与参数、序列化、发送冷却、重叠调用、误差和趋势保护；删除假异常测试，生命周期和往返断言并入现有行为 |
| test_feedback_manager.py | 任务注册/重复/删除、批量替换、列表/计数、目标路由和独立分发；重复 start、stop、restart 合并验证订阅不累积；夹具退出清理 manager |
| test_feedback_command_worker.py | 动作路由、旧命令、实际执行队列回执、批次原子性、过期编辑与测量版本；不能由 manager 的直接 API 测试替代 |
| test_feedback_setpoint.py | 设定值局部更新、保护参数不变、旧发送完成、队列排序、请求回执和编辑冲突；独立于 PID 数学与网络认证，保留 |
| test_feedback_isolation.py | 慢目标、每 worker 邮箱、同设备串行、淘汰帧中的无效原因、在途回收、单 worker 异常和十通道并发；保留事件控制的时序覆盖 |
| test_feedback_safety.py | 真实 sender 的建连/远端读取/写入期间撤销、模拟隔离、代次/来源/时效/测量版本与手动放行；三 sender 与四撤销原因均保留 |
| test_feedback_rpyc_server.py | 真实回环协议、服务暴露范围、认证/授权、TLS 配置与互操作、超时非取消、并发、监听/退出；网络边界不同于本地命令测试，保留 |
| test_ad9910_sender.py | 远端方法/参数、频率和幅度映射、限幅、业务拒绝与连接归还、Worker 冷却；连接池登记检查并入初始化，删重复显式默认模式赋值 |
| test_dac_sender.py | 远端电压读取、read→scale→clamp→write、set_ab/set_b、响应格式/单位/优先级及失败不写；映射默认范围与池登记并入现有场景 |
| test_rtmq_sender.py | set_sideband 的目标编号、通道和正负增量及异常；池登记并入初始化，保留协议适配差异 |
| test_rpyc_pool.py | 实际容量、复用、死连接、归还、关闭、锁外 ping、真实回环建连和取消安全；取消与后续可用性合并，使用事件确保取消发生在建连期间 |
| test_channel_panel.py（原 test_channel_panel_source.py） | 实际恢复不连续的多个通道，非法索引夹在中间也不能提前终止；核对完整导出和控件查询，替代 AST 禁止 return |
| test_config_manager.py | 默认文件读取、缺失文件和随项目提供的配置结构；删除复制启动逻辑的测试，启动回退交给真实应用端到端流程 |
| test_measurement_panel.py | 比值控件、候选增删、缺源、配置兼容、运行规格发布、无效显示、选择持久性和比值链路提示；候选/转换/显示重复观察合并 |
| test_feedback_panel.py | 恢复 ID 后连续新增、打开编辑器时远程改变版本、暂停原因与计数显示；Qt 状态与本地 worker API 不同，保留 |
| test_device_config_ui.py | 无帧时的 Qt 状态/回执、草稿、异步应用、旁听溢出、删除突发、历史保留和旧帧清理；定向延迟与队列故障未被顺畅 E2E 替代 |
| test_offline_tests.py | 各 Python 审计事件阻止驱动及外网、保留回环；逐事件保留，不能只测 connect 推断 bind/sendto 同样受保护 |
| e2e/test_scope_flow.py | 实际 ScopeApp、Qt 模态事件、采集/测量线程、控制与恢复链路；新增用户文件不存在/缺反馈段回退，保留显式空列表不回退 |
| e2e/test_art_acceptance.py | CLI 参数/两模式预检、真实 ArtDevice+替身 Task、配置→帧→测量→报告、存储失败/中断/退出与报告复核；不等同于单独测驱动或 JSON 格式 |

## 合并去向与覆盖补强

| 原场景 | 处理与保留位置 |
| --- | --- |
| RawFrame/MeasurementSpec 赋值与模拟器 basic、waveform、frame variation | RawFrame 查询和规格拒绝场景保留；模拟形状、dtype、幅度合并到 make_raw_frame，变化幅度并入 pregenerated_frames |
| 模拟器 event_driven、thread_cleanup | callbacks_restart_and_threads_are_joined 在两个独立会话分别等到回调、核对线程退出，避免两次启动累计数量掩盖第二次启动失效 |
| ART close、start_stop、reset、driver_has_no_autonomous_reconnect_loop | close 并入 double_close 并核对停止状态；启停由实际读取覆盖；reset_calls_device_reset_api 同时核对返回值和 DLL 调用；重试由故障发生次数和管理器一次预算测试承担 |
| Worker init/start/stop/pause、process_running、process_error_isolation | 启停与暂停断言并入重复启停/恢复；PID 状态和真实发送验证正常处理；无故障注入的假隔离用例删除，真正隔离由 feedback_isolation 的异常注入承担 |
| Worker stop_closes_sender、target_roundtrip、target_roundtrip_dac | 分别并入创建 sender 后关闭、AD9910/DAC 明确持久化格式测试；恢复结果须等于原目标 |
| Manager init、start_stop、start_twice、三个 subscription 场景 | 合并为 restart_has_one_subscription_and_stop_removes_it，观察初始状态、重复启动、退订与再次启动 |
| Manager get_config、list_empty、get_active_count、load_config_replaces_existing | 并入 add_worker、list_workers、pause_resume、load_config；替换已有任务后再加载空批次，观察实际清空 |
| Manager paused_worker_still_refreshes_subscribed_value | 并入 running_worker_unchanged_while_other_paused，保留暂停读数/误差刷新、不计算，以及另一 worker 继续运行 |
| MeasurementConfigWorker apply/skip | measurement_control 的重复投递/过期命令场景同时核对实际 specs、版本、指标与回执 |
| MeasurementPanel new_candidate、exports_ratio、ratio_item_converted、invalid_display、channel_hidden | 分别并入 candidates_are_scalar_rows_only、config_roundtrip、publish_includes_completed_ratio、valid_value_clears_invalid、ratio_row_hides_channel_and_window |
| EventBus subscribe_returns_queue、unsubscribe_removes_queue、metrics、unknown_topic | 合并到 independent_queues、keeps_other_subscribers 与 unknown_queue；保留容量、独立数据、退订后投递与统计副作用 |
| 三个 sender 的 init_acquires_pool、DAC default_range、显式 amplitude mode | 在现有初始化核对池实例和默认范围；有效模式由实际发送行为覆盖，非法模式仍单独拒绝 |
| Pool init 默认/自定义、creates_connection、singleton、release_last | 容量行为、连接复用、acquire_release_refcount 承担；引用最后归零须关闭一次，未知归还不能损伤现有池 |
| Pool cancel_returns_connection、after_cancel_usable | 合并为 cancel_during_connection_creation_releases_once_and_pool_remains_usable；事件保证发生取消，观察一次归还及后续复用，取消前已完成不能假通过 |
| Pool create_connection_no_deadlock_under_lock | 改为真实回环公开 acquire→RPC→release→close，不人为持有生产调用已不使用的私有锁；端口动态分配，退出检查服务线程 |
| ChannelPanel no_stale_return、ConfigManager fallback | 前者改为多通道行为；后者由真实启动恢复流程的两种来源覆盖，不在测试中复制生产分支 |
| Ratio invalid_does_not_raise、invalid_snapshot_pauses_worker | 同一处理器验证节流，保留每帧 invalid；暂停原因/零计算合并到 invalid_only_affects_its_worker；原始帧到暂停的集成链路保留 |
| Ratio same_frame_values、TriggerDetector reset、PID limits | 分别补强跨帧源值隔离、旧半帧不混入、双向精确饱和值；通过原先的弱断言不代表这些行为正确 |

## 执行与证据边界

遵循 [环境指南](ENVIRONMENT.md) 使用项目解释器。经授权的 `--full` 完整套件已包含 tests/e2e；`--e2e` 是单独隔离复核，不是额外的不同覆盖。此前清理任务已按当时用户要求执行两者，历史结果见 NOW；后续任务不据此默认重跑。

这些结论来自静态职责核对与离线回归，不是形式化覆盖证明，也没有以行覆盖率或变异测试分数证明所有潜在故障都已覆盖。替身 Task、假 sender 与回环服务均不能代替物理采集和真实输出验收。
