---
kind: reference
status: active
scope: verification.regression-responsibilities
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-24"
applies_to: codex/vue Qt removal, web/runtime/feedback/restore and first-version history/read-only replay tests, offline evidence only
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 回归测试职责与合并依据

每个测试场景必须能说明：触发条件、可能发生的错误、可观察结果，以及相对于保留场景的独有覆盖。不能仅凭名称相近或命中同一代码行判断重复。当前执行结果只在 [NOW](../current/NOW.md) 维护。

## 测试目的与本项目落点

行为测试原则统一见 [AGENTS](../../AGENTS.md)。下列六类是设计目的，不是新增六套执行入口；当前 `TEST_GROUPS` 是选测分类唯一来源，同一场景可同时保护多个目的，但不因此复制。

| 目的 | 本项目判据/代表范围 | 不应固化的细节 |
| --- | --- | --- |
| 核心逻辑 | PID、Mean/Ratio、触发与显示抽取，使用独立手工算例/参考值 | 用待测函数反算期望，复制一份生产算法 |
| 接口契约 | Control 回执、EventBus 载荷、真实 HTTP/WS 请求边界与回执、真实 sender/RPyC 协议 | 私有字段布局、无契约意义的调用顺序 |
| 代表性端到端 | 真实 `ScopeApplication` + HTTP/WS 走配置→模拟采集→Mean 编辑→保存→重启回读→显式应用；ART 验收 CLI | 为每个控件重复同一流程、只接前端专用假后端 |
| 抽象能力 | 仅有实际扩展接口变更时，加入一个新的模拟测量项/目标验证能力 | 为迁移凭空创建配方框架或穷举已有功能 |
| 风险恢复 | 一次恢复、超时/断连、旧代次/旧版本、客户端取消、缺失数据、资源释放失败 | 无法从支持路径到达的内部拼造矛盾冒充生产故障 |
| 性能回归 | 同负载下的有效结果数、端到端耗时、CPU/内存和设备重建次数 | 只看测试数/覆盖率或降低有效结果数换速度 |

每个新增场景先写清触发、错误、可观察结果和相对现有场景的独有覆盖，再决定文件/节点。故障用例需确认实际进入故障窗口；独立判据不能调用待验证逻辑。替身来自真实驱动/服务契约，但不能把离线通过解释为实物验收。

## Qt 删除与有效行为去向

V5 已删除 `scope/ui/**`、PyQt6/pyqtgraph/qasync 依赖、Qt 启动入口和绑定实现的控件测试。删除前逐项核对有效行为；下表是删除与承接对照。第二阶段已承接现有界面行为（含旧反馈表单输入范围与 Ratio 非 DAC 链路提示，见 `phase2` 组与浏览器 smoke）；仍未关闭的实机/验收差异只登记在 [ACTIVE_TODO](../status/ACTIVE_TODO.md)，不用 skip 或降低要求制造完整通过印象。

| 删除的 Qt 测试/实现 | 原有效行为 | 当前承接位置或缺口 |
| --- | --- | --- |
| `test_channel_panel.py`、`ChannelPanel` | 通道开关/量程草稿恢复、跳过非法通道索引 | 界面控件删除；后端 `DeviceSettings.validated` 通道/量程校验与旧 `channels` 字段读写由 `test_device_manager`、`test_config_manager` 保留；Vue 通道编辑在 `frontend/`，由构建与浏览器流程核对（非本文件离线测试） |
| `test_measurement_panel.py`、`MeasurementPanel` | Ratio 定义/配置往返、候选与显示 | 核心 Ratio 计算/无效暂停保留在 `test_ratio_measurement`；Mean 编辑经真实 Web/Control 由 `test_web`、`e2e/test_web_flow` 覆盖；第二阶段 Vue 提供完整标量/Ratio/窗口/趋势（浏览器 smoke 与构建核对），后端版本/无效保护仍由 `test_measurement_control`、`test_ratio_measurement` 覆盖 |
| `test_feedback_panel.py`、`FeedbackPanel` | `wN` 自动跳过占用编号、远程版本冲突提示、暂停原因显示 | 反馈核心、回执、目标/暂停/恢复/保护保留在 `test_feedback_*`；第二阶段 Web 反馈路由、版本约束、超时/取消与恢复安全由 `test_phase2_web`、`test_phase2_restore` 覆盖；Vue `wN` 分配、编辑/确认/人工放行交互由浏览器 smoke 覆盖 |
| `test_device_config_ui.py`、`MainWindow` 装配 | 无帧状态/回执更新、草稿与生效分离、配置应用、旧帧/旧版本清理、保存 | 无帧状态与回执在 `test_web::test_state_and_receipts_update_without_frames`；apply/completion/版本配对在 `test_web`；旧帧/旧版本过滤与 WS 在 `test_web`；保存/回读/旧字段在 `test_config_manager`、`test_web`；启动/停止在 `test_application`；第二阶段设备 test/retry 与反馈/恢复 UI 编排由 `test_phase2_web`、`test_phase2_restore` 与浏览器 smoke 覆盖 |
| `e2e/test_scope_flow.py` | 真实应用闭环、反馈恢复/取消顺序、Qt 模态流程、设备换代 | 第一阶段无 Qt 闭环由 `e2e/test_web_flow.py` 承接（模拟配置→波形/测量→Mean 编辑→保存→重启回读→显式应用）；第二阶段启动/显式恢复顺序与取消由 `test_phase2_restore` 承接；真实目标物理闭环与 RT 交互仍待第三阶段现场验收 |
| `UIBridge` 平台超限提醒测试 | 已消费超限帧不被后到正常帧覆盖、非模态提醒 | 后端诊断值进入 `frame.fitted.plateau_quality`、日志落盘与超限仍反馈由 `test_plateau_measurement` 保留；WebSocket 测量消息携带 `plateau_quality`；第二阶段 Vue 非模态提醒与 30 秒同 tag 去重（反馈继续、不清测量值）由浏览器 smoke 验证 |
| `test_feedback_safety.py` 中 `ScopeApp`/Qt 片段 | 真实核心上的输出撤销/无模拟输出、真实 sender 写前保护 | 改用 `ScopeApplication` + 真实 EventBus/Manager/Worker fixture；mock 首次 apply 只启动模拟器，`test/retry` 仍拒绝；默认应用不自动恢复反馈、不创建 sender/探测目标；`test_web`/`e2e/test_web_flow` 验证显式 mock 输出许可始终为假；恢复真实目标保持暂停由 `test_phase2_restore` 验证 |
| `test_feedback_rpyc_server.py` 中 `ScopeApp`/Qt 片段 | RPyC 默认开启、隔离配置、远程设定值同步、保存参数 | 改用 `ScopeApplication` 真实生命周期；无帧时后台 `feedback_status` 锁存与远程设定值由 `test_application_lifecycle_keeps_rpyc_setpoint_and_backend_status_without_frames` 覆盖；配置保存改由 `test_config_manager`/`test_web` 验证；不再用已删除的 `ConfigManager.save_to_file(main_window)` |
| `tests/e2e/conftest.py`、`scope/main.py`、根 `main.py` | 离屏 Qt、DLL 目录注入、QApplication 事件循环 | 运行器不再设置 `QT_QPA_PLATFORM`；`main.py` 仅转发 `scope.main`；`scope.main.main(argv)` 只接受回环监听并启动同一 `ScopeApplication`+Web 应用，无 Qt 导入由 `test_application::test_application_imports_without_qt` 验证 |

## 功能分类与定向入口

主分类由 [离线运行器 TEST_GROUPS](../../scripts/run_offline_tests.py) 维护，每个测试文件只归入一个主分类；用例可以覆盖相邻模块。新增测试文件必须登记分类，tooling 组验证分类无遗漏、无重复、无已删除的 `ui`/`e2e-ui` 组。

| 分类 | 功能/文件 | 常见修改后的补充边界 |
| --- | --- | --- |
| foundation | RawFrame、模拟器与 EventBus（test_phase0、test_event_bus） | 消息/队列变化补 measurement_control 或反馈命令的具体节点 |
| hardware | 触发检测、ArtDevice、DeviceManager（含显式 mock apply/ART 不构造约束） | 生命周期/恢复变化补 feedback-safety；首次 apply/停止变化补 application 与 e2e-web |
| measurement | 测量命令、比值、平台诊断（test_measurement_control、test_ratio_measurement、test_plateau_measurement） | 规格/有效性变化补 web/application；Mean 时间窗补 e2e-web |
| pid | PID 数学、窗口、限幅 | 参数保护变化补 feedback_worker / feedback_setpoint 对应节点 |
| feedback | Worker、Manager、命令、设定值 | 异步/撤销变化补 feedback-safety；远程入口变化补 remote |
| feedback-safety | 独立消费、并发隔离与真实输出许可 | 按具体 sender 与撤销原因选参数化节点，不默认跑全部组 |
| remote | RPyC 服务、连接池、回环协议；独立 AtomPilot 替身（test_power_monitor_sim） | 池变化补受影响 sender；设定值/生命周期变化补 feedback_setpoint、application；仅改独立替身时选该文件，不扩大到实机运行时 |
| outputs | AD9910、DAC、RTMQ 协议适配 | 优先单个 sender 文件；写许可变化补相应安全节点 |
| config | 配置数据层：默认/用户文件、旧字段、反馈段回退、显式 []、未知字段、原子保存（test_config_manager） | 保存/回读/损坏场景补 web；草稿不自动应用补 e2e-web |
| application | 无 Qt `ScopeApplication`：普通启动不自动应用、30 路演示启动与临时配置隔离、显式 mock apply 真实帧/测量、空列表清空、首次非 mock 只走 ART、CLI 回环约束、退出幂等与线程（test_application） | 运行时生命周期变化优先此文件；接口契约补 web/e2e-web |
| web | Web 契约与显示抽取：只读初始、鉴权/Origin、输入边界、Control 回执、超时/取消、配置 HTTP、WS 初始/状态/波形/测量/过滤、慢连接（test_web、test_display_decimation） | HTTP/WS 或配置语义变化运行对应节点；独立显示抽取算例调 test_display_decimation |
| phase2 | 第二阶段后端契约与恢复安全：设备 test/retry、反馈 GET/add/update_pid/update_target/pause/resume/remove/batch、回执/超时/取消/503/鉴权、启动/显式恢复顺序、取消竞争、真实目标暂停（test_phase2_web、test_phase2_restore） | 设备/反馈路由、版本约束、恢复编排与取消变化优先此组；`tests/phase2_support.py` 是共享夹具，不单独收集 |
| history | 长期测量记录与独立只读回放：配置/记录核心、SQLite 月库/定义/缺口/反馈与设备事件、只读查询/加权合并/CSV、运行时集成与独立验收（test_history_recorder、test_history_viewer、test_history_integration、test_history_e2e） | 记录器/存储/查询或回放入口变化优先此组；相邻运行时变化按需补 `application`/`web`/`config`/`tooling`；不写真实用户目录/现场历史库，不连 ART |
| tooling | 离线拦截、分类完整性、范围选择与线程审计（test_offline_tests） | 运行器/分类/线程清单改动定向执行此组，`--list` 可只读检查 |
| e2e-web | 真实 `ScopeApplication`+真实 HTTP/WS：模拟配置→波形/测量→Mean 编辑→保存→重启回读→显式应用（e2e/test_web_flow） | 按流程节点或整个文件；真实 Edge UI 闭环另由 `frontend/scripts/smoke.mjs` 验证，不等同于实机验收 |
| e2e-art | ART 验收 CLI、替身驱动与报告复核（e2e/test_art_acceptance） | 按预检、采集、报告或清理节点选择；不能替代实机验收 |

```powershell
# 只列分类，不执行测试
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --list
# 定向模块；--group 可以重复，但不能借此变相全量
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group measurement
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group application
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group phase2
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group history
# 定向文件或节点（保留离线审计、临时目录与线程检查）
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_dac_sender.py
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_pid_controller.py::test_pid_step_basic
```

运行器无范围参数时直接报错，不再默认执行完整套件。多个组/重复文件会去重；更细的范围使用 pytest 节点。`--e2e` 对应 e2e-web + e2e-art，不等于项目全量，也不应成为每次修改的默认步骤。运行器设置独立 pytest 临时目录、asyncio 调试、`RuntimeWarning` 升级为错误、artdaq 导入与非回环 socket 审计，并检查 `scope-device`、`art-acquire`、`art-reconnect`、`sim-trigger`、`measurement-processor`、`async-worker`、`feedback-rpyc`、`history-recorder`、`history-writer` 退出后不再存活。测试进程和夹具不得依赖 Qt。

## 验证分级与最小充分范围

`TEST_GROUPS` 提供「分类组 / 文件 / 节点」三级入口，本节按**改动性质**规定该用哪一级。目标是**最小充分范围**：能发现本次改动可能造成的故障即可，不追求跑得多。各级的近期耗时只在 [NOW](../current/NOW.md) 维护，不在本表复制第二份数字（2026-12-24 本机参照：单节点 1–2 s；9 个受影响节点 4.8 s；`tests/test_history_e2e.py` 文件级 15 s；`history` 组 32 s；`application` 组 4 s；`tooling` 组 0.3 s；纯文档校验 < 5 s）。

| 级别 | 改动性质 | 验证范围 | 典型命令 |
| --- | --- | --- | --- |
| L0 文档 | 只改 Markdown/说明 | 文档治理校验 + `git diff --check` | `scripts/validate_doc_governance.ps1` |
| L1 节点 | 单条用例、单个断言、单处提示文案或输入边界 | 该 pytest 节点 | `... tests/x.py::test_y` |
| L2 文件 | 某测试文件内的共享夹具、辅助函数或多个用例 | 该文件；夹具影响面小于文件时按节点列举 | `... tests/x.py` |
| L3 分类组 | 该分类内的生产实现（如 `scope/history/**`、`scope/io/feedback_*`） | 该 `--group` | `... --group history` |
| L4 相邻边界 | 共享基础或跨模块（`EventBus`、`ScopeApplication`、Control 层、`scope/web.py` 边界、`DeviceManager`） | 主组 + 上表列出的相邻组/节点 | `... --group application tests/test_web.py::test_x` |
| L5 全量 | 完成 L4 后仍有未覆盖的连接关系/时序风险 | `--full` + `--e2e`，须按「全量回归授权」取得用户授权 | `... --full` |

选择规则：

- **改测试代码本身不需要整组复跑**：受影响节点通过即达到本次验证目标；只有改动改变了共享夹具或共享辅助的行为时，才按影响面扩大范围。
- **改共享夹具按影响面选，不按文件或分类选**：例如 `tests/test_history_e2e.py` 的 `running_history_app` 只被 9 个 app 层用例使用，改它时验证这 9 个节点（4.8 s）即可，不需要同组其余 177 个用例（整组 32 s）。运行器已支持节点列举，足以表达这种范围。
- **改生产代码先按该分类，再补相邻边界**；只有该分类覆盖不到的连接关系才升到 L4/L5。
- **不用级别高低代替判断**：既不用“整组绿了”掩盖受影响节点未验证，也不用低级别省掉真实风险；每次交付要能一句话讲清「改了什么 → 为什么选这一级」。
- 前一轮的授权与级别不沿用：级别按本次改动重新判定。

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
- 单元测试负责计算或局部契约；集成测试负责真实总线、队列、线程与回执；端到端负责实际应用启动、真实 HTTP/WebSocket 与采集/测量链路。后两者只有新增连接关系或时序故障时才独立保留。
- 不测试任意源码形状（例如禁止 return、禁止某私有属性名）。测试实际输入、输出、状态和副作用。
- 不在测试里复制生产分支再断言复制品。调用真实入口，只替换硬件、远端、文件路径或用于控制时序的依赖。
- 异常测试必须实际注入异常，并观察隔离、回执或后续可用性。只执行正常值而声称覆盖异常应删除。
- 对状态积累使用同一对象；用事件确认进入目标阶段。取消、恢复、重启不能仅依靠 sleep 后“不抛异常”。
- 超时/取消测试必须真实进入等待窗口，并断言核心 `Future` 未被取消、命令随后仍完成；WS 过期过滤需注入不匹配代次/版本的载荷，不能只测正常流。
- 限幅要断言正确的饱和值和符号，避免恒定零也通过。序列化既核对持久化格式，也验证恢复，避免往返双方一起写错仍通过。
- 明确属于公开默认行为与兼容性的默认值测试可保留；私有配置赋值检查应优先合并到实际行为场景。
- 浏览器/Vue 交互测试不等同于 Python 离线测试；前端构建、类型检查由 `frontend/package.json` 脚本验证，真实浏览器隔离 mock 闭环由 `frontend/README.md` 的 `npm run smoke` 验证（第二阶段覆盖设备 test/retry/故障、完整测量/趋势/平台告警、反馈 CRUD/目标暂停/人工确认 resume 与配置恢复），不能由 TestClient 结果冒充。
- `npm run test:observations` 用合成时间和已知数值检查真实的前端聚合与电压探针模块，覆盖断档、目标变化、短窗样本不足、跨 8 小时裁剪、不等距采样与空读数。
- 构建后 `npm run test:desktop` 在系统 Edge/Chrome 内拦截页面请求，注入 30 路、8 小时合成数据，检查四种桌面尺寸下双页与工具页的布局、测量和任务的双向定位、多订阅、Ratio 来源、换版清理、跨页草稿、未知状态下的放行确认撤销与趋势叠加。写操作和服务回执由隔离模拟服务的浏览器冒烟验证。它验证的是页面布局与显示逻辑，不启动 Python 或推断实机性能。
- `npm run smoke` 用项目 Python 的离线守卫和隔离的 `--mock --no-rpyc` 服务验证浏览器到核心的读写。PID 与目标合并编辑覆盖刷新时检测到并发写、目标实际被拒绝及核心已处理但浏览器收到超时，分别核对请求次数、两处回执、旧表单锁定与显式重读。
- `npm run test:history`（`frontend/scripts/history.mjs`）用合成只读 API + 系统 Edge/Chrome 验证独立回放页：空历史/多图/跨月/目标/6 类缺口/缩放/游标/定义/选区/CSV+413/错误态/主题，并审计只发出 GET `/api/history/*`、无实时接口/WS/写请求。`node frontend/scripts/history-e2e.mjs --dist frontend/dist` 用真实只读 viewer 子进程、独立跨月 SQLite 夹具与真实构建在 Edge 中验证真实数据、选区独立对账、CSV、只读库字节/mtime/条目不变与无实时请求。两者都不等同于实机或长期性能验收。

## 当前模块的独有职责

当前共 33 个测试模块（31 个主模块 + 2 个 e2e），分布在 16 个主分类；下表列出全部模块的保留理由。`tests/conftest.py`、`tests/e2e/conftest.py`（ART 验收 Task 替身夹具）与 `tests/phase2_support.py`（第二阶段共享夹具）均不归入测试模块数。历史清理记录见文末附录。

| 模块 | 应发现的独有故障；保留/调整理由 |
| --- | --- |
| test_phase0.py | RawFrame 维度/采样率、时间轴；规格约束；快照查询；模拟数据形状、幅度、循环和故障注入；逐会话回调与线程回收 |
| test_trigger_detector.py | 上升/下降沿、帧内锁定、跨块拼接、多帧和非法参数；reset 后使用新内容证明旧半帧不混入 |
| test_art_device.py | 驱动调用参数、实际读取/帧元数据、有限/连续模式、rearm、错误传播、释放失败与断流；不直接依赖 UI |
| test_device_manager.py | 生命周期归属、一次恢复、首帧确认、旧回调、回滚、时效、退出、日志、手动重试与设备线程执行；显式 mock 首次/后续 apply 只启动 simulator 且 `art_factory` 从未调用，test/retry 仍拒绝 |
| test_event_bus.py | 独立消费、退订不影响旁听者、未知对象、非阻塞入队结果；退订与统计、队列容量合并观察 |
| test_measurement_control.py | 双 topic 顺序、溢出回执、关闭/取消、非法完整快照、tag 版本依赖和计算中换规格；旧 worker 文件的应用/跳过指标断言 |
| test_ratio_measurement.py | 引用约束、缺源、小分母、负分母、NaN、同帧源池、无效原因及暂停/恢复；同一处理器跨帧交换数值；告警节流与到期重新告警 |
| test_plateau_measurement.py | 同窗原始切片、输入无效、容差、超限仍反馈、警告帧身份、配置往返与后台日志释放；Qt 弹窗/窗口定位交互随 UI 删除，第二阶段 Vue 非模态提醒与 30 秒同 tag 去重由浏览器 smoke 覆盖 |
| test_pid_controller.py | P/I/D、积分窗口、积分限幅、输出限幅、死区、重置和指标；限幅双向精确验证，避免恒定零假通过 |
| test_feedback_worker.py | 直接公开入口、状态转换、PID 历史、sender 选择与参数、序列化、发送冷却、重叠调用、误差和趋势保护；生命周期和往返断言并入现有行为 |
| test_feedback_manager.py | 任务注册/重复/删除、批量替换、列表/计数、目标路由和独立分发；重复 start、stop、restart 合并验证订阅不累积；夹具退出清理 manager |
| test_feedback_command_worker.py | 动作路由、旧命令、实际执行队列回执、批次原子性、过期编辑与测量版本；不能由 manager 的直接 API 测试替代 |
| test_feedback_setpoint.py | 设定值局部更新、保护参数不变、旧发送完成、队列排序、请求回执和编辑冲突；独立于 PID 数学与网络认证 |
| test_feedback_isolation.py | 慢目标、每 worker 邮箱、同设备串行、淘汰帧中的无效原因、在途回收、单 worker 异常和十通道并发；保留事件控制的时序覆盖 |
| test_feedback_safety.py | 真实 sender 的建连/远端读取/写入期间撤销、模拟隔离、代次/来源/时效/测量版本与手动放行；改用 `ScopeApplication` 真实核心 fixture，不依赖 Qt；mock apply 新语义与默认应用不自动恢复反馈/不建 sender |
| test_feedback_rpyc_server.py | 真实回环协议、服务暴露范围、非法值与拒绝审计、超时非取消、并发、明文非回环监听/退出；`ScopeApplication` 生命周期、无帧后台状态与远程设定值 |
| test_ad9910_sender.py | 远端方法/参数、频率和幅度映射、限幅、业务拒绝与连接归还、Worker 冷却；连接池登记并入现有场景 |
| test_dac_sender.py | 远端电压读取、read→scale→clamp→write、set_ab/set_b、响应格式/单位/优先级及失败不写；映射默认范围并入现有场景 |
| test_rtmq_sender.py | set_sideband 的目标编号、通道和正负增量及异常；池登记并入初始化，保留协议适配差异 |
| test_rpyc_pool.py | 实际容量、复用、死连接、归还、关闭、锁外 ping、真实回环建连和取消安全；事件保证取消发生在建连期间 |
| test_config_manager.py | 旧/默认配置数据方法；`SettingsStore` 用户优先/默认回退、缺失 `feedback_workers` 回退、显式 `[]` 保留、未知字段与旧字段保留、原子保存/备份、验证失败与写失败不损坏旧文件、损坏文件显式报错 |
| test_application.py | 无 Qt 导入/`scope.ui` 不存在；普通启动不自动应用/采集/输出，演示启动验证 30 个任务逐帧计算、保存隔离、缺少 `--mock` 时拒绝、恢复冲突和采集失败后退出；显式 mock apply 经真实 ConfigWorker/DeviceManager/MeasurementProcessor 出帧与读数；完整测量/空列表清空；非 mock 首次 apply 仅走隔离 ART 替身、不构造模拟器；stop 幂等、线程退出、退出后命令拒绝；CLI 默认值/回环限制 |
| test_web.py | 真实 `ScopeApplication`+Starlette TestClient：初始只读状态/配置；写请求 cookie+token+同源/无 Origin 本地；畸形 JSON/NaN/超限/未知字段 400/413；apply/measurements 走真实 Control completion；无帧状态/回执；设备与测量超时 504 且核心 Future 未取消仍完成；ASGITransport 客户端取消不取消核心；配置 HTTP 保存/回读/错误不损坏旧文件；WS 握手鉴权、越界参数 error+1008、初始 state/状态推送/波形/测量、旧代次/旧测量版本过滤、慢读连接不阻塞核心且退订清理 |
| test_phase2_web.py | 真实 `ScopeApplication(mock)`+TestClient：设备 test 经 ConfigControl 且 mock 不伪报成功；test/retry 非法 body/鉴权前置拒绝；retry 用最后生效配置不读草稿；test/retry 超时 unknown 且核心 Future 未取消；GET /api/feedback 完整编辑数据与 add；重复/非法任务不修改；update_pid 旧 `pid_revision`/非法值拒绝；update_target 暂停待人工恢复、`target=null` 移除、旧版本拒绝；pause/resume/remove 与 resume 不绕过核心许可；反馈写路由鉴权/同源/严格 body；batch 原子与 `expected_measurement_revision` 执行期校验；超时 unknown 且核心仍完成；退出 503 保留请求身份；队列满 503 且不执行 |
| test_phase2_restore.py | 真实 `ScopeApplication(mock)`+临时 `SettingsStore`：默认不自动恢复/不启动设备；启动恢复无帧完成测量→反馈、真实目标暂停且不创建 sender；无目标可运行、显式 `[]`/缺失不造假；测量无效/反馈批次无效/配置损坏的失败终态与原任务保留；显式恢复只恢复测量+反馈、不应用设备、不写文件；HTTP 超时未知不投递反馈；新恢复/手动反馈取消未投递旧批次；已投递批次不撤回且手动操作按序；测量变更使批次执行期拒绝；并发读取 state/feedback 不依赖帧 |
| test_history_recorder.py | 记录核心：`history` 配置默认/懒加载/非法值/不触碰 home 与默认配置无机器目录；`EventBus.subscribe(maxsize=)` 只覆盖单订阅、`MeasurementStatus.specs` 默认值与处理器同锁快照；独立参考核对区间均值/总体标准差/极值时间与非有限值/平台质量；Ratio、无订阅、多 Worker 共用、暂停仍记录一次；无关 tag 改版不拆区间、定义切换区间内切分、删除重建/Ratio 来源变化、同月重启同版本号归属；无帧反馈/设备事件；模拟来源不记录；队列丢弃/序号缺口/未知定义/采集中断/时钟跳变缺口与分段；跨月拆分与月初种子；写失败重试/未保存范围/恢复、队列溢出丢失、退出封存尾段与线程回收、停止超时有界、禁用与非法目录不建数据、状态 JSON 安全、50 路短时合成负载；schema/月界/ISO 辅助函数 |
| test_history_viewer.py | 只读查询与 HTTP 契约：缺失/空/非历史目录与不可写目录、从不建目录/不建 WAL/不改库字节与 mtime；跨月 `meta`/`items`/`series`/`summary`/`export.csv`；定义按 `session_id` 作用域与有效区间、跨月种子去重/会话合并；未知 tags、顺序/去重/空选择；独立参考核对加权合并与断线边界（版本/会话/分段/gap/无效/不连续/预算、诚实超预算不跨段）、gaps/feedback/device_events 裁剪与跨月合并、相邻同状态合并且保留观察时间；summary 原始行精确/无有效样本 null；CSV 原始行/固定表头/元数据/413；参数/未知/重复/时间/范围错误码、方法/静态资源/未知路径、缺失 `history.html`、损坏/不兼容库、路径为文件；导入隔离与不启动记录线程；CLI 目录解析/非回环/端口 0/坏配置失败；时间与聚合辅助函数 |
| test_history_integration.py | `ScopeApplication`/`scope.main`/Web 集成：显式 `history_config`（对象/完整文档）记录并暴露 `authoritative_state`/`GET /api/state.history`；未配置/禁用/非法配置只禁用记录不阻塞实时；`--mock` 不建目录/库/记录器；`scope.main` 默认开启写入配置的临时目录、mock 忽略开启配置零写入、禁用/非法配置不阻塞服务；`build_state_dto` 的 `history` 为加性字段并容忍缺失/畸形状态；退出后记录/写盘线程回收 |
| test_history_e2e.py | 独立验收（不复制生产聚合）：真实 `ScopeApplication(mock=False)`+EventBus+记录器/写线程/SQLite+只读查看器端到端；独立参考算例核对均值/总体方差/极值时间/质量与加权合并；配置默认/校验、`SettingsStore` history、未配置默认禁用；定义切换/无关 tag、删除重建/Ratio、同月重启；无订阅/Ratio/多 Worker 共用/暂停；无帧反馈与提交；设备故障恢复分段；序号/队列/未知定义/时钟跳变缺口与不重填；跨月真实写入查询；写失败隔离与恢复、慢写有界丢旧不阻塞实时、退出超时可见与线程有界、非有限值不落库；查看器跨月/合并/断线/CSV/只读/错误/导入隔离；记录器运行中查看器读已提交数据、后续提交刷新可见（无需停止/强制 flush）；`scripts/history_benchmark.py` 可选短时负载只报告相对开销，非长期性能验收 |
| test_display_decimation.py | `decimate_extrema` 独立手工尖峰/全局极值保留与位置顺序、非有限 None 不补零、长度硬上限、短输入全量、空/非正预算、numpy 输入与不改写输入；不调用生产函数生成期望 |
| test_offline_tests.py | 各 Python 审计事件阻止驱动及外网、保留回环；分类无遗漏/无重复、旧 ui 组移除、新分组选择（含 `phase2`/`history` 映射）、线程审计包含新服务线程（含 `history-recorder`/`history-writer`）、全量/定向互斥与 `--e2e` 映射 |
| e2e/test_web_flow.py | 真实 `ScopeApplication`+真实 HTTP/WS：模拟配置→原始帧/拟合读数独立参考→WS 波形/测量→Mean 时间窗编辑生效（与全帧参考区分）→保存临时用户草稿（未知字段/旧格式）→停止→新实例读取草稿不自动应用→显式应用/帧→显式提交草稿 Mean 得到匹配读数；配置/日志均在临时目录，无真实 ART/反馈输出 |
| e2e/test_art_acceptance.py | CLI 参数/两模式预检、真实 ArtDevice+替身 Task、配置→帧→测量→报告、存储失败/中断/退出与报告复核；不等同于单独测驱动或 JSON 格式，也不等同于实机验收 |

## 执行与证据边界

遵循 [环境指南](ENVIRONMENT.md) 使用项目解释器。第二阶段与首版长期历史的实际定向范围与结果记录在 [NOW](../current/NOW.md)；本次未运行 `--full`、裸 pytest/全部测试，也未连接真实 ART/输出目标。经授权的 `--full` 完整套件包含 e2e；`--e2e` 是单独隔离复核，不是额外的不同覆盖。历史清理任务曾按当时用户要求执行两者，后续任务不据此默认重跑。

这些结论来自静态职责核对、离线 TestClient/模拟器与替身驱动验证，不是形式化覆盖证明，也没有以行覆盖率或变异测试分数证明所有潜在故障都已覆盖。TestClient 不是真实浏览器流程；第二阶段浏览器 smoke 仍只使用隔离 mock 后端与浏览器侧注入/受控状态，不等同于实机。替身 Task、假 sender 与回环服务均不能代替物理采集和真实输出验收。

长期测量记录与独立回放沿用同一证据边界：`history` 组只使用临时目录、注入时钟/随机来源与合成样本，不连接真实 ART/反馈目标、不写 `~/.digital_scope` 或现场历史库；独立验收的数值参考在测试内独立实现，不复制生产聚合代码。记录写失败/慢盘/队列溢出/退出超时由故障注入或小上限配置触发；30/50 路合成负载只说明短时行为和相对开销，不等于连续 8 小时/30 天稳定性或磁盘性能验收。回放前端由 `frontend/scripts/history.mjs` 以真实无头浏览器和合成 API 验证（空/错误/多图/缩放/游标/选区/定义/CSV/断线与“不请求实时接口”），并由 `frontend/scripts/history-e2e.mjs` 以真实只读 viewer 子进程、独立跨月 SQLite 夹具与真实构建在真实浏览器中验证真实数据、选区独立对账、CSV 与只读库不变；两者仍不替代真实记录器长期写入的现场观察。实机长跑、真实磁盘故障/断电、容量增长与发布交付仍登记在 [ACTIVE_TODO](../status/ACTIVE_TODO.md)，由后续获准验证关闭。

## 附录：迁移前 2026-12-21 合并记录（历史，非当前测试清单）

以下内容保留迁移前 Qt 时代的测试清理记录，用于追溯被合并/删除的实现绑定测试；其中文件、数量和“本轮”均指当时，不表示当前清单或本次验证结果。

> 本轮检查原有 29 个测试模块的 457 个测试函数及其参数化场景；合并后为 28 个模块、404 个函数。模块数变化来自移除重复的 MeasurementConfigWorker 文件，以及将 ChannelPanel 源码测试改名为行为测试。函数数与 pytest 收集的参数化用例数不是同一指标。

| 模块 | 当时的独有故障/决定 |
| --- | --- |
| test_phase0.py | RawFrame 维度/采样率、时间轴；规格约束；快照查询；模拟数据形状、幅度、循环和故障注入；将模拟启停合并为逐会话回调与线程回收行为 |
| test_trigger_detector.py | 上升/下降沿、帧内锁定、跨块拼接、多帧和非法参数；reset 后使用新内容证明旧半帧不混入 |
| test_art_device.py | 驱动调用参数、实际读取/帧元数据、有限/连续模式、rearm、错误传播、释放失败与断流；移除重复 smoke/reset 和私有属性名限制，保留真实失败次数与副作用断言 |
| test_device_manager.py | 生命周期归属、一次恢复、首帧确认、旧回调、回滚、时效、退出、日志、手动重试与设备线程执行；故障位置和会话不同，保留 |
| test_event_bus.py | 独立消费、退订不影响旁听者、未知对象、非阻塞入队结果；退订与统计、队列容量合并观察 |
| test_measurement_control.py | 双 topic 顺序、溢出回执、关闭/取消、非法完整快照、tag 版本依赖和计算中换规格；接收旧 worker 文件的应用/跳过指标断言 |
| test_ratio_measurement.py | 引用约束、缺源、小分母、负分母、NaN、同帧源池、无效原因及暂停/恢复；同一处理器跨帧交换数值；同一处理器验证告警节流与到期重新告警 |
| test_plateau_measurement.py | 同窗原始切片、输入无效、容差、超限仍反馈、警告帧身份、交互锁定、定位、配置往返与日志释放；并非普通 Mean 或 Ratio 的重复 |
| test_pid_controller.py | P/I/D、积分窗口、积分限幅、输出限幅、死区、重置和指标；限幅双向精确验证，避免恒定零假通过 |
| test_feedback_worker.py | 直接公开入口、状态转换、PID 历史、sender 选择与参数、序列化、发送冷却、重叠调用、误差和趋势保护；删除假异常测试，生命周期和往返断言并入现有行为 |
| test_feedback_manager.py | 任务注册/重复/删除、批量替换、列表/计数、目标路由和独立分发；重复 start、stop、restart 合并验证订阅不累积；夹具退出清理 manager |
| test_feedback_command_worker.py | 动作路由、旧命令、实际执行队列回执、批次原子性、过期编辑与测量版本；不能由 manager 的直接 API 测试替代 |
| test_feedback_setpoint.py | 设定值局部更新、保护参数不变、旧发送完成、队列排序、请求回执和编辑冲突；独立于 PID 数学与网络认证，保留 |
| test_feedback_isolation.py | 慢目标、每 worker 邮箱、同设备串行、淘汰帧中的无效原因、在途回收、单 worker 异常和十通道并发；保留事件控制的时序覆盖 |
| test_feedback_safety.py | 真实 sender 的建连/远端读取/写入期间撤销、模拟隔离、代次/来源/时效/测量版本与手动放行；三 sender 与四撤销原因均保留 |
| test_feedback_rpyc_server.py | 真实回环协议、服务暴露范围、非法值与拒绝审计、超时非取消、并发、明文监听/退出；网络边界不同于本地命令测试，保留 |
| test_ad9910_sender.py | 远端方法/参数、频率和幅度映射、限幅、业务拒绝与连接归还、Worker 冷却；连接池登记检查并入初始化，删重复显式默认模式赋值 |
| test_dac_sender.py | 远端电压读取、read→scale→clamp→write、set_ab/set_b、响应格式/单位/优先级及失败不写；映射默认范围与池登记并入现有场景 |
| test_rtmq_sender.py | set_sideband 的目标编号、通道和正负增量及异常；池登记并入初始化，保留协议适配差异 |
| test_rpyc_pool.py | 实际容量、复用、死连接、归还、关闭、锁外 ping、真实回环建连和取消安全；取消与后续可用性合并，使用事件确保取消发生在建连期间 |
| test_channel_panel.py（原 source） | 实际恢复不连续的多个通道，非法索引夹在中间也不能提前终止；核对完整导出和控件查询，替代 AST 禁止 return（该文件已随 Qt 删除） |
| test_config_manager.py | 默认文件读取、缺失文件和随项目提供的配置结构；启动回退已从测试复制逻辑改为真实启动流程；V5 继续改由 SettingsStore 行为测试承接 |
| test_measurement_panel.py | 比值控件、候选增删、缺源、配置兼容、运行规格发布、无效显示、选择持久性和比值链路提示（随 Qt 删除） |
| test_feedback_panel.py | 恢复 ID 后连续新增、打开编辑器时远程改变版本、暂停原因与计数显示（随 Qt 删除） |
| test_device_config_ui.py | 无帧时的 Qt 状态/回执、草稿、异步应用、旁听溢出、删除突发、历史保留和旧帧清理（随 Qt 删除） |
| test_offline_tests.py | 各 Python 审计事件阻止驱动及外网、保留回环；逐事件保留，不能只测 connect 推断 bind/sendto 同样受保护 |
| e2e/test_scope_flow.py | 实际 ScopeApp、Qt 模态事件、采集/测量线程、控制与恢复链路（随 Qt 删除；第一阶段闭环改由 e2e/test_web_flow.py 承接） |
| e2e/test_art_acceptance.py | CLI 参数/两模式预检、真实 ArtDevice+替身 Task、配置→帧→测量→报告、存储失败/中断/退出与报告复核；不等同于单独测驱动或 JSON 格式 |

当时的主要合并去向：RawFrame/MeasurementSpec 与模拟器场景合并到 `test_phase0.py`；Worker 生命周期与假异常清理保留在 `test_feedback_worker.py`、`test_feedback_isolation.py`；MeasurementConfigWorker 直接调用场景由 `test_measurement_control.py` 真实命令流覆盖；MeasurementPanel 控件场景随 UI 删除，Ratio 核心保留在 `test_ratio_measurement.py`；原始帧/配置恢复的启动链路在 V5 后由 `test_application.py`、`test_config_manager.py`、`test_web.py`、`e2e/test_web_flow.py` 接替；`ConfigManager` 启动 fallback 复制逻辑删除，旧文件/缺省段语义改由 `SettingsStore` 行为测试覆盖。
