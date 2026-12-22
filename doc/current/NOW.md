---
kind: reference
status: active
scope: project.current-state
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-21"
applies_to: master@9f6e579 plus 2026-12-21 working tree including bounded hardware recovery and plateau diagnostics
source: project-maintained
source_commit: 9f6e579467f81732e04765e9875fb8b0fc61c1e3
---

# 当前项目状态

本页区分已提交基线、工作树验证和历史观察。接口以 [反馈规范](../specs/FEEDBACK_SPEC.md) 及 [EventBus 规范](../specs/EVENTBUS_SPEC.md) 为准。

## 工程原则与迁移估算更新（仅文档）

参考邻仓 orchestrator 的 AGENTS 工程原则，结合本项目补充根 AGENTS 的需求边界、Deep Module、兼容性分层、可达故障与校验五问、行为测试及离线安全要求。架构校验表和回归职责保留本项目事实与入口，不引入邻仓 SQLite/配方/站点账本假设。Vue 方案撤下缺乏实测的固定人日预算，改为首条无 Qt 编辑闭环后校准剩余工作；迁移范围与安全要求不降低。本次仅文档；文档治理、根 AGENTS 相对链接/命令静态检查及 git diff --check 通过。未执行运行时测试或实机操作，既有实现与测试基线不变。

## Vue 替换 Qt 规划（仅文档）

已创建 `codex/vue` 分支（起点 `master@c6eabe117fe05bfa8923c659c46b11bd5f5d20e7`），细化实施包 V1–V5、接口草案、状态/配置与测试迁移边界。已按最终移除 Qt 的目标重写 [迁移提案](../project/VUE_MIGRATION_PLAN.md)：Python 核心独立服务化，Vue 承担交互，第一阶段即打通无 Qt 的采集/测量编辑与配置回读。该方向取代此前保留双界面的提案；当前运行实现仍为 Qt，尚未抽取新应用运行时、增加 Web 接口或创建 Vue 项目。本次文档治理校验与 git diff --check 通过，未执行运行时测试或硬件操作；实施项见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)，本条不刷新既有测试基线。

## 2026-12-21 功能分类与定向回归策略（工作树）

- 离线运行器将现有 28 个测试模块归入 foundation、hardware、measurement、pid、feedback、feedback-safety、remote、outputs、ui、config、tooling、e2e-ui、e2e-art 共 13 个主分类。`--list` 只读列举，`--group` 可重复，亦可传入具体文件/节点；去重后沿用离线审计、临时目录与线程检查。现有夹具和文件位置保留，分类完整性由 tooling 用例检查。
- 无参数不再默认全量，需显式选择范围。完整套件改用 `--full`；该参数不是用户授权证明。AGENTS、[分类及授权规则](../guides/REGRESSION_TESTS.md)、环境和验收指南统一规定：后续修改优先相关定向回归；全量前必须说明剩余风险、必要性、范围、预计耗时/成本，并获得当前任务的用户明确授权。不能沿用此前任务的一次授权或分批遍历全部分类变相全量。
- 本轮仅运行项目解释器 `-X utf8 -m scripts.run_offline_tests --group tooling`：**7 passed in 0.55s**。覆盖分类无遗漏/重复、无范围拒绝、全量/定向冲突、节点选择与去重，沿用驱动/外网审计规则测试。`--list` 正常输出全部分类；文档治理及 `git diff --check` 通过。
- 本轮未运行完整离线或完整端到端套件，没有刷新下方上一轮完整基线；未连接真实硬件或外部输出。

## 2026-12-21 全量回归职责清理（工作树，离线证据）

- 按独有故障覆盖检查原有 29 个模块、457 个测试函数（594 个参数化用例），将重复搭建与断言合并，保留输入、协议、异步等待、真实写入前撤销、持久化和退出边界。清理后为 28 个模块、404 个测试函数；完整模块职责、合并去向与保留理由见[回归测试职责](../guides/REGRESSION_TESTS.md)。本轮只修改测试及文档，原有实现工作树保留。
- MeasurementConfigWorker 的两项直接调用测试并入真实 EventBus/回执/版本测试，保留相等与严格更旧序号及独有指标。ChannelPanel 的 AST 禁止 return 改为实际恢复多个通道并跳过非法索引的行为测试。删除复制启动逻辑的 fallback 测试，新增真实 ScopeApp 启动时用户文件缺失、反馈段缺失的端到端场景；原有显式空列表不回退场景保留。
- 合并模拟启停、Worker/Manager 生命周期、退订统计、sender 池登记和目标序列化重复场景。模拟器逐会话确认回调并检查线程退出；连接池用事件确认取消发生在建连期间，验证一次归还及继续复用；私有持锁建连测试改走真实回环公开 acquire→RPC→release→close。
- 删除没有故障注入/结果断言的假异常测试，保留实际异常隔离用例。比值在同一处理器验证跨帧源隔离与节流到期；PID 正负限幅精确断言，触发 reset 后检查不混入旧半帧。三 sender/四撤销原因、远程协议与 TLS、设备一次重连、报告损坏/存储失败等独立覆盖保留。
- 最终代码使用项目 `.venv\Scripts\python.exe` 执行 `-X utf8 -m scripts.run_offline_tests`：**542 passed in 49.79s**；独立 `-X utf8 -m scripts.run_offline_tests --e2e`：**45 passed in 32.55s**。完整套件包含端到端用例；独立执行是隔离复核。清理不以耗时或用例数作为充分性证明。退出未报告运行线程残留，未连接真实 ART 或外部反馈目标。
- 文档治理与 `git diff --check` 通过。上述结论不包含物理采集/闭环验收，也未以覆盖率或变异测试证明所有潜在故障都已覆盖；实物状态不变。

## 2026-12-21 校验职责合并（工作树，离线证据）

- 按“每道校验必须说明新增故障覆盖，否则合并”复核配置、采集、测量、反馈、远程入口与验收报告。保留理由逐项登记于[架构校验表](../project/ARCHITECTURE.md#校验职责与合并原则)，并写入 AGENTS 规则。
- 合并普通测量与平台诊断的切片入口；平台均值通过诊断结果检查后直接登记；比值不再重复验证私有标量源池的有限性。保留小分母、计算溢出和缺源检查。
- 反馈公开 offer/process 各自检查输入一次，邮箱通过私有 _process_value 消费已验证值；锁等待后的运行状态、版本、时效及硬件执行前许可仍检查。RPyC 单项查询的重复 worker_id 检查集中到 _query，显式 None 仍拒绝。
- NaN 比值测试改为从原始帧进入实际测量流程；新增两个公开反馈入口对 NaN/正负无穷的六项拒绝测试。故障隔离测试在实际私有消费路径注入异常。
- 最终代码使用项目 `.venv\Scripts\python.exe` 执行 `-X utf8 -m scripts.run_offline_tests`：**594 passed in 46.30s**；独立 `-X utf8 -m scripts.run_offline_tests --e2e`：**43 passed in 26.07s**。未连接真实 ART 或外部反馈目标，未报告运行线程残留。文档治理及 `git diff --check` 通过。物理验收状态不变。

## 2026-12-21 硬件一次重连与故障记录工作树

本节覆盖前述平台测量增量之上的设备恢复改动；下方日期记录保留当时行为与证据，不代表现行恢复策略。

- 硬件启动、读取、正常 rearm 失败、帧组装异常和静默断流统一交给 DeviceManager，ConfigWorker 在设备线程最多重连一次。驱动层已移除独立 art-reconnect 线程、多次重试和自动 reset 恢复链。显式 --mock 仍可用，硬件模式不回退模拟器，ScopeApp 不再自动保存配置或重启进程。
- 重连候选启动后保持 recovering；当前恢复会话有效且未过期的首帧由设备线程验证后恢复采集健康。旧会话、普通健康通知、Task 创建成功均不能解锁。正常有限外部触发等待不误算失败；重连后再次启动/读取/帧组装失败、无效首帧或采集进度超时均锁存需要人工处理的 error，不做第二次自动恢复。旧资源释放失败时不创建新 Task。
- HardwareJournal 在设备线程写入 UTF-8 轮转 `logs/hardware.jsonl`，记录故障编号、UTC 时间、阶段、次数、参数、配置、设备代次、最近有效帧和原始堆栈；通讯测试失败也留档。文件 I/O 不进入采集回调、Qt slot 或反馈线程。磁盘错误保留最近 256 条内存记录，5 秒后重试写入，不增加硬件重连次数。
- device.status 增加 incident_id / recovery_attempt / requires_attention；UI 非模态故障提示按编号去重。设备页和提示框的 retry 通过共享 ConfigControl / config.change / ConfigWorker 执行，仅使用最近生效配置；新参数须显式应用。任何采集恢复后真实反馈仍需本地操作员手动放行。
- 已更新驱动、设备管理器、Qt、反馈安全及替身 Task 端到端回归；覆盖精确一次重连、再次读取失败不重复恢复、异常日志关联、首帧验证、时效、退出取消、资源释放失败、正常触发等待、手动重试与输出许可。最终使用项目解释器运行 `-X utf8 -m scripts.run_offline_tests`，**588 passed in 44.59s**；独立 `-X utf8 -m scripts.run_offline_tests --e2e`，**43 passed in 26.17s**。设备、驱动、Qt 与反馈安全定向回归 **155 passed in 7.61s**。退出未报告运行线程残留。默认硬件诊断路径在每项测试的独立临时目录中，本次开发的早期离线日志移至 `.venv`，不作为现场证据。文档治理及 `git diff --check` 通过。
- 本轮未连接真实 ART、DAC、AD9910 或 RTMQ；现场 USB 断连、驱动错误码、故障耗时和物理输出仍待验收，见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。操作见 [环境指南](../guides/ENVIRONMENT.md#硬件错误与人工处理)。

## 2026-12-21 平台测量与波形定位工作树

此节在上述未提交工作树基础上记录固定窗口交互与平台诊断。原有工作树改动予以保留。

- 测量行与波形窗口通过稳定 tag 双向选择，通道同色并突出当前通道。定位按钮/双击另行缩放，选择本身不改变视野。窗口默认锁定，显式编辑允许移动边界、整体拖动或修改起止数字；松开/编辑结束经 MeasurementControl 提交。无自动定位、多项统一平移。
- Mean 可启用同窗口原始 Vpp 检查，允许值为 `绝对容差 + 相对容差 × |Mean|`。初值 0.01 V 和 5% 不是实测阈值，旧配置默认关闭。超限保留有效平均值和比值源，**不因本项检查暂停反馈**；窗口无效/不足两点/非有限数据仍走既有无效保护。
- 超限在测量线程写入 UTF-8 轮转 `logs/plateau.log`，持续异常同 tag 每 5 秒最多记录一次；主线程合并非模态弹窗，每项间隔至少 30 秒。已由 UIBridge 消费的超限帧不因本轮最后一帧正常而丢失提醒；有界队列之外的瞬时事件以后台日志为复核依据。
- 波形标签核对来源、设备代次、帧号及已应用测量版本；UI 最多暂存四个已收到的原始帧供测量结果配对，无法配对显示“等待本帧结果”。测量列表保持最新结果语义。
- 新增 [平台测量回归](../../tests/test_plateau_measurement.py)，覆盖同窗边沿排除、零均值容差、无效窗口/NaN、阈值校验、超限平均值与比值保留、实际 FeedbackManager/Worker 继续处理、锁定/编辑/反向选择、定位缩放、配置往返、非模态提醒限流、帧匹配、后台日志落盘关闭和 UIBridge 合并提醒。使用项目 `.venv\Scripts\python.exe`：`-X utf8 -m scripts.run_offline_tests` 最终 **583 passed in 51.79s**；独立 `-X utf8 -m scripts.run_offline_tests --e2e` **43 passed in 27.23s**。最后补充无新帧时切换定位立即复用已配对结果，针对性平台回归 **15 passed in 0.81s**。离线运行均不连接真实 ART 或外部反馈目标，退出未报告运行线程残留。文档治理及 `git diff --check` 通过。
- 文档使用入口见 [环境指南](../guides/ENVIRONMENT.md#测量窗口与平台告警操作)，运行契约见 [反馈规范](../specs/FEEDBACK_SPEC.md#平台平均值诊断首版仅告警)。本轮未连接真实硬件；是否升级为超限暂停及容差标定只列入 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。

## 2026-12-19 第五阶段工作树验证

已提交基线仍为 `master@9f6e579467f81732e04765e9875fb8b0fc61c1e3`。以下证据对应包含前四阶段和第五阶段改动的工作树。

- 桌面端与[采集验收工具](../../scripts/art_acceptance.py)共用[运行时 topic 注册](../../scope/runtime/topics.py)。预检和报告复核均不打开设备。实机入口从首个会话使用指定配置，禁用模拟回退，不创建反馈服务。自动检查与实物签字分开，见 [ART 采集验收](../guides/ART_ACCEPTANCE.md)。
- 启动和文件加载按对应测量回执恢复反馈。消费者核对测量版本并校验整批任务，过期或无效批次保留原任务。显式空列表不再引入项目默认目标。新的本地编辑可取消未投递的恢复。反馈回执确认实际命令队列是否接收，旁听队列无法掩盖投递失败。
- [离屏 Qt 流程](../../tests/e2e/test_scope_flow.py)覆盖反馈新增、编辑、暂停、恢复、移除、保存加载、测量类型和时间窗变更、同一 key 读数一致、延迟回执、文件确认与设备换代。替身驱动覆盖正常等待触发、读取停滞、静默恢复、重配回滚和模拟回退。输出断言观察模拟发送器调用。
- [采集验收用例](../../tests/e2e/test_art_acceptance.py)使用[替身 Task](../../tests/e2e/conftest.py)，运行实际 ArtDevice、触发检测、设备和测量线程，覆盖两种模式起点、逐通道帧与测量配对、缺驱动、非有限值、异常形状、监控任务退出、回滚失败、中断、关闭或证据写入失败，以及混批、缺项与过期帧复核。仓库默认 JSON 实际仅运行预检，得到 `continuous → finite → continuous` 计划。
- 项目解释器 `.\.venv\Scripts\python.exe` 为 CPython 3.11.13。使用 [离线入口](../../scripts/run_offline_tests.py)运行 `-m scripts.run_offline_tests --e2e`，连续三轮各 **43 项通过**（25.34 s、25.50 s、25.62 s）。`-X utf8 -m scripts.run_offline_tests` 完整回归首次 **568 passed in 43.48s**。补充复核参数互斥和清理统计一致性检查后，同命令复跑 **568 passed in 42.77s**，按指南单独运行 `-X utf8 -m scripts.run_offline_tests --e2e` 得到 **43 passed in 25.31s**。相对第四阶段新增 61 项，包含上述 43 项端到端用例。离屏 Qt、asyncio 调试、RuntimeWarning 升级为错误，独立临时目录。测试进程禁止加载真实 artdaq 和非回环连接，退出未发现六类运行线程残留。
- 文档治理及 `git diff --check` 通过。PowerShell 解析了根 README、环境和验收指南里的 13 个代码块，实机步骤只做语法核对。按 Python 3.10 语法解析本工作树变动的 Python 文件，核对注册、AGENTS 和 EventBus 规范的 12 个 topic 一致。语法核对不代表在 Python 3.10 上执行了回归。
- **尚无本阶段实机验收结论。** 未连接 ART、AD9910、RTMQ 或 DAC，未进行跨主机或物理闭环测试。实物身份、实际采样时序、精度、驱动资源释放和输出端记录仍需现场确认，见 [活跃待办](../status/ACTIVE_TODO.md)。

## 2026-12-18 工作树验证

已提交基线为 `master@9f6e579467f81732e04765e9875fb8b0fc61c1e3`，包含 AD9910 业务失败处理。以下变化和验证针对该基线之上的工作树。

- 第一阶段完成模拟输出隔离、启动与重建设备回调绑定、`device.status` 输出许可、真实目标恢复前人工确认。RPyC 改为默认本机只读，写操作检查令牌和 worker 范围，跨主机需双向 TLS，改值保留误差保护。旧客户端按 [指南](../guides/FEEDBACK_RPYC.md) 迁移。
- 第二阶段完成每通道单槽独立消费、同设备串行、按 tag 锁存无效原因、在途写入前复核许可和旧任务异步回收。界面显示暂停原因、误差跳过数和合并帧数。
- 第三阶段将启动、重配、回退、通讯测试与退出集中到 [DeviceManager](../../scope/hardware/device_manager.py)，由 ConfigWorker 专用线程执行。`device.status` 统一驱动输出许可和 Qt 状态显示。配置回执区分入队拒绝、应用成功、恢复原配置、模拟回退和失败，版本只在新配置成功启动后递增。
- 第四阶段增加 [ART 会话进度监控](../../scope/hardware/stream_watchdog.py) 与 `stalled` 状态。连续读取和正常硬件触发等待分别计时。超时换代撤销真实输出，当前会话出现新帧后恢复显示，真实反馈仍需手动放行。三类发送器实际写入前复核原帧时效及测量项版本。
- [MeasurementControl](../../scope/runtime/measurement_control.py) 统一编号和投递。编辑、删除、清空与加载提交完整快照，`measurement.result` 与单请求 Future 报告终态，`measurement.status` 传递已生效的规格版本。测量、反馈和 UI 按版本拒收旧值，删除后无需新帧即可清理趋势。
- 项目解释器 `.\.venv\Scripts\python.exe` 实测 CPython 3.11.13。测试依赖按根目录 `requirements-dev.txt` 安装到项目虚拟环境。启用 asyncio 调试，使用 pytest `-q --ignore=.pytest_cache -p no:cacheprovider --basetemp=.venv/review-<UUID> -W error::RuntimeWarning`，**507 passed in 18.85s**。审计钩子拦截 artdaq 导入及非回环 socket bind/connect。
- 第一、二阶段完成时全量离线回归 375 项通过。设备安全、通道隔离、远程权限和连接池四组测试曾连续复跑三次，每次 78 项通过。
- 第三阶段完成时全量离线回归 441 项通过，新增 66 项用例。最终将 `test_art_device`、`test_device_manager`、`test_device_config_ui` 和 `test_feedback_safety` 连续复跑三次，每次 **111 项通过**（6.86 s、6.39 s、6.83 s）。每轮退出前检查 `scope-device`、`art-acquire`、`art-reconnect`、`sim-trigger`、`measurement-processor` 和 `async-worker`，均未见存活的同名线程。用离屏 Qt 查看 1024×720、1366×768、1920×1080 三种尺寸下的设备页。
- 另做一次离线并发验证，复用假驱动和实际容量为 8 的命令队列。5 轮、每轮 6 个线程各提交 80 次，两轮在队列排空前触发退出。2,400 个请求均匹配唯一终态，173 次应用、2,212 次立即拒绝、15 次退出中止。核对了请求编号、配置副本、版本递增和句柄释放。该次刻意制造队列拥塞，计数不代表设备吞吐量。
- 第三阶段覆盖 [设备状态机与配置回执](../../tests/test_device_manager.py)、[Qt 配置应用与无帧状态显示](../../tests/test_device_config_ui.py)、[ART 重试与关闭](../../tests/test_art_device.py)。
- 第四阶段新增 66 项用例。将 `test_measurement_control`、`test_measurement_config_worker`、`test_measurement_panel`、`test_device_config_ui`、`test_device_manager`、`test_art_device`、`test_feedback_safety` 和 `test_feedback_isolation` 连续复跑三次，每次 **216 项通过**（9.86 s、9.53 s、10.02 s），退出前均未发现上述运行线程残留。AGENTS 中的 12 个 topic 与实际注册一致，队列容量和淘汰策略也与 EventBus 规范逐项相符。
- 第四阶段的 [测量控制回归](../../tests/test_measurement_control.py) 覆盖双队列淘汰与拒绝、并发退出、重复请求、取消等待、计算跨版本及比值依赖。离屏 Qt 测试连续移除 13 项，确认无新帧时绘图对象、图例和缓存均清空。验证进程单独加载系统微软雅黑，核对 1024×720、1366×768、1920×1080 下的测量回执与重试入口。
- 实际 EventBus 容量下并发验证测量提交共 10 轮，每轮 6 个线程各提交 80 次，4 轮中途退出。4,800 个请求各有唯一终态，132 次应用、3,681 次被后续快照替代、987 次退出中止。正常结束的每轮最终规格都匹配最后一次提交。计数受线程调度影响，仅验证拥塞时的行为。
- 使用假 ART 驱动、真实 Qt 定时器和单调时钟进行一次断流验证。默认时限 5.5 s，本次约 5.55 s 观察到 `stalled`。恢复后读数由 0.25 更新至 0.75，设备先后进入 `starting → healthy → stalled → healthy → stopping → stopped`，退出时无残留工作线程。此观察不代表实机响应时间或调度上限。
- 其他验证覆盖 [模拟器与离屏 Qt、设备与输出许可](../../tests/test_feedback_safety.py)、[慢目标、无效帧淘汰与十通道隔离](../../tests/test_feedback_isolation.py)、[真实回环 RPyC 与双向 TLS](../../tests/test_feedback_rpyc_server.py)、[连接回收](../../tests/test_rpyc_pool.py) 和 [反馈卡片](../../tests/test_feedback_panel.py)。使用实际模拟器和 ART、目标设备替身，未连接 ART、AD9910、RTMQ 或 DAC，未进行跨主机或物理闭环验收。

## 历史基线与证据

- 分支：`master`；功能基线：`c283021c01601d59bee7478596f860049da78ba8`（包含 v0.9.2 比值反馈和 v0.9.3 DAC 读取回退）。2026-11-16 从 `origin/feat/ratio-feedback` 快进合并，文档整理随后的文档提交保存，未改动功能代码。
- 2026-11-16 使用 `.venv\Scripts\python.exe` 完整离线回归：**282 passed in 13.48s**。使用下述专用临时目录命令，未连接硬件。
- 历史核对日期：2026-10-05；本轮按代码检查数据流、topic 注册、配置应用、反馈发送和环境路径。
- 历史 v0.9.1 代码基线完成离线回归：**217 passed in 7.16s**。项目解释器为 `.venv\Scripts\python.exe`，Python 3.10.0。
- 验证命令：`& .\.venv\Scripts\python.exe -m pytest -q --ignore=.pytest_cache -p no:cacheprovider --basetemp=<新建且未使用的临时目录>`。缓存和系统 pytest 临时目录存在访问权限问题，因此绕开它们；未修改测试。
- 本轮整理未连接 ART、AD9910、RTMQ 或 DAC，没有产生新的硬件验收结论。

## 历史功能与验证记录

### 2026-12-03 AD9910 业务失败回执（已提交）

Ad9910Sender 现在检查 set_frequency、set_amplitude、adjust_amplitude 的远端布尔结果；服务端返回 False 时返回发送失败、记录拒绝日志，不更新本地最后成功设置值。FeedbackWorker 无需改动，沿用发送失败后的 5 秒冷却，拒绝操作不记录首次成功、不计入成功反馈趋势。

新增 7 项回归覆盖三个入口的成功/拒绝结果、设置缓存保留、连接归还及真实 Sender → Worker 的失败冷却和恢复。先在修复前复现 **4 failed、3 passed**，修复后 sender/worker 专项 **66 passed**；完整离线回归 **326 passed in 11.69s**。本机 `.venv` 实际为 Conda 布局，使用已核实的项目解释器 `.venv\python.exe`（Python 3.10.20），与下方生产机 Windows venv 路径区分。完整回归使用新建 `.venv/pytest-ad9910-<UUID>` 临时目录、关闭 pytest 缓存，并以进程审计钩子阻止 artdaq 导入和非 loopback socket bind/connect。未连接硬件，未产生新的物理闭环验收证据；本节不改变已提交基线和历史验证记录。

### 2026-12-03 初版入站 RPyC（历史行为）

当时引入查询、设定值控制、入队与业务执行回执，以及无采集帧时的 UI 刷新。初版的默认监听范围和设定值保护策略已由本页顶部的工作树改动取代。

2026-12-03 用项目 `.venv\Scripts\python.exe` 完整离线回归：**319 passed in 9.39s**。测试进程注入审计钩子，以 ImportError 阻止 `artdaq` 导入（覆盖现有缺驱动回退测试），拒绝非 loopback 的 socket bind/connect；使用 `pytest -q --ignore=.pytest_cache -p no:cacheprovider --basetemp=.venv/pytest-rpyc-full-<UUID>`。覆盖真实本机 RPyC、多客户端、非法值、队列满/超时/退出回执、隔离设备与配置的 ScopeApp 启停、无新帧 UI 同步、旧编辑窗口保护、配置保存恢复。服务默认地址/开启状态由构造和参数测试验证，网络集成仅绑定 127.0.0.1 的临时端口。未连接 ART、AD9910、RTMQ 或 DAC，未验证跨主机路由、防火墙或物理闭环。用法见 [RPyC 指南](../guides/FEEDBACK_RPYC.md)，规范见 [反馈](../specs/FEEDBACK_SPEC.md) / [EventBus](../specs/EVENTBUS_SPEC.md)。

本节记录本次 RPyC 功能提交的验证，不改变上方历史基线 commit 和硬件证据。

### 2026-12-03 文档更正：解释器路径按生产机实况统一

生产机 `.venv` 实测为 Windows venv 布局（含 `Include`、`Lib`、`Scripts`、`pyvenv.cfg`，无 `conda-meta`），解释器为 `.venv\Scripts\python.exe`，Python 3.10.0。原文档写作 `.venv\python.exe` 并称 conda 3.10.20，与实际布局不符，现已在 `AGENTS.md`、`README.md`、`doc/guides/ENVIRONMENT.md`、`doc/guides/FEEDBACK_RPYC.md`、`doc/project/TECH_STACK.md` 及其命令示例中统一为 `.venv\Scripts\python.exe`，并去掉 `conda activate` 步骤。`doc/archive/` 与 dated record 保留原样，作为迁移前历史。

2026-12-03 在 `db3750c` 代码基线上用 `.\.venv\Scripts\python.exe -m pytest -q --ignore=.pytest_cache -p no:cacheprovider --basetemp=<新建临时目录>` 复跑完整离线回归：**319 passed in 15.63s**。同上，未连接 ART、AD9910、RTMQ 或 DAC，不产生新的硬件验收结论。

### 已提交：新增反馈自动跳过已有 ID

2026-10-05 工作树修改：反馈面板生成新增 `wN` 时跳过状态快照和卡片中已占用的编号，修复加载配置后计数器从零开始导致重复 ID、确认后没有新增卡片的问题。保留递增计数器，连续新增不依赖状态刷新。

新增 [反馈面板回归](../../tests/test_feedback_panel.py) 覆盖用户编号 `0,2,6,7,8,9,12,13,1,3,4,5`、加载后计数器为零/六、连续占用编号及空列表；通过实际 UI 新增命令与 FeedbackCommandWorker/Manager 验证新增成功。专项 **4 passed**；完整离线回归 **221 passed in 7.47s**，使用上述项目解释器及专用临时目录命令。未连接硬件。该修复现已提交为 `ccbe2a5`，包含在上方功能基线中。

### 比值测量与 DAC 读取回退

v0.9.2 新增 Ratio 规格、测量面板比值行、同帧标量相除及源 tag 配置持久化；无效源或近零分母通过 `invalid_reasons` 让对应 worker 暂停并显示原因。v0.9.3 在 `b_voltage` 为空时解析 DAC 的串口回显，保留原有电压限幅与发送方式。新增比值测量、面板和 DAC 解析回归随完整离线测试通过；没有新增硬件观察。具体契约见反馈和 EventBus 规范。

## 当前实现

| 范围 | 当前实现 |
| --- | --- |
| 数据面 | `RawFrame` → `frame.raw` → `MeasurementProcessor` → `frame.fitted` → UI / 反馈 |
| 控制面 | `config.change`、`measurement.specs.changed`、`measurement.remove`、`feedback.worker.command` 分别由 runtime worker 消费 |
| 状态面 | `device.status` 和 `measurement.status` 约束输出，UIBridge 转发设备、测量与反馈状态及 `config.result`、`measurement.result`，`runtime.metrics` 周期聚合发布 |
| 采集 | DeviceManager 统一会话和配置版本，ART 默认 CONTINUOUS + TriggerDetector 软件触发帧化，保留 FINITE 模式 |
| 恢复 | 硬件失败记录日志，设备线程自动重连一次；再次失败停止恢复并提示人工处理，无模拟回退或自动重启。恢复后真实输出需手动放行 |
| 测量 | 时间窗内 Vpp、Vmax、Vmin、Mean；两个标量的同帧 Ratio |
| 反馈 | 共享订阅、独立单槽消费、独立 PidController、暂停仍刷新有效读数、无效输入自动暂停、误差保护、趋势自动暂停、发送失败冷却 |
| 目标 | AD9910、RTMQ、DAC 发送器；DAC B 通道 0–5 V，支持负增益/负 scale |
| UI | 波形、测量、MiniChart、反馈卡片和参数面板；本地交互用 Qt signals |

## 证据边界与现存差异

迁移前文档记载 AD9910 端到端实测、CONTINUOUS 真机 6 小时长跑和 mock 内存修复后 2 小时长跑。本轮未复测，且未找到随文档保存的原始日志；这些结论保留为 [历史陈述](../archive/baseline/2026-10-05_TODO.md)，不由今天的离线测试刷新。

RTMQ 的远端 `set_sideband` 接口与真实服务兼容性、DAC 设备闭环效果仍需要端到端证据；sender 单元测试不能证明物理输出。

当前实现的边界如下。

- 应用回执确认驱动已启动采集。切换会中断采集，没有帧边界原子切换、硬件参数读回或首帧有效性保证。通讯测试单独等待新帧。
- 连续软件触发等待期间可能仍有采样块。有限模式等待外部触发时，正常返回的 DONE 等待无法区分未触发与硬件丢失触发。驱动原生调用若长期不返回，退出只能有界等待。
- 测量命令按完整快照投递，中间快照可能被替代。结果广播与最新状态的队列均有界。逐请求终态只在进程内有效，不提供崩溃重放。
- 连接池 `min_size` / `idle_timeout` 只有配置定义，没有保底连接/空闲回收实现。

详见 [活跃待办](../status/ACTIVE_TODO.md)。架构见 [ARCHITECTURE](../project/ARCHITECTURE.md)，接口见 [EventBus](../specs/EVENTBUS_SPEC.md) 与 [反馈](../specs/FEEDBACK_SPEC.md)。
