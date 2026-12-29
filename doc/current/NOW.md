---
kind: reference
status: active
scope: project.current-state
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-25"
applies_to: codex/vue working tree (ScopeApplication + Starlette Web + Vue, Qt removed); second stage, desktop revisions and first-version measurement history/read-only replay; offline/TestClient/build/real-browser mock evidence; stage 2 integrated and verified
source: project-maintained
source_commit: b3597c93d86865ede75603a00a75864f1366421c
---

# 当前项目状态

本页区分已提交基线、工作树验证和历史观察。接口以 [反馈规范](../specs/FEEDBACK_SPEC.md)、[EventBus 规范](../specs/EVENTBUS_SPEC.md) 及 [历史记录规范](../specs/HISTORY_SPEC.md) 为准。

本地 AtomPilot 联调的 PowerMonitor 模拟入口和独立 BAT 默认均使用 `127.0.0.1:20010`，实机服务默认端口不变。启动与连接见[对接指南](../guides/ATOMPILOT_POWER_MONITOR_HANDOFF.md)。以下带日期记录保留原验证范围。

## 2026-12-26 PowerMonitor 模拟服务独立 bat 入口（工作树）

基线 `codex/vue` 的 `3e90d95382835568baf34544720857ac3d79d388`，开始时工作区干净。新增根目录 `start_power_monitor_sim.bat`：从脚本所在目录使用本仓 `.venv` 启动 `scripts.power_monitor_sim`，默认端口 `18865`，追加参数可覆盖端口或选择故障模式；解释器缺失或启动失败时暂停显示错误，正常返回时保留退出码。`.gitignore` 为该入口增加单文件例外，避免被既有 `*.bat` 规则忽略；同步服务指南和 AtomPilot 对接说明。

从仓库外 `C:\Windows\Temp` 执行 `cmd /c C:\ArrayController3\services\ART_Oscilloscope-\start_power_monitor_sim.bat --help`，正常显示模拟服务帮助并以 `0` 退出，验证目录切换、解释器选择和参数转发。未实际绑定端口或启动设备；本次只添加启动包装，未重复运行 Python 功能测试。文档治理与 `git diff --check` 通过。

## 2026-12-26 AtomPilot 联调用精简 PowerMonitor 替身（工作树）

基线为 `codex/vue` 的 `6a80ea3ffe998e9efa4839c74264d9ba63a15b74`，开始时工作区干净。本次新增 `scripts/power_monitor_sim.py` 与 `tests/test_power_monitor_sim.py`，登记 `remote` 测试分类并同步架构、回归职责和服务指南；生产 RPyC、采集、反馈和前端实现未修改。

独立服务仅监听回环，提供查询/设置两个方法。`w10/power_420` 初值 `1.25`，`w11/power_1013` 初值 `1.28`；共享内存状态、原子写入与标准字典回执。范围 `[0, 5]` 仅用于联调场景；状态固定 `paused`，不宣称物理稳定。固定模式包括读取拒绝、写入超时回执、worker/设定值回执失配。超时模式不更新状态，失配模式更新状态后篡改回执；不模拟延迟、PID、波形、物理过程或持久化。启动与 AtomPilot 连接示例见 [服务指南](../guides/RPYC_SERVICES.md#8-atompilot-联调用-powermonitor-模拟服务)。

| 范围 | 输入与结果 |
| --- | --- |
| 定向离线回归 | 项目 `.venv`：`-X utf8 -m scripts.run_offline_tests tests/test_power_monitor_sim.py --group tooling` → **23 passed in 0.64s**。覆盖真实回环 RPyC、禁用 pickle 下的下标访问、两个 worker/多连接共享、重复写/唯一请求编号、重启初值、非法输入不改变状态及四种固定故障；tooling 验证测试分类和离线保护。 |
| AtomPilot 跨进程联调 | 相邻 orchestrator `main`、`e5437bea51d24963473dfc421e0e107c0aa39725`（工作区干净），本仓 `.venv` 加载其 `src` 中真实 `ControlAdapters`。逐次启动本工具 CLI 子进程，使用动态回环端口，通过注入连接器映射逻辑地址；正常双 worker 写入/重读/重复写、读取离线、写超时含 `outcome=unknown/request_id`、worker 失配、值失配共 **5 个场景通过，2.07s**；故障产生 `ControlError` 并在失败处中断。父子进程均安装既有离线网络/ART 导入保护，每次只回收本次创建的子进程。 |
| 启动与示例 | `-m scripts.power_monitor_sim --help` 正常；服务指南中的 `ControlBindings.prepare(domains={'feedback'})` + `ControlAdapters` 连接示例已直接提取执行通过（仅替换为动态回环端口）。 |
| 文档与差异 | `scripts/validate_doc_governance.ps1` 与 `git diff --check` 通过。 |

未修改相邻仓库、现场用户配置或默认配置，未连接真实 ART/AD9910/RTMQ/DAC；未做全量回归、前端构建或浏览器流程（本次只新增独立协议联调工具，不改变产品前后端）。本次证据不代表现场版本、物理闭环或跨主机验收。

## 2026-12-25 移除入站 RPyC 的 TLS 与写令牌（工作树）

基线为 `feat/vue` 的 `b3597c93d86865ede75603a00a75864f1366421c` 上的未提交工作树。入站 RPyC 服务改为可信局域网可用的明文开放写入：删除双向 TLS、`SCOPE_RPYC_WRITE_TOKEN` 写令牌与 `SCOPE_RPYC_SETPOINT_LIMITS` 逐 worker 范围，`set_feedback_setpoint(worker_id, value)` 不再接受 token 参数；代码默认仍只监听 `127.0.0.1:18864`，`--rpyc-host` 可把明文服务开放到局域网，仓库根 `start.bat` 默认追加 `--rpyc-host 0.0.0.0 --rpyc-port 18864`（用它启动即对局域网明文开放，`%*` 保留其后可用同名参数覆盖）。核心输出许可、误差保护（`max_error_ratio`）、输出/积分限幅与无效测量暂停不变；写入仍经共享 `FeedbackControl` 与 EventBus。

- `scope/io/feedback_rpyc_server.py`：删除 `_tls_authenticator`、`_write_policy` 与全部 `SCOPE_RPYC_*` 读取，移除 `authenticator` 与 `environ` 构造参数；保留 `protocol_config` 禁止公开/任意属性访问、pickle、setattr/delattr 与网络发现；启动日志改为只声明“明文，写入不校验令牌”。
- `tests/test_feedback_rpyc_server.py`：删除只读策略参数化、令牌/范围校验与回环 mTLS 三条测试；新增 `test_invalid_write_rejected_before_enqueue_with_audit_log`（非法值不入队、审计含 previous/requested）与 `test_non_loopback_listener_binds_plaintext`（假 `ThreadedServer` 校验 hostname 与无 authenticator）。
- 文档同步 [远程反馈控制指南](../guides/FEEDBACK_RPYC.md)、[RPyC 出入站服务参考](../guides/RPYC_SERVICES.md)、[反馈规范](../specs/FEEDBACK_SPEC.md)、[环境指南](../guides/ENVIRONMENT.md)、[回归测试职责](../guides/REGRESSION_TESTS.md)、[架构](../project/ARCHITECTURE.md)、[技术栈](../project/TECH_STACK.md)、[待办](../status/ACTIVE_TODO.md) 与根 README；`requirements-dev.txt` 移除已无用途的 `trustme`。本页 2026-12-18 节的令牌/范围/TLS 描述是当时历史，已被本节取代。
- `start.bat`：在 `main.py` 前新增 `--rpyc-host 0.0.0.0 --rpyc-port 18864`，`%*` 保留在其后（`--rpyc-host 127.0.0.1` 等可覆盖）；`start_mock.bat` 不变（`--demo-30` 本就关闭 RPyC）。

| 范围 | 输入与结果 |
| --- | --- |
| 定向回归 | `--group remote --group application --group tooling`：**51 passed, 1 warning in 7.81s**（唯一 warning 为既有 Starlette TestClient 弃用提示） |
| 文档治理 | `scripts/validate_doc_governance.ps1` 与 `git diff --check` 通过 |
| 启动脚本（静态） | `cmd /c "start.bat --help"` 正常输出帮助（未真正启动服务）；`build_argument_parser().parse_args(['--rpyc-host','0.0.0.0','--rpyc-port','18864'])` → `0.0.0.0 18864`，追加 `--rpyc-host 127.0.0.1` → `127.0.0.1 18864` |

未连接 ART、AD9910、RTMQ 或 DAC，未做局域网跨主机实测与物理闭环验收。安全边界提醒：此后任何能访问 18864 端口的客户端都可改写反馈设定值，只应在可信实验网络使用并配合主机防火墙，不要暴露到互联网。

## 2026-12-24 历史 app 层验收改用注入时钟，去掉真实 UTC 相位忙等（工作树）

基线为 `feat/vue` 的 `c97d49619383afb34236b55648fd2ff19acd89fa` 上的未提交工作树（接上一节“历史记录器时钟可注入”）。上一节只加了注入点；本节把 `tests/test_history_e2e.py` 的 11 个 `running_history_app` 用例切到受控时钟，并修掉一个依赖现场目录的断言。

- `tests/test_history_e2e.py`：`running_history_app` 注入 `FakeClock`（起始墙钟对齐 `interval` 边界、`history_poll_interval_s=0.005`）并把 `env.clock` 暴露给用例；删除 `_wait_phase`（原实现按真实 UTC 相位轮询，平均等 `interval/2`，10 处调用）。用例改用 `env.clock.advance()/mono()/wall()` 推进区间边界、刷盘周期、故障持续与退出封存点，帧 `acquired_at` 与边界查询同源。注入时钟不自动前进，所以帧批/定义切换/反馈状态变化前显式 `advance(0.05)` 保证发布时序严格递增，退出前再推进一次（封存点早于或等于首帧时尾段区间零长，不会写出）。剩余真实等待只有 `_settle()`（等记录线程消费队列，轮询 5 ms）与 `_wait_until`/`_wait_commit` 条件等待。
- `tests/test_history_recorder.py`：`test_defaults_are_lazy_and_default_config_has_no_machine_directory` 原先断言默认目录 `~/.digital_scope/history` 不存在，在运行过产品的机器上必然失败（本机存在现场 `history-202612.db`）；改为比较构造 `HistoryConfig` 前后的目录 `exists()` 与 `st_mtime_ns` 不变，保住“构造不创建目录”的原意。

| 范围 | 输入与结果 |
| --- | --- |
| 历史分类 | `--group history` 连跑两次：**186 passed in 31.99s**、**186 passed in 31.37s**；改前同组 185 passed + 1 failed in 43.10s（失败项即上面的现场断言）。 |
| 相邻回归 | `--group tooling` **9 passed in 0.25s**；`--group application` **10 passed in 3.76s**。 |
| 分级成本参照 | 9 个使用 `running_history_app` 的节点 **9 passed in 4.83s**；`tests/test_history_e2e.py` 文件级 **35 passed in 15.02s**；`history` 组 **186 passed in 31.92s**。据此在 [回归测试职责](../guides/REGRESSION_TESTS.md#验证分级与最小充分范围) 新增 L0–L5 分级与最小充分范围规则：改共享夹具按受影响节点选，不必整组复跑。 |

`_settle()` 的固定短等未改造（41 处，等后台记录线程消费，需要可观察的已处理计数才能真正替换）；未跑其它分类与浏览器 smoke；未连接实机或真实反馈目标。

## 2026-12-24 历史记录器时钟可由 `ScopeApplication` 注入（工作树）

基线为 `feat/vue` 的 `c97d49619383afb34236b55648fd2ff19acd89fa` 上的未提交工作树。此前 `scope/application.py` 固定用真实时钟构造 `HistoryRecorder`，app 层历史用例只能按真实 UTC 相位忙等（`tests/test_history_e2e.py` 的 `_wait_phase`/`settle`）推进 5 秒区间与刷盘周期。本次只加注入点，不改动既有 e2e 用例。

- `scope/application.py`：`ScopeApplication.__init__` 新增可选 `history_clock`、`history_wall_clock`、`history_poll_interval_s`（默认 `None` → 真实时钟与 50 ms 轮询），经 `_init_history_config(..., recorder_options)` 透传给 `HistoryRecorder`；单调与墙钟只给一个时构造期抛 `ValueError`（两个来源相减会写出错误 UTC 或以 `clock_jump` 误切分段）。`--mock` 不构造记录器，注入不生效；配置语义、状态字段与线程模型不变。
- `tests/test_history_integration.py`：新增 `_FakeClock` 与两条定向回归——注入时钟后 5 秒区间/1 秒刷盘由 `clock.advance(1.0)` 触发，`last_commit_utc` 落在注入墙钟 `2023-11-14T22:13:2xZ`、月库为 `history-202311.db`（真实时钟下不可能在断言时限内成立）；只注入单调时钟时构造期拒绝且不建目录、不起线程。
- 文档同步 [历史记录规范](../specs/HISTORY_SPEC.md)（运行时装配新增“时钟注入”）与[架构](../project/ARCHITECTURE.md)（配置与装配）。

| 范围 | 输入与结果 |
| --- | --- |
| 新增用例 | `tests/test_history_integration.py` 两个新节点 → **2 passed in 0.65s**（含模块导入）。 |
| 相邻回归 | `--group application` → **10 passed in 3.53s**；`--group history` → **185 passed, 1 failed in 43.10s**。该失败是既有环境断言 `tests/test_history_recorder.py::TestHistoryConfig::test_defaults_are_lazy_and_default_config_has_no_machine_directory`（本机存在现场 `~/.digital_scope/history`），改动前后一致，与本次无关。 |

`tests/test_history_e2e.py` 的 `_wait_phase`/`_settle` 尚未改造（改用注入时钟与条件等待是下一步）；未运行其它分类、未跑浏览器 smoke、未连接实机或真实反馈目标。

## 2026-12-24 另存为的 `feedback_workers` 改为当前运行任务（工作树）

现场反馈：在反馈面板改了 worker 的 device 后再“另存为”，导出文件的 worker 配置完全没变。原因：`buildConfigDoc` 直接沿用读取时的 `rawConfig.feedback_workers`，而反馈面板的编辑经 `FeedbackControl` 只作用于运行任务、不回写配置草稿（此前文档如此约定）。按用户裁定改为“另存为取当前运行时 worker 配置；读取当前任务失败仍继续另存、沿用文档原值”。

- `frontend/src/store.ts`：新增 `feedbackWorkersDocumentFromRuntime()` 与 `readRuntimeFeedbackWorkers()`；`saveConfig()` 在构造文档后读取 `GET /api/feedback`，把 `feedback_workers` 重建为 `worker_id`/`measurement_key`/`pid_config`/`target` 四项（剔除 `status` 与 `pid_revision`），因此面板改的 `device_id`/IP/端口、PID 与任务增删都会进入导出文件；读取失败或形状不符时继续另存并沿用文档原列表。成功回执注明 `feedback_workers` 来源与任务数。
- `frontend/src/components/ConfigActions.vue`：反馈段说明与 `feedbackConfigText` 改为“文件内容 + 另存为改用当前运行任务”，避免面板文案与导出语义矛盾。
- `frontend/scripts/smoke.mjs`：第 4 节另存前用页面上下文 `PUT /api/feedback/workers/w0/target` 把 w0 的 `device_id` 改成 2114（文件原值 2113），断言导出文件写入 2114、只含 4 个配置态字段、与 `GET /api/feedback` 的 `pid_config`/`target`/`measurement_key` 一致；再次另存为时忽略文件里的显式 `[]` 仍导出运行任务；启动恢复用的默认用户配置改由外部写入含显式 `[]` 的配置。新增键顺序无关比较 `canonicalText`（首轮因 `target`/`pid_config` 键顺序不同误报失败，修正后通过）。
- 重新构建并同步 `frontend/dist`（`index-B08W2Z1a.js`、`index-j2NbuOp4.js`、`index-BqZrsygw.css`）；文档同步 `doc/guides/ENVIRONMENT.md`、`doc/project/ARCHITECTURE.md`、`frontend/README.md`。

| 范围 | 输入与结果 |
| --- | --- |
| 类型检查与构建 | `npm --prefix frontend run build`（含 `vue-tsc --noEmit`）exit 0，60 个模块，2.19 s。 |
| 浏览器 smoke | `node frontend/scripts/smoke.mjs`（真实 Edge + 隔离 mock 后端、临时 `USERPROFILE`/cwd/`SCOPE_CONFIG_DIR`）整跑通过，**660 项断言**，exit 0，无 pageerror/控制台错误。 |

未运行 Python 定向/全量回归（后端未改）；未连接实机或真实反馈目标。导出文件的 `feedback_workers` 现在来自运行任务，若面板里增删/改过任务，导出文件会与磁盘上的配置文件不同（本次裁定后的预期语义）。

## 2026-12-24 默认配置目录改为仓库 `config/`（不再落到 C 盘用户目录）（工作树）

按现场要求，默认读取/保存的用户配置从 `~/.digital_scope/config.json` 改为与 `scope/` 同级的仓库 `config/`：

- `scope/config/settings.py`：`ConfigManager._default_dir` 改为仓库根 `config/`（`Path(__file__).resolve().parents[2] / "config"`），`_project_default_path` 仍为 `config/default_config.json`；新增 `ConfigManager.ENV_CONFIG_DIR = "SCOPE_CONFIG_DIR"` 与 `default_dir()`，`default_filepath()` 据此解析，使测试/浏览器回归/演示能把用户配置目录隔离到临时目录（项目默认路径不随覆盖改变）。默认用户草稿为 `config/config.json`、备份为 `config/config.json.bak`。历史记录默认目录仍为 `~/.digital_scope/history`，本次未改。
- `frontend/scripts/smoke.mjs`：以 `SCOPE_CONFIG_DIR=<临时>/config` 隔离默认配置目录（`configPath` 改为 `<临时>/config/config.json`），并新增“默认配置目录也在系统临时目录”的隔离断言；`tests/test_history_viewer.py` 两个子进程用例改用 `SCOPE_CONFIG_DIR` 注入临时配置目录，不再依赖临时 `HOME` 派生配置路径。
- `.gitignore` 增加 `config/config.json`、`config/config.json.bak`（现场用户配置不是仓库资产）。
- 文档同步：`AGENTS.md`、`doc/guides/ENVIRONMENT.md`、`doc/guides/ART_ACCEPTANCE.md`、`doc/project/ARCHITECTURE.md`、`doc/project/VUE_MIGRATION_PLAN.md`、`doc/specs/EVENTBUS_SPEC.md`、`doc/specs/FEEDBACK_SPEC.md`、`frontend/README.md`，`scope/application.py` 两处注释。

| 范围 | 输入与结果 |
| --- | --- |
| Python 定向回归 | `--group` 外的定向文件：`tests/test_config_manager.py tests/test_application.py` → **27 passed in 4.11s**；`tests/test_history_viewer.py` → **72 passed in 11.09s**；`tests/test_history_integration.py tests/test_web.py tests/test_phase2_web.py` → **57 passed in 22.60s**（均用离线运行器与临时路径，未写仓库 `config/config.json`）。 |
| 浏览器 smoke | `node frontend/scripts/smoke.mjs`（真实 Edge + 隔离 mock 后端、临时 `USERPROFILE`/cwd/`SCOPE_CONFIG_DIR`、随机回环端口）整跑通过，**656 项断言**，exit 0，无 pageerror/控制台错误；临时用户配置落在 `<临时>/config/config.json`，仓库 `config/` 下未生成 `config.json`。 |

未跑 Python 全量回归（按用户要求只做定向）；未连接实机或真实反馈目标。默认目录改变后，第一次用产品入口启动会在仓库 `config/` 下寻找 `config.json`（不存在时回退 `config/default_config.json`），现场如需沿用原 `~/.digital_scope/config.json` 需复制到仓库 `config/config.json`。

## 2026-12-24 配置保存改为“另存为…”（浏览器保存对话框，不再写默认用户配置）（工作树）

基线同上（`c1467b2a60d75920c15f7321117e0a32cb629f6c` 上的未提交工作树）。旧「保存配置草稿」只把草稿写进 `~/.digital_scope/config.json`，页面无法把当前草稿存到自选路径（例如证据目录或另一份备份）。按用户裁定（保存改为另存为弹窗、不再写默认配置；实现用浏览器 File System Access API）改动：

- `frontend/src/store.ts`：`saveConfig()` 不再 `PUT /api/config`，改为在点击手势内调用 `window.showSaveFilePicker`（默认文件名 `config-<YYYYMMDD-HHMMSS>.json`）→ 沿用 `deviceValidation`/`measurementValidation` 与“已成功读取配置”前置校验 → `POST /api/config/load` 做文档边界校验/规范化（不写盘、不应用）→ 按与 `SettingsStore` 相同格式（UTF-8、2 空格缩进、末尾换行）写入所选文件。取消对话框写入 `configFeedback.phase="canceled"` 回执；浏览器不支持、校验被拒、写入失败分别明确提示，均不写文件、不静默回退默认配置、不自动重试；另存结果不更新 `rawConfig`/`configSource`（未改服务端配置）。删除仅被旧保存路径使用的 `canonicalJson`。
- 删除前端不再使用的 `putConfig`（`frontend/src/api.ts`）与 `PutConfigPayload`（`frontend/src/types.ts`）；重新构建后产物 hash 不变（`index-DowwGVWH.js`），说明该删除不改变页面行为。
- `frontend/env.d.ts` 新增 `showSaveFilePicker` 的最小类型声明；`frontend/src/components/ConfigActions.vue` 按钮改为「另存为…」（`config-save` 保留），回执、提示与面板说明同步为另存语义，`phaseLabel` 增加「已取消」。
- 后端 `PUT /api/config` 与 `SettingsStore.save` 保留（默认用户配置写入能力、既有 HTTP 契约与测试仍使用），页面不再调用；启动恢复仍读 `~/.digital_scope/config.json`，另存的文件需用「从文件加载并应用」或人工放到用户配置位置。
- `frontend/scripts/smoke.mjs` 注入 `showSaveFilePicker` 替身（真实对话框需要用户手势与原生窗口，无法自动化）：验证另存为只发一次 `POST /api/config/load`、不发 `PUT /api/config`、不创建临时 HOME 下的默认用户配置、写入内容与回执、取消分支不写文件；后续「重新读取 / 未知字段 / 启动恢复」沿用显式落位的用户配置继续验证。整包重新构建并同步 `frontend/dist`（`index-DowwGVWH.js`、`index-j2NbuOp4.js`、`index-BqZrsygw.css`）。

| 范围 | 输入与结果 |
| --- | --- |
| 类型检查与构建 | `npm --prefix frontend run build`（含 `vue-tsc --noEmit`）exit 0，60 个模块，2.33 s；`frontend/dist/index.html` 引用 `index-DowwGVWH.js`/`index-j2NbuOp4.js`/`index-BqZrsygw.css`。 |
| 浏览器 smoke | `node frontend/scripts/smoke.mjs`（真实 Edge + 隔离 mock 后端、临时 `USERPROFILE`/workdir、随机回环端口）整跑通过，**656 项断言**，exit 0，无 pageerror/控制台错误。 |

未运行 Python 定向/全量回归（后端未改动）；真实浏览器原生保存对话框未做人工点选验证（smoke 用替身），现场另存路径的写文件未做实机验证。

## 2026-12-24 配置文件面板新增「从文件加载并应用」（工作树）

基线同上（`c1467b2a60d75920c15f7321117e0a32cb629f6c` 上的未提交工作树）。此前配置面板只有固定读写用户/项目默认文件的「重新读取配置」「保存配置草稿」，页面无法选用任意配置文件，`config/` 下的历史备份只能手工覆盖用户文件。改动：

- `scope/web.py` 新增 `POST /api/config/load`（写守卫：本地会话 cookie + `X-Scope-Token` + 同源 `Origin`）：请求体 `{config}` 走既有 `validate_config_document`，返回 `{ok, source:"file", feedback_source:"file|none", config}` 规范化副本；不写文件、不读服务端路径、不应用设备/测量/反馈。缺 `feedback_workers` 时 `feedback_source="none"`，不回退用户/项目默认段。
- `frontend/src/store.ts` 新增 `configImport` 状态、`configImportBlockedReason()`（按钮禁用与执行前检查的单一来源）与 `importConfigFile(file)`：读文件（>1 MB 直接拒绝）→ `POST /api/config/load` → 整体替换 `rawConfig`/设备草稿/测量草稿（来源显示「本地文件（未保存）」）→ 自动 `POST /api/device/apply` → 设备 `applied` 后才 `POST /api/config/restore`；文件缺 `device`/`measurements` 段时不自动应用（草稿会退化为内置默认设备或空测量列表，只回填并提示）；任一步失败/未知即停止后续步骤且不自动重试；不写用户配置文件；真实反馈目标沿用 restore 语义保持暂停，需人工放行。
- `frontend/src/components/ConfigActions.vue` 增加「从文件加载并应用」（`config-import` / `config-import-file`）与分阶段回执（`config-import-status`，`data-phase=reading|validating|applying_device|applying_restore|applied|partial|failed|unknown`）；`frontend/src/format.ts` 增加 `file` 来源标签；`frontend/src/tools.css` 只加 label 按钮的可点/禁用样式。
- 重新构建并整包同步 `frontend/dist`（`index-DT7ioNJd.js`、`index-j2NbuOp4.js`、`index-BqZrsygw.css`），`tests/test_web.py` 新增 `test_config_load_validates_document_without_writing_or_applying`，`frontend/scripts/smoke.mjs` 新增导入流程断言（顺序、来源、不写用户文件、代次/测量版本推进、反馈保持暂停、缺 `device` 段不自动应用）。

| 范围 | 输入与结果 |
| --- | --- |
| 类型检查与构建 | `npm --prefix frontend run build`（含 `vue-tsc --noEmit`）exit 0，60 个模块，2.04 s；`frontend/dist/index.html` 引用的 3 个产物与目录内容一致。 |
| Python 定向回归 | `python -X utf8 -m scripts.run_offline_tests --group web`：**45 passed in 9.31s**（含新增用例）；相邻 `--group phase2`：**34 passed in 16.54s**。 |
| 浏览器 smoke | `node frontend/scripts/smoke.mjs`（真实 Edge + 隔离 mock 后端、临时 `USERPROFILE`/workdir、随机回环端口）整跑通过，**650 项断言**，exit 0，无 pageerror/控制台错误；导入段验证 `POST /api/config/load → POST /api/device/apply → POST /api/config/restore` 顺序、来源 `file`、用户配置文件字节不变。 |

仅离线 mock 浏览器验证，未运行 Python 全量回归，未连接实机或真实反馈目标；`POST /api/config/load` 的实机/现场影响与 `--mock` 外行为未做实物验证。

## 2026-12-23 反馈任务管理回执框可关闭、成功回执自动收起（工作树）

基线同上（`c1467b2a60d75920c15f7321117e0a32cb629f6c` 上的未提交工作树）。反馈面板底部的命令回执框（`feedback-command-result`）在终态后一直常驻，`tool-pane > .result-box` 最多占面板底部 24% 高度，挤压编辑/卡片区域。改动：

- `frontend/src/store.ts` 新增 `dismissFeedbackCommand()`（`pending` 期间拒绝清除，避免隐藏进行中的请求）；`frontend/src/components/FeedbackPanel.vue` 在回执头加「关闭」按钮（`feedback-command-dismiss`，等待回执时禁用），`ok` 回执 8 s 后自动收起，`failed`/`unknown` 保留到手动关闭或下一次操作；`frontend/src/tools.css` 只加关闭按钮右对齐样式，未改布局高度语义。
- 收起只清显示：`state.feedback`、输出许可、已重读的编辑数据与安全提示语义不变。
- 重新构建并整包同步 `frontend/dist`（`index-KeLrCtSb.js`、`index-BhvsFYr1.css`），`frontend/README.md` 补充回执收起语义与 testid，`frontend/scripts/smoke.mjs` 新增手动关闭与延迟自动收起共 5 项断言。

| 范围 | 输入与结果 |
| --- | --- |
| 类型检查与构建 | `npm --prefix frontend run build`（含 `vue-tsc --noEmit`）exit 0，60 个模块，2.40 s；`frontend/dist/index.html` 与 4 个产物文件逐一核对一致。 |
| 浏览器 smoke | `node frontend/scripts/smoke.mjs`（真实 Edge + 隔离 mock 后端、临时 `USERPROFILE`/workdir、随机回环端口）两次整跑：改动前 632 项断言，加入新断言后 637 项断言全部通过，exit 0，无 pageerror/控制台错误。 |

仅离线 mock 浏览器验证，未运行 Python 全量回归，未连接实机或真实反馈目标。

## 2026-12-23 反馈单帧误差保护：无目标任务不启用、告警限流（工作树）

基线为 `codex/vue` 的 `c1467b2a60d75920c15f7321117e0a32cb629f6c` 上的未提交工作树。原实现中单帧误差保护在判断发送目标之前执行，`target` 为空（前端「无目标 · 仅测试」，不产生任何真实输出）的 worker 每帧都会累加 `frames_skipped` 并打印 WARNING，控制台与批处理脚本被刷屏。改动：

- `scope/io/feedback_worker.py`：保护仅在存在发送目标时执行；无目标仍照常计算 PID、刷新读数，不跳帧、不累计 `frames_skipped`、不告警。有目标时告警首次立即打印，持续超限按 5 秒间隔汇总并附期间被限流次数，恢复正常计算补一条 INFO 汇总；不影响跳帧计数、趋势保护与输出许可判断。
- 同步[反馈规范](../specs/FEEDBACK_SPEC.md#保护)中该条契约；`tests/test_feedback_worker.py` 新增无目标不触发保护/不告警与有目标连续超限限流两项定向回归。

| 范围 | 输入与结果 |
| --- | --- |
| 离线定向回归 | 项目离线运行器 `tests/test_feedback_worker.py tests/test_feedback_setpoint.py`：61 passed，0.77 s；`tests/test_feedback_safety.py tests/test_pid_controller.py`：40 passed，1.25 s。 |

仅离线定向验证，未运行全量回归，未连接实机或真实反馈目标。

## 2026-12-23 波形诊断读数栏（工作树）

基线为 `codex/vue` 的 `bac774cbb5587532079ce2076b6e39bd28709ba1`，包含此前未提交的历史回放与 30 路演示。波形诊断和测量编辑共用的[读数栏](../../frontend/src/components/WaveformCanvas.vue)将通道、时间、电压与清除键分列。单点和区间各自预留宽度，普通读数保留尾零，小电压沿用原精度或科学计数法。未改动显示点选择、测量计算、反馈或服务接口。

Windows、Node 26.15.0、项目 Python 3.11.13、无头 Edge 的定向验证结果如下。

| 范围 | 输入与结果 |
| --- | --- |
| 构建与回归 | 类型检查通过，生产构建 7.06 s，两入口共 7 个输出文件与服务目录逐一核对一致。探针与趋势测试 7 项通过，2.47 s。[桌面脚本](../../frontend/scripts/desktop.mjs)通过 71 项检查，26.73 s，包含 CH5 正负号、尾零、小电压和缺测交替时的按钮位置、尺寸与清除操作。 |
| CH7 合成波形 | 1683×970、设备像素比 1.5，固定查询并依次送入 7 组显示点。首个匹配按钮的水平位置跨度在单点查询由 85.77 降至 0 CSS 像素，区间查询由 107.20 降至 0。另在两处页面、1080 至 2524 像素的 10 种宽度、两种查询下各测 9 组输入，两枚匹配按钮及清除键的水平位置均不随帧变化。 |
| 30 路演示 | 离线保护、独立临时目录、随机回环端口下运行 `start_mock.bat --port 0`，17.50 s。CH7 查询 166.367 ms 和 165–168 ms 各取 25 帧，每组出现 10 种读数，m10、m28、清除键和帧信息的坐标与尺寸均保持不变。选择 m28、查看帧信息、清除读数成功，30 个任务各新增 64 帧，浏览器无写请求，实例正常退出。 |

仅针对前端展示与模拟流程验证，未运行全量回归，未连接实机或真实反馈目标。

## 2026-12-23 一键启动 30 路模拟反馈演示（工作树）

基线为 `codex/vue` 的 `bac774cbb5587532079ce2076b6e39bd28709ba1`。在已有长期记录与回放的未提交工作树上调整 `start_mock.bat`、`scope/main.py`、模拟器工厂接线及调制参数，新增 [演示配方](../../scope/mock_demo.py)，更新入口回归与说明。未改动用户配置、项目默认配置、前端资源或历史记录契约。

- 双击脚本显式选择 `--mock --demo-30`。启动恢复在临时配置中加载 28 项标量、2 项比值和 30 个无输出目标的反馈任务。收到成功回执后，入口单独通过 ConfigControl 提交模拟采集。普通 `--mock` 仍读取原配置并等待手动应用。启动、退出与保存范围见[环境指南](../guides/ENVIRONMENT.md#启动与停止)。
- 验证环境为 Windows、项目 Python 3.11.13、Node 26.15.0、无头 Edge。以下耗时含命令启动。

| 范围 | 输入与结果 |
| --- | --- |
| 前端资源 | `npm --prefix frontend run build -- --outDir <独立暂存目录>` 包含类型检查，60 个模块，7.90 s。两个入口及其引用的全部 7 个输出文件与已有产物逐个核对一致。 |
| 离线定向回归 | 项目离线运行器的 `application` 组，加上模拟器预生成与回调重启、DeviceManager 模拟 apply 与看门狗、历史集成与端到端的两个 mock 零写入节点。16 项通过，11.78 s。覆盖 30 路处理帧数递增、保存隔离、启动参数拒绝、恢复冲突、模拟启动失败退出、普通模拟等待应用及线程回收。Starlette TestClient 报 1 条 httpx 弃用提示。 |
| 信号对照 | 相同 60 kSa/s、12,000 点、CH2 峰峰值，分别通过同一测量路径取得 10 帧。普通模拟与演示各自最大值减最小值为 0.325052 V 和 0.009752 V，5.64 s。仅演示改变调制深度，未改变观察线或 PID 保护。 |
| 实际批处理和浏览器 | 首次跨隔离进程回环请求超时，已正常停止该实例。随后在同一验证环境从仓库外调用 `start_mock.bat --port 0`，启用离线守卫和独立临时目录。最终实测 67.87 s。1680×940 页面显示运行 30/30，连续 60 s 每 5 s 检查全部任务均有进度。整次观测每个任务新增 310 个已处理帧，跳过 0 帧。截图时有 2 项偏离、3 项波动。验证首尾任务双向定位、任务管理返回、刷新后仍 30/30，浏览器无异常或写入。退出码 0，模拟器和应用均已停止，演示目录已清理。 |

只验证本机模拟，未运行全量回归、未接入 ART 或真实输出。模拟器循环播放预生成帧，无执行器回写。上述结果不能证明实物锁定或长时间稳定性。

## 2026-12-23 长期历史复审第二轮修复（写入优先的干净 WAL 读取、有界查询工作线程）

在上一轮工作树修复上继续处理两项复审问题（保留既有修改/未跟踪文件，未提交、未委派、未连接硬件/真实服务/用户配置或现场日志，仅离线/临时目录定向测试）：

- **删除拒写保护，写入永远优先**：移除 `query._StableReadGuard` 及所有拒写/独占锁逻辑，不再阻止记录器第二批提交。活跃 WAL（有 `-wal`/`-shm`）仍以 `mode=ro` + 读事务固定快照；无边车干净 WAL 采用乐观只读 + 主库/边车 stat 指纹检测：读取前后及 `series` 两遍之间检测到主库或边车变化即放弃结果返回 503 `history_busy`（提示稍后重试），`_reduce_streaming_points` 增加快照错配防御，避免断言/越界；正常路径不在原目录建边车、不复制 GB 库；缺 `-shm`/热回滚日志才回退私有快照。回归：`test_series_clean_wal_concurrent_commit_reports_history_busy`（两遍间干净 WAL 提交新帧，写入成功、读取报 `history_busy`、下次查询完整 70 行）、`test_reader_open_does_not_block_live_writer_and_no_data_is_lost`（真实记录器/写线程先提交、只读打开保持期间第二批提交成功、无 `last_error`/`unsaved_*`/丢失，下一次查询完整读到两批数据）。
- **查看器读操作移入 AnyIO 有界工作线程**：`scope/history/viewer.py` 删除模块级 `ThreadPoolExecutor` 及自管常驻池，改为 Starlette/AnyIO 运行时 `to_thread.run_sync` + 每应用独立 `CapacityLimiter`（重查询 4、`meta` 独立 1）；`meta/items/series/summary/export.csv` 的完整同步 `_execute`（查询、序列化/CSV 编码）在工作线程执行，长 `series`/`summary` 期间 ASGI 事件循环仍可响应 `meta`；使用默认 `abandon_on_cancel=False` 并以 `asyncio.shield` 保持取消后的工作线程继续持有槽位直到结束，正常取消不放大并发；AnyIO 运行时工作线程随事件循环退出回收，无自建常驻池残留，不修改实时路径。回归：`test_viewer_queries_are_offloaded_and_meta_stays_responsive`（阻塞 series 时 meta 2s 内返回）、`test_viewer_query_worker_concurrency_is_bounded`（保留 10 并发排队请求，活跃线程不超过 4）、`test_viewer_limiters_release_after_use_and_cancel_does_not_amplify`（取消不提前释放槽位、验证 limiter 使用后归还及事件循环关闭后无新增线程残留、每应用独立 limiter）。
- 文档同步 `HISTORY_SPEC`、`MEASUREMENT_HISTORY_IMPLEMENTATION`、`ARCHITECTURE`、`ENVIRONMENT`，删除上一轮“稳定读保护/稳定锁”描述。

**定向验证（Windows；项目 `.venv`；离线运行器/临时目录，未运行全量）**：

| 范围 | 结果 |
| --- | --- |
| 历史分类（AnyIO 收口前上一轮） | `python -X utf8 -m scripts.run_offline_tests --group history` → **183 passed, 1 warning in 55.35 s**（recorder 69、viewer 71、integration 8、e2e 35） |
| AnyIO 收口定向（最终） | 11 个相关节点（viewer 读操作卸载/meta 响应、10 并发有界、取消不放大与 limiter/线程释放、导入隔离、只读无副作用、活跃/干净 WAL 快照、真实写线程并发、查看器运行中刷新读取、不启动记录线程、空/只读目录）→ **11 passed, 1 warning in 5.89 s** |
| 相邻配置与工具 | `--group config --group tooling` → **26 passed**（本轮仅改 `scope/history/query.py`/`viewer.py` 及测试/文档，复跑收尾见下） |
| 文档与差异 | `scripts/validate_doc_governance.ps1` 通过；`git diff --check` exit 0 |

**未验证边界**：未运行 `--full`/裸 pytest/全部 tests；未在 30 天 30/50 路 25.9M 行全库上实测耗时/内存（工作线程迁移与有界并发用行为注入验证）；未做真实 ASGI/Uvicorn 长查询压力基准；未修改前端源码或复跑 Edge 浏览器 smoke；未连接真实 ART/反馈目标或现场历史库。

## 2026-12-23 长期历史复审补充修复（同月已封口迟到帧、一致只读快照、极端输出硬上限）

在上一轮未提交修复上继续处理复审三项（保留既有修改/未跟踪文件，未提交、未委派、未连接硬件/真实服务/用户配置或现场日志，仅离线/临时目录定向测试）：

- **同月已封口区间迟到帧**：`scope/history/recorder.py` 在 `_handle_frame` 中把采集时间早于当前活动区间起点的帧（不仅跨月/分段起点，也包括 10s 定时提交已封口 `[0,5)`/`[5,10)` 后到达的 `acquired_at` 迟到帧）识别为迟到；显式记录 `queue_drop`（details `reason:"late_frame"`、`acquired_at_utc`）并把该序号记入已解释丢弃，不再经 `_advance_for_sample` 静默夹到新区间起点。回归：`test_late_frame_after_timed_flush_is_not_clamped_to_new_interval`。
- **同一请求一致只读快照**：`scope/history/query.py` 打开月库后立即 `BEGIN` 并保持读事务到请求结束，`series` 两遍归并（以及定义/缺口/反馈/设备多表读取）共享同一快照；活跃 WAL（`-wal`/`-shm`）直接 `mode=ro` + 读事务，不在原目录建边车；干净 WAL 使用乐观只读 + 变化检测（上一轮的拒写稳定保护已按复审要求移除，见上节）。回归：`test_series_uses_fixed_read_snapshot_under_active_wal`（两遍间活跃 WAL 提交新帧，结果仍为旧快照、无断言/越界，后续查询可见新提交）。
- **极端不可合并数据/辅助事件硬上限**：`series` 保留小规模超 `max_points` 如实返回契约，新增硬上限：单路不可合并/输出点 5,000、总输出点 350,000、缺口输出 20,000；定义事件 20,000、缺口读取 10,000、反馈读取 10,000、设备事件读取 5,000；超限抛 413 `result_too_large` 并提示缩小范围/减少测量项。正常连续有效数据 30 天按 `max_points` 合并，不受这些上限拒绝；gaps/feedback 读取按所选 tags 过滤。回归：`test_extreme_unmergeable_points_and_auxiliary_events_are_bounded`。文档同步 `HISTORY_SPEC`、`MEASUREMENT_HISTORY_IMPLEMENTATION`、`frontend/README`、`ENVIRONMENT`。

**定向验证（Windows；项目 `.venv`；离线运行器/临时目录，未运行全量）**：

| 范围 | 结果 |
| --- | --- |
| 历史分类 | `python -X utf8 -m scripts.run_offline_tests --group history` → **179 passed, 1 warning in 50.48 s**（recorder 69、viewer 68、integration 8、e2e 34；唯一 warning 为既有 Starlette TestClient/httpx 弃用提示） |
| 相邻配置与工具 | `--group config --group tooling` → **26 passed in 0.30 s** |
| 文档与差异 | `scripts/validate_doc_governance.ps1` 通过；`git diff --check` exit 0 |

**未验证边界**：未运行 `--full`/裸 pytest/全部 tests；未在 30 天 30/50 路 25.9M 行全库上实测（硬上限与流式结构通过小规模/注入上限/内存回归验证）；POSIX 文件锁保护路径未在本机（Windows）实测；未触发缺 `-shm`/热回滚日志的私有快照复制路径做 GB 级基准；未修改前端源码或复跑 Edge 浏览器 smoke；未连接真实 ART/反馈目标或现场历史库。

## 2026-12-23 长期历史工作树增补修复（查询有界、失败恢复、反馈会话边界、月界归属、周期硬界、5s 校准）

在既有未提交长期历史工作树上修复六项（保留所有既有修改/未跟踪文件，未提交、未委派、仅离线/临时目录/受保护定向测试；未连接 ART/反馈目标，未写 `~/.digital_scope` 或现场库）：

- **查询有界**：`scope/history/query.py` 的 `items` 改为按月 SQL `GROUP BY` 聚合；`series`/`summary`/`export.csv` 改为按月过滤、月所有权去重、逐行流式读取与有界聚合/两遍归并；CSV 行数上限在流式读取中立即 413；保持跨月去重、定义/段/缺口/极值/加权方差语义。回归覆盖 30 路×300 点列表/选区内存峰值、CSV 早期限额与跨月重复行去重。
- **失败与溢出解释恢复**：`scope/history/store.py` 在首批或定义/反馈变化批写失败、写队列溢出丢批时保存有界解释上下文（定义/反馈/设备，不含统计点/种子），下一批自动随同写入；`unsaved_*`/`lost_*` 仍可见。回归覆盖首批失败、换窗定义批失败与队列溢出后恢复。
- **反馈会话与提交边界**：`feedback_states` 增加可选 `session_id` 列与 `meta.session_last_commit_utc:<session_id>`；查询按 `(worker_id, session_id)` 隔离、跨月同会话可连续、开放区间只到可靠已提交观察边界（旧库回退月 `last_commit_utc` 且缺列可读，写入旧库仅追加可选列），不以查询终点虚构运行；回归覆盖跨会话隔离、异常开放边界、跨月连续及旧库读写。
- **月界与迟到帧**：`scope/history/recorder.py` 的 `_tick`/停止路径先消费按采集时间归属的旧月积压再滚月；封口后才到的旧月帧显式记 `queue_drop`（details `reason:"late_frame"`、`acquired_at_utc`）而非静默改到新月；回归覆盖月末积压归属、迟到显式标记与跨月种子/封口。
- **周期范围与缓存硬界**：`scope/history/config.py` 明确支持范围 `interval_seconds` 0.05–3600 秒、`flush_interval_seconds` 0.02–86400 秒（保留 5/600 独立可配及小数/不整除）；记录器关闭区间/待写记录阈值 8,000、单次空区间展开上限 1,024（超出显式 `gap_collapsed`）、丢弃/延迟/缺口/序号/revision 缓冲及写入恢复上下文均有上限。回归覆盖越界配置拒绝与最小周期+大间隔缓存有界。
- **5s 真实最终 schema 校准**：`scripts/history_benchmark.py --calibrate-5s` 在临时目录用真实最终 DDL/写入线程写 5s 点并在退出前删除；1 小时采样结果（非整年、非长期验收）：

| 配置 | 采样点数 | DB 字节 | 每点字节 | 年点估算 | 年容量估算（十进制 GB / GiB） | 查询峰值 MiB（items / series 1200 / series 50 / summary） |
| --- | --- | --- | --- | --- | --- | --- |
| 30 路×5s | 21,600 | 6,881,280 | 318.58 | 189,216,000 | 60.28 / 56.14 | 0.07 / 30.44 / 2.26 / 0.15 |
| 50 路×5s | 36,000 | 11,509,760 | 319.72 | 315,360,000 | 100.83 / 93.90 | 0.11 / 49.71 / 3.67 / 0.18 |

校准写入耗时 1.44 s / 1.48 s（临时目录内合成负载，非真实磁盘；查询峰值在 `tracemalloc` 下测得，受 `max_points` 输出点数约束，不是 30 天 25.9M 行全库实测）。文档同步 [HISTORY_SPEC](../specs/HISTORY_SPEC.md)、[方案](../project/MEASUREMENT_HISTORY_PLAN.md)、[实现约定](../project/MEASUREMENT_HISTORY_IMPLEMENTATION.md)、[环境指南](../guides/ENVIRONMENT.md)、[前端说明](../../frontend/README.md) 与根 README 容量估算。

**本轮定向验证（Windows；项目 `.venv`；离线运行器、独立临时目录、未运行全量）**：

| 范围 | 结果 |
| --- | --- |
| 历史分类 | `python -X utf8 -m scripts.run_offline_tests --group history` → **176 passed, 1 warning in 74.47 s**（recorder 68、viewer 66、integration 8、e2e 34；唯一 warning 为既有 Starlette TestClient/httpx 弃用提示） |
| 相邻配置与工具 | `--group config` → **17 passed in 0.65 s**；`--group tooling` → **9 passed in 0.45 s** |
| 5s 校准 | `python -X utf8 -m scripts.history_benchmark --calibrate-5s --channels 30 50 --sample-hours 1 --json` → 两个配置完成、临时目录清理、`stop_confirmed=true`、items/summary 点数与写入点数一致 |
| 文档与差异 | `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1` 通过；`git diff --check` exit 0（收尾结果见下） |

**未验证边界**：未运行 `--full`/裸 pytest/全部 tests；未做真实 ART/反馈目标、现场历史库、真实慢盘/磁盘满/断电或长期容量验收；未写整月/整年 30/50 路全量库，查询仍未在 30 天 25.9M 行全库上实测（仅流式结构与采样峰值/内存回归）；未修改前端源码，未复跑 Edge 浏览器 smoke（仅同步前端 README 语义说明）；校准临时目录内文件已清理，不保留现场证据。

## 2026-12-23 长期测量记录与独立只读回放（工作树，离线/临时目录/合成数据）

基线为 `codex/vue` 的 `bac774cbb5587532079ce2076b6e39bd28709ba1`，在第二阶段与桌面改版未提交工作树上新增首版长期测量记录与独立只读回放。需求见 [长期测量记录方案](../project/MEASUREMENT_HISTORY_PLAN.md)，行为契约见 [历史记录规范](../specs/HISTORY_SPEC.md)，实现约定与实现后核对见[首版实现约定](../project/MEASUREMENT_HISTORY_IMPLEMENTATION.md)；本轮工作树改动（含未提交文件）均保留。

- **后台记录与存储**：新增 `scope/history/`（`config/schema/store/recorder`），由 `ScopeApplication` 管理 `HistoryRecorder`，经既有 `frame.fitted`/`measurement.status`/`feedback.status`/`device.status` 订阅（独立容量：fitted 1024，其余 64；不新增 topic）。每路生效标量/Ratio（含无订阅、多 Worker 共用、暂停反馈）按 UTC 对齐区间在线统计均值、总体标准差、min/max 及时间、有效/无效计数、`invalid_reasons`/`plateau_exceeded` 与 `gap_flags`；按 UTC 自然月写 SQLite `history-YYYYMM.db`（WAL + `synchronous=FULL`，schema version 1，`definitions` 以 `session_id` 参与主键），保存定义事件、反馈状态区间、设备事件、缺口与月初种子；应用重启/代次/来源/时钟跳变/离开采集状态分段；统计行不跨月。`history-recorder`/`history-writer` 为独立线程，写队列/缓存有界、失败重试、溢出丢最旧排队批次与退出尾段封存见契约；记录失败仅进入状态/日志，不改变实时许可。
- **配置与集成**：`history` 顶层段并入 `validate_config_document`/`SettingsStore` 与 `config/default_config.json`（默认 `enabled:true`、`interval_seconds:5`、`flush_interval_seconds:600`，不写 `directory`）；`scope.main` 启动时读取一次，读取/校验失败只禁用记录并记日志；`--mock` 不构造记录器、不建目录/库（`state.history.reason="mock"`）；`ScopeApplication` 未显式 `history_config` 默认 `not_configured` 且不读真实用户目录。`MeasurementStatus` 增加与 `tag_versions` 同锁发布的 `specs` 与 `timestamp` 加性字段；`EventBus.subscribe(..., maxsize=)` 仅覆盖单订阅容量。`GET /api/state.history` 暴露契约字段与附加诊断字段（含 `frames_seen`），既有 `/api/state` 字段不变。
- **独立只读回放**：`python -m scope.history_viewer` 独立进程/回环端口（默认 `127.0.0.1:8001`；`--directory/--host/--port/--static-dir`，`--port 0` 由系统分配），只导入 `scope.history.viewer`/`query` 与只读配置，不导入或启动 `ScopeApplication`、设备、反馈、RPyC、实时 Web，不创建记录器/线程、不写历史库。`/api/history/meta|items|series|summary|export.csv` 提供跨月查询、定义（`session_id` 区分重启后重复版本号）、加权合并方差/极值、版本/会话/分段/gap 断线、缺口与反馈/设备事件裁剪、选区统计、CSV 导出及 400/404/405/413/503/500 错误语义；只读 `mode=ro`，不改库、不建目录、不建 WAL/SHM。
- **独立回放前端**：新增 `frontend/history.html`、`frontend/src/history/**`、`frontend/scripts/history.mjs` 与真实 viewer+Edge 验收脚本 `frontend/scripts/history-e2e.mjs`；`frontend/README.md` 历史章节见 `#独立回放测量历史`。Vite 多入口同时输出 `index.html` 与 `history.html`（历史入口资源 `assets/history-*`，既有入口与共享 chunk 保持 `assets/index-*`）；lead 已整包同步 `frontend/dist`。页面只调用 `/api/history/*`，不请求 `/api/state`、`/api/feedback`、`/api/stream`、不建 WebSocket、不发送写请求；提供只读标注、最后提交时间与浏览器显示时区、快捷/自定义范围、测量多选、跨月、共享 x 轴缩放/平移/重置、悬停/固定游标、均值/min–max 包络/±1σ/目标线/反馈状态/故障标记/缺口图例、按游标查看生效定义、拖拽选区统计与 CSV 导出。
- **测试入口**：`scripts/run_offline_tests.py` 新增 `history` 分类（`test_history_recorder.py`、`test_history_viewer.py`、`test_history_integration.py`、`test_history_e2e.py`），并把 `history-recorder`/`history-writer` 纳入 `RUNTIME_THREADS`；`tests/test_offline_tests.py` 更新分类映射、线程与选择断言；新增 `scripts/history_benchmark.py`（短时合成负载）与 `frontend/scripts/history-e2e.mjs`（真实只读查看器 + Edge）。lead 在 e2e 末尾新增永久回归 `test_viewer_reads_committed_data_while_recorder_is_still_running`（记录器运行中查看器读已提交数据，后续提交刷新可见；不要求停止/强制 flush）。
- **文档**：新增 [HISTORY_SPEC](../specs/HISTORY_SPEC.md) 并设 `active/canonical`；同步更新 [方案](../project/MEASUREMENT_HISTORY_PLAN.md) 与[首版实现约定](../project/MEASUREMENT_HISTORY_IMPLEMENTATION.md)（`proposed → active`，保留首版接口/存储/分工记录与实现后核对）、文档导航、[架构](../project/ARCHITECTURE.md)、[EventBus 规范](../specs/EVENTBUS_SPEC.md)、[环境指南](../guides/ENVIRONMENT.md)、[回归职责](../guides/REGRESSION_TESTS.md)、[技术栈](../project/TECH_STACK.md)、[路线图](../status/ROADMAP.md)、NOW、ACTIVE_TODO、根 [README](../../README.md)、[AGENTS](../../AGENTS.md)；`frontend/README.md` 历史章节由 C 补齐。

**本次实际验证（2026-12-23，Windows；项目 `.venv` Python 3.11.13；离线/临时目录/合成数据；未连接真实 ART/反馈目标，未写 `~/.digital_scope` 或现场历史库）**：

| 范围 | 输入与结果 |
| --- | --- |
| 历史定向（lead 最终执行） | `python -X utf8 -m scripts.run_offline_tests --group history` → **166 passed, 1 warning in 42.58 s**（唯一 warning 为既有 Starlette TestClient/httpx 弃用提示；4 个模块：recorder 60、viewer 64、integration 8、e2e 34；含 lead 新增的 `test_viewer_reads_committed_data_while_recorder_is_still_running`；真实 recorder→writer→SQLite→只读 viewer 端到端、跨月/重启/缺口、只读与独立参考算例）。此前 165 passed（45.07 s / 37.72 s）为新增该用例前结果。 |
| 相邻定向（lead 最终执行） | `--group application --group web --group config --group tooling --group phase2 --group measurement tests/test_event_bus.py tests/test_feedback_manager.py` → **195 passed, 1 warning in 36.98 s**。A 另报 recorder 相邻 runtime/config 10 个文件 **166 passed, 35.99 s**；B 另报 viewer+integration **72 passed, 12.15 s**、`test_application.py`+`test_web.py` **35 passed, 15.00 s**。 |
| 运行器工具与文档治理（本 Agent 执行，收尾复跑） | `--list` 列出 16 个主分类（含 `history` 4 个模块）；`--group tooling` → **9 passed**（多次复跑 0.13–0.19 s）；`git diff --check` exit 0；`scripts/validate_doc_governance.ps1` → `Document governance OK: 2 root control documents, 32 governed Markdown files, 0 non-Markdown assets, 10 active canonical scopes`。 |
| 短时合成负载（E 执行，lead 转报） | `scripts/history_benchmark.py`，短时合成：30 路 150 帧 → 4500 有效、120 点、库 114,688 B、lost=0、发布 mean 0.0268 ms、stop 0.0287 s、线程退出 True；50 路 → 7500 有效、200 点、库 151,552 B、lost=0、发布 mean 0.0493 ms、stop 0.0193 s、线程退出 True。仅短时合成，不是长期性能/容量验收。 |
| 前端最终构建（lead 执行） | Node v26.15.0、npm 11.21.3、系统 Edge 无头。最终构建 `npm --prefix frontend run build -- --outDir C:\Users\79262\AppData\Local\Temp\scope-history-final-build-10061694` 通过（vue-tsc 无错误；60 modules；vite 1.01 s）：`index.html` 1.53 kB、`history.html` 1.48 kB、`assets/history-Dx_TvtyI.js` 83,330 B、`assets/history-faKpatWk.css` 22,045 B、`assets/index-Bm92LtMu.js` 293,663 B、`assets/index-j2NbuOp4.js` 71,100 B（共享 chunk）、`assets/index-C8RTqNGm.css` 59,776 B。已整包同步 `frontend/dist`（保留旧资源；新 `index.html` 引用 `index-Bm92LtMu.js` + 共享 `index-j2NbuOp4.js`；`history.html` 引用 `history-Dx_TvtyI.js` + `history-faKpatWk.css`）。C 另报 `npm --prefix frontend run typecheck` exit 0（约 2.7 s）。 |
| 回放前端浏览器检查（最终 dist，lead 执行） | `node frontend/scripts/history.mjs` → **236 项断言通过**，进程 17.53 s（脚本报 16.6 s），截图目录 `scope-history-8vEWd9`；合成只读 API 覆盖空/多图/跨月/目标/6 类缺口/缩放/游标/定义/选区/CSV+413/错误态/主题，47 次 API 全 GET 仅 `/api/history/*`，无实时接口/WS/写请求。`node frontend/scripts/desktop.mjs` → 通过 14.4 s，截图 `scope-desktop-33Us2v`（多入口未破坏实时入口）。`node frontend/scripts/history-e2e.mjs --dist frontend/dist` → **91 项断言通过**，7.22 s，截图 `scope-history-e2e-Dy2Dp4\shots`：真实只读 viewer 子进程 + 独立跨月 SQLite 夹具 + 真实构建 + Edge 无头，覆盖跨月/会话同号归属/选区独立对账/CSV/只读库字节+mtime+条目不变/无实时请求/WS/pageerror。默认静态入口 `python -m scope.history_viewer --directory <空临时目录> --port 0` 实测 `/` 返回 `history.html`、`/api/history/meta` ok（默认 `frontend/dist` 已含 `history.html`），不触碰 `~/.digital_scope`。C 另报在独立临时构建上的真实 viewer 联调 70 项断言通过（临时库 `scope-history-real-de5ac054`）。 |
| 实时入口回归（最终 dist，lead 执行） | `npm --prefix frontend run smoke` → **632 项断言全部通过，48.81 s**（最终多入口构建后的实时入口 + 隔离 `--mock --no-rpyc` 服务；临时目录 `scope-vue-smoke-whDSbA`）；覆盖启动恢复、设备 test/retry/故障、完整测量/趋势/平台告警、反馈 CRUD/resume、配置保存/恢复、WS 断连与布局/无障碍，证明新增 `history` 状态字段与多入口构建未破坏既有实时流程。 |

**未执行与证据边界**：以上均为离线/临时目录/合成数据、合成 API 页面检查或真实只读 viewer + Edge（离线夹具）检查，不替代真实 ART 采集、真实反馈目标、长期真实负载/容量、真实磁盘满/断电或现场验收；未运行 `--full`、裸 pytest 或全部 tests，未连接真实 ART/DAC/反馈目标，未写 `~/.digital_scope` 或现场历史库。**本轮不声明全量基线通过、长期性能或实机验收通过；未完成事项见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。**

## 2026-12-23 桌面页眉与导航（工作树）

基线为 `codex/vue` 的 `49f96bbcef034501890a6461e8aae810a3098fa6`。在已有桌面工具页的未提交工作树上调整 Vue 导航、标题、样式、静态入口和定向浏览器检查。主视图“反馈监控”“波形诊断”右侧依次为“采集设置”“测量编辑”“反馈任务管理”“配置文件”。状态计数预告下一项，点击只定位任务。操作路径见[前端说明](../../frontend/README.md)。

本轮验证使用 Windows、Node 26.15.0 和无头 Edge 159。耗时含命令启动。

| 范围 | 输入与结果 |
| --- | --- |
| 前端检查与构建 | `npm --prefix frontend run typecheck` 通过，5.01 s。`npm --prefix frontend run build -- --outDir <独立暂存目录>` 通过，50 模块，6.79 s。保留原静态资源，`frontend/dist/index.html` 引用 `index-yTZ4hKAC.js` 和 `index-C8RTqNGm.css`。 |
| 最终静态入口 | `node frontend/scripts/desktop.mjs` 通过 67 项，17.45 s。回环地址拦截请求，1、3、30 个任务及 8 小时合成数据，覆盖四种常用桌面尺寸、2524 像素宽页眉、30 项暂停时循环定位、计数变化时入口位置、工具标题与返回、明暗主题和跨页联动。临时截图目录 `scope-desktop-gZdi0Q`。 |
| 补充布局检查 | 对暂存产物注入合成数据，五类状态计数各 10 项同时显示。在 1080 至 2524 像素间选取 14 种桌面宽度，页眉无重叠、截字或溢出。另核对四个工具页标题和从工具页定位暂停任务，合计 4.65 s。 |
| 现有本机模拟服务 | 独立浏览器会话以 1683×930、1.5 倍像素密度打开最终入口，2.82 s。只读取同源静态资源、状态、配置、反馈和显示流。30 个任务均已暂停，提示与点击定位均指向 `w1`，可从反馈任务管理返回监控页。无写请求。 |

本轮只改桌面界面及相应验证和说明。未重启服务，未执行后端全量回归、未接入 ART 或真实输出。下文保留此前各轮的入口和验证记录。

## 2026-12-23 桌面工具页接入（页眉调整前的工作树）

基线为 `codex/vue` 的 `49f96bbcef034501890a6461e8aae810a3098fa6`。在已有第二阶段和桌面双页的未提交工作树上更新 Vue、样式、静态资源、浏览器用例及说明。本轮沿用现有 Python 服务、接口、配置语义与输出许可路径。

- 设备、测量、反馈设置、配置、多路趋势和运行详情接入同一工作区。返回原页保留通道与草稿，切页重新锁定窗口。运行详情与测量页共用当前匹配帧及帧龄。设备测试、重试、应用分别保留回执。配置页预览待恢复的任务列表，区分显式清空与未指定列表。
- 反馈设置按实时 Worker 建立可搜索的索引，右侧查看单个任务的状态、近 60 秒订阅测量、PID 与目标。状态未知时关闭旧确认，保留草稿。任务、测量、波形与总览可互相定位。生效测量有多个订阅时可指定 Worker。多路趋势支持同帧读数、筛选、单独显示与定位。
- 当时入口 `frontend/dist/index.html` 使用 `index-CtMOiyg4.js`、`index-DK_kFLu2.css`。为保留原有未跟踪资源，先在独立目录构建，再同步入口和本次引用的文件。桌面使用路径见 [前端说明](../../frontend/README.md)。

本轮验证使用 Windows、Node 26.15.0、系统 Edge 无头模式，时间含命令启动。

| 范围 | 输入与结果 |
| --- | --- |
| 前端检查 | `npm --prefix frontend run typecheck` 通过，17.12 s。`npm --prefix frontend run test:observations` 通过 7 项，8.60 s，含时间裁剪、缺测、目标变化与波形取值。 |
| 构建 | `npm --prefix frontend run build -- --outDir <独立暂存目录>` 通过，50 模块，18.56 s。 |
| 最终静态入口，合成测量 | `node frontend/scripts/desktop.mjs` 通过 63 项，26.94 s。拦截页面请求，使用 1/3/30 个任务和 8 小时合成数据，检查四种桌面尺寸（1280×720、1366×768、1440×900、1920×1080）、明暗主题、跨页草稿、窗口及多订阅联动、未知状态下关闭放行确认、趋势定位、帧号更新、迟到帧与版本切换。临时截图目录 `scope-desktop-DyaNQp`。 |
| 最终静态入口，隔离模拟服务 | `node frontend/scripts/smoke.mjs` 通过 632 项断言，66.36 s。项目 `.venv`、离线守卫、`--mock --no-rpyc`、独立临时配置和回环随机端口，覆盖启动只读、设备操作与故障、测量/趋势/平台告警、反馈编辑和确认、并发版本及超时、保存与恢复。临时目录 `scope-vue-smoke-IcgUpQ`。 |

本轮只修改前端及相邻测试与说明，未运行 Python 全量回归、连续 8 小时实测、真实 ART 采集或 DAC/RF 输出。下方各节保留改版前的证据。

## 2026-12-23 桌面反馈总览、示波诊断与反馈编辑复核（工具页接入前的工作树）

基线为 `codex/vue` 的 `49f96bbcef034501890a6461e8aae810a3098fa6`，包含此前未提交的第二阶段实现和本次工作树修改。下节保留桌面改版前的证据。

- **默认页为反馈总览**。按服务端顺序显示，16–30 项分两列。状态、目标、实收值取当前反馈投影。偏离和波动用浏览器近 60 秒的有效测量显示点计算，初始电压观察线为 10 mV 和 3 mV，可分别调整或关闭。页面不会据此判定设备健康、是否锁定或是否准许输出。
- **实验趋势**按本页接收时间保留最近 8 小时和边界分钟，可选 1、4、8 小时，点取历史分钟查看秒均值。无效读数或目标变化会中断近窗统计。切页继续记录，刷新清空，断线时段不能补录。长图显示当时目标，主图只显示当前帧。
- **示波诊断**按生效标签联动主图、两块固定小屏、一块预览屏、测量行和订阅任务。多订阅保留选中 Worker，Ratio 显示两个标量来源。主图支持时间点和区间查询，游标近似值取自抽取后的 Web 显示点。操作见 [前端说明](../../frontend/README.md)。
- **反馈编辑**在同一 Manager 生命周期内防止删除或批次移除后同名重建复用旧版本。合并编辑只有在 PID 确认且重读版本精确递增 1 后才继续提交目标。PID 已确认后，目标未发送、被拒绝、结果未知分别提示，锁定原表单等待显式重读。写操作不重试。没有新增后台接口、EventBus topic、持久化或输出许可路径。

本轮验证均在 Windows 本机完成，测试使用临时用户目录、工作目录或纯合成输入。

| 范围 | 结果与输入 |
| --- | --- |
| Python 离线定向 | 项目 `.venv` 运行 `python -X utf8 -m scripts.run_offline_tests --group phase2`，34 passed，29.36 s。反馈变更另做相邻节点定向检查，27 passed，5.08 s。两组覆盖有交集，各有 1 条既有 Starlette/httpx 弃用提示。 |
| 前端 | Node 26.15.0，`npm --prefix frontend run typecheck` 通过，4.81 s。`npm --prefix frontend run test:observations` 通过 7 项，Node 测试约 0.15 s，含 10 小时合成时间裁剪、无效与单个样本、目标变化及不等距取值。 |
| 构建 | `npm --prefix frontend run build -- --outDir <独立暂存目录>` 通过，47 模块，6.47 s。为保留原有未跟踪资源，校验暂存结果后同步到 `frontend/dist`。入口引用 `index-CxFuXYQ2.js` 和 `index-fOQTeyOr.css`，已逐文件核对。 |
| 真实浏览器，合成测量 | 最终入口运行 `node frontend/scripts/desktop.mjs`，34 项通过，6.58 s。Edge 无头，拦截页面请求，单页 1/3/30 个任务、8 小时合成序列，1280×720、1366×768、1440×900、1920×1080，截图目录 `scope-desktop-aaD9Gm`。 |
| 真实浏览器，回环模拟服务 | `node frontend/scripts/smoke.mjs`，628 项断言通过，约 54.59 s。Edge 无头配合项目 Python、离线守卫和 `--mock --no-rpyc`，覆盖启动只读、设备/测量/趋势/反馈/配置恢复、并发版本冲突及目标执行后回执超时。临时目录 `scope-vue-smoke-C4xQoD`。 |

没有运行 Python 全量回归、连续 8 小时负载、真实 ART 采集或 DAC/RF 输出。上述结果只覆盖离线逻辑、浏览器布局和隔离的模拟服务。

## 2026-12-23 第二阶段功能补齐与集成复核（工作树，离线/回环/构建/浏览器 mock）

本节记录桌面改版前的第二阶段工作树。下方 2026-12-22 第一阶段记录与更早日期保留当时行为与证据。第二阶段已实现设备 test/retry 与故障提示、完整标量/Ratio/窗口/趋势/平台告警、反馈完整编辑与启动/显式配置恢复，并已完成 lead 最终集成复核：后端定向/相邻回归通过、最终构建通过、真实 Edge 浏览器隔离 mock 在项目环境与全新无 Qt 临时 venv 均 609 项断言通过；[ACTIVE_TODO](../status/ACTIVE_TODO.md) 第二阶段项已勾选。当前版本仍不是现场可替代版本，实机/性能/发布项保持未完成。

- **设备命令与故障**：`scope/web.py` 新增 `POST /api/device/test`（与 apply 同 body，经 `ConfigControl` action=test；`test_passed` 不提交配置、不改变 `generation`/`config_revision`；`--mock` 返回 `mock`、ok=false）与 `POST /api/device/retry`（body 精确 `{}`，action=retry；核心用最后已生效配置，不读草稿；`--mock` 返回 `mock`、非故障上下文 `invalid`）。Vue 设备页提供 test/retry 独立回执、故障非模态区与提醒栈（同 `instance_id + incident_id` 去重、新故障再提示、状态未知不当作恢复）、人工重试/测试入口；retry 不是暂停/继续，`request_stop` 仍为单向退出。
- **反馈 Web 接口**：`GET /api/feedback` 从 Manager 当前 worker 对象读取完整编辑数据（`worker_id`/`measurement_key`/`status`/`pid_revision`/`pid_config` 10 项/`target`）；新增 `POST /api/feedback/workers`、`PUT .../{id}/pid`、`PUT .../{id}/target`（`target:null` 显式移除、`expected_pid_revision` 执行期校验、更新后暂停待人工恢复）、`POST .../{id}/pause|resume`、`DELETE .../{id}`、`POST /api/feedback/batch`（`expected_measurement_revision` 整批原子、保留旧 worker）。全部写操作经共享 `FeedbackControl`；统一 7 字段响应（200/503 无 `outcome`，仅 504 带 `outcome:"unknown"`/`error_code:"wait_timeout"`）；`resume` 只是人工放行请求，不授予许可；Manager 的 PID/目标统一校验覆盖 add/update_pid/update_target/load_batch，旧版本拒绝且不改 worker。健康 ART 上经控制面直接新增的真实目标沿用 Manager 既有 `add_worker(require_resume=False)` 规则；启动/显式恢复与目标更新后的真实目标保持暂停。
- **配置恢复编排**：`ScopeApplication` 新增 `settings`、`restore_config_on_start=False`、`restore_timeout_s=10.0`；`scope.main` 以 `restore_config_on_start=True` 并与 Web 共用 `SettingsStore`。启动恢复与 `POST /api/config/restore` 只恢复 `measurements` + `feedback_workers`（不应用 `device`、不打开设备、不等待帧、不写文件；启动恢复只读配置）；只有测量 `applied` 且取得实际 `status.revision` 才提交 `load_batch(expected_measurement_revision=实际 revision)`；失败/超时/取消不投递反馈、反馈失败保留原任务；新恢复或手动反馈写操作在恢复锁内取消未投递旧恢复，旧恢复不覆盖新状态；真实目标恢复保持暂停、不创建 sender。`state.restore` 只读 DTO 暴露 `restore_id/source/phase/outcome/message/measurement_revision`；不新增 EventBus topic，WS 不单独推送（仅初始/既有状态事件携带），前端在 `applying_*` 期间 250 ms 有限轮询（最多 60 次/约 15 s）。`feedback_workers` 缺失跳过并保留现有任务、显式 `[]` 提交空批次清空；`applied`/其余失败终态为 HTTP 200（ok:true/false），仅 `unknown` 含超时为 504；每阶段 `restore_timeout_s` 与 Web `action_timeout_s` 为两层。
- **Vue 第二阶段界面**：完整 Vpp/Vmax/Vmin/Mean/Ratio 草稿与 11 字段完整快照、Mean 平台检查（百分比→比例）；窗口选择/定位/默认锁定/选中解锁拖动与数字单次提交/缩放平移恢复；固定通道色、半透明窗口/题注、读数配对；平台告警（当前匹配快照 `exceeded`、同 tag 30 秒去重、不暂停反馈、不清测量值、旧快照不提醒）；原生 Canvas 趋势（每 tag 3,600 点、≤600 点极值抽取、图例显隐、换代/改定义清理、仅内存显示）；反馈实时卡片+完整编辑/新增/编辑/暂停/人工确认 resume/移除/确认对话框；显式草稿恢复与启动恢复状态/轮询；未知不自动重试。反馈表单保留旧 Qt 输入范围提示/校验（preset ±1000、Kp/Ki/Kd ±10000、i_limit/output_limit/deadband 0–1000、DAC scale ±1000 等），非 DAC 真实链路选择 Ratio 时显示非阻断链路提示（`feedback-ratio-chain-warning` / `feedback-edit-ratio-chain-warning`）；两者仅为前端提示/校验，业务合法性仍由 Manager 裁决。
- **测试与运行器**：新增 `tests/test_phase2_web.py`、`tests/test_phase2_restore.py` 与共享夹具 `tests/phase2_support.py`；`scripts/run_offline_tests.py` 新增 `phase2` 组；`tests/test_offline_tests.py` 更新映射断言；`frontend/scripts/smoke.mjs` 已按第二阶段流程重写并整跑通过两次（设备 test/retry/故障、完整测量/趋势/平台告警、反馈 CRUD/确认 resume、启动/显式恢复）。未改全量授权规则、未新增线程类别。
- **文档**：同步更新 ARCHITECTURE、EVENTBUS_SPEC、FEEDBACK_SPEC、ENVIRONMENT、REGRESSION_TESTS、FEEDBACK_RPYC、ART_ACCEPTANCE、VUE_MIGRATION_PLAN、TECH_STACK、README、AGENTS 与 frontend README；第二阶段待办与实机/发布项保持未完成。

**本次实际验证（2026-12-23，离线/回环/构建/浏览器 mock；未连接真实 ART/目标、未触碰 `~/.digital_scope` 或现场 logs/证据）**：工作树基线 `49f96bbcef034501890a6461e8aae810a3098fa6`（`codex/vue`），以下为实际执行的定向范围与结果，不是完整回归或实机验收：

- 后端最终定向（tests-p2 在仓库根用 `.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests` 实际执行，隔离临时目录/回环/mock、无真实硬件）：`--group phase2` → **33 passed, 1 warning in 44.03 s**（进程外约 46.5 s；唯一 warning 为既有 Starlette TestClient/httpx `StarletteDeprecationWarning`）；其中 `tests/test_phase2_web.py` **17 passed, 1 warning in 19.44 s**、`tests/test_phase2_restore.py` **16 passed, 1 warning in 17.92 s**；`--group tooling` → **9 passed in 0.55 s**；相邻旧回归 `tests/test_application.py tests/test_web.py tests/test_feedback_command_worker.py tests/test_feedback_manager.py tests/test_offline_tests.py tests/e2e/test_web_flow.py` → **79 passed, 1 warning in 31.81 s**；`--group feedback --group feedback-safety` + `test_device_manager` 两个 retry/显式 mock apply 节点 → **139 passed in 3.36 s**。此前 backend-p2 实现自验另运行 `--group feedback` 93、`--group feedback-safety` 44、`test_application.py` 6、`test_feedback_rpyc_server.py` 30、`test_web.py` 35、`test_measurement_control.py` 66、`--group remote` 43 passed；并用临时脚本以默认配置验证启动恢复：16 条 measurements 生效、`w0`（真实目标 ad9910）保持 paused、设备 stopped、无用户文件写入、恢复 applied。测试过程中发现并修复 `ScopeApplication` 未定义 `_restore_timeout_s` 导致恢复 AttributeError 的缺陷（现统一 `restore_timeout_s`，Web 超时调 `expire_restore`），修复后上述测试全部通过；当前无已知后端缺陷。
- 前端（frontend-p2 在 lead 竞态修正前构建上的验证）：`npm run typecheck` exit 0（`vue-tsc --noEmit`，8.62 s，无错误）；`npm run build` exit 0（20.52 s 总耗时，其中 vite build 4.23 s）。当时产物：`frontend/dist/index.html` 1482 B（gzip 0.99 kB）、`assets/index-C73CvNE6.js` 347394 B（gzip 109.59 kB）、`assets/index-DYAz4FIU.css` 41102 B（gzip 8.75 kB）。frontend-p2 用真实 Edge headless + Playwright-core 对当时构建与隔离 mock 后端（`--mock --no-rpyc`、临时 `USERPROFILE`/workdir、动态端口 18081、临时配置为无目标 `w0`；结束后停止并删除临时目录；console/pageerror 均为 0）执行 6 段受控浏览器验证，**共 115/115 断言通过**：check2 19/19（apply mock→simulating/读数、窗口拖动仅预览/无中途 PUT/松开恰好一次完整 11 字段快照、revision 递增、趋势未改 tag 保留/改定义重置、图例显隐）；check4 41/41（`GET /api/feedback`+state 合并、新增 w1/暂停/无目标 resume、PID-only 编辑与打开时 revision、外部先改 rev 后旧版本 submit 被拒且运行时不变、reload 后成功、target none↔DAC(127.0.0.1:1) 均确认+暂停+rev 递增、移除确认、真实目标 add 风险提示、mock 下目标 resume 被核心拒绝并显示原因、卡片保持 paused）；check5 29/29（故障 `requires_attention`/`incident_id` 注入：区域+去重告警、同 incident 不追加、新 incident 追加、dismiss 只删提醒、新帧不清故障、恢复清空；retry 请求体精确 `{}` 且 mock 如实显示未成功；范围校验错误无请求；Ratio 链路提示；显式恢复 applied、不应用 device/不改保存文件、按草稿生效并恢复 config w0；显式 `[]` 保存/回读/恢复清空 workers 且不回退）；check6 8/8（`applying_measurements`→250 ms/60 次上限有限轮询→`applied` 即停、终态后不再 GET、无耗尽提示、`restore-refresh` 只读一次）；check7 9/9（选择不改变视野/隐藏通道临时显示、平台告警 2.6 s 内同 tag 不重复、含均值/Vpp/limit/窗口/继续提示、不暂停 worker/不清读数、revision 变化且不再超限后旧告警清空）；check8 9/9（`feedback-restore-note`、Ratio 新增/编辑链路提示仅在非 DAC 真实链路、编辑范围校验、无请求/运行时不变、清理）。最终 lead 构建与复核见下。
- 浏览器 smoke（tests-p2 在 lead 最终竞态修正前构建上的验证，命令 `node frontend/scripts/smoke.mjs`，真实 Edge + 真实 mock main 服务 `--mock --no-rpyc`、127.0.0.1 随机端口、临时 `USERPROFILE`/HOME/cwd，构建 `index-C73CvNE6.js`）：**609 项断言全部通过，exit 0**；两次整跑分别为 **87.90 s**（临时目录 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-kv8zIR`）与 **87.43 s**（最终复跑 `scope-vue-smoke-9PNUtX`，含 `server.log`、`screenshots\` 29 张 `01-initial-restored`…`10-mobile`、临时用户配置）；16 个 section，后端日志约 355 行，无 pageerror/console error（脚本仅忽略断连/重启期间连接日志与注入的 504 日志；后端平台超限/比值分母接近 0/误差保护跳过是模拟器数据预期日志）。覆盖：启动自动恢复终态（设备 STOPPED 未自动 apply、16 条测量生效、w0 真实 AD9910 暂停/无 sender/无输出、`state.restore` startup applied）；设备 test（当前草稿 7+10、mock 不伪成功、不改代次/配置）与 retry（body 精确 `{}`、不读草稿）；故障 WS 状态注入同 incident 去重/新 incident 再提示/关闭提醒保留故障区/故障 retry `{}`；504 未知不重试；apply；通道重连/断连恢复/旧代次+旧来源+旧 revision 过滤/null 不补 0；21 条完整快照（Mean+Vpp+Vmax+Vmin+Ratio+plateau，严格 11 字段，`plateau_rel` 7%→0.07）；业务拒绝/校验失败/重复 tag/Ratio 同引用不生效；选中 vs 定位、解锁拖动预览后恰好 1 次 PUT、数字结束恰好 1 次 PUT；趋势多 tag 累积/图例显隐/改定义 tag 清理旧历史且未变 tag 保留/换代清空重建；平台告警 30 s 同 tag 去重（页面时钟 +30 s 后再提醒）、旧 revision 不提醒、反馈 worker 保持 running、读数不变；反馈真实 CRUD（w0 恢复任务暂停、新增无目标 w1、PID 编辑、外部推进 revision 后旧 `pid_revision` 冲突拒绝且不覆盖、target 改 DAC 回环 `127.0.0.1:9` 后暂停、人工 resume 确认后 HTTP 200 ok:false/仍 paused 且显示“禁止输出”原因、`target=null`、暂停/恢复、移除与确认取消、无 active 时无法新增）；配置保存/回读/未知字段/显式 `feedback_workers=[]`；重启新实例自动恢复测量+`[]` 反馈（不应用 device）；显式 restore：`[]`（空批次 applied、不应用 device、不写文件）、有效 wR 批次（先测量 v3 后反馈 running 1/1）、非法反馈窗口 0（partial：测量 v4 已生效、旧 wR 保留、无 wBad）、504 unknown 不自动重试、cancelled 不假成功；最后显式 apply 后恢复测量直接出匹配读数/趋势；390px 响应式/无障碍。过程中 smoke 失败均定位为测试脚本时序/选择器问题并修正（错误 testid `measurement-window-lock`→`waveform-window-lock`、Node 侧 waitFor 误用 `document`、Ratio 分母均值近 0 导致读数间歇无效→改用 `smoke_vmax`、趋势清理断言在新增 12 点以上后再比较点数回退），不是该轮前端构建的产品缺陷；随后 lead 独立复核另发现并修复下述反馈刷新竞态。
- **lead 最终集成复核（2026-12-23，桌面改版前的工作树）**：独立第一次运行 smoke 在 `target=null` 后稳定复现编辑基线停留旧 `pid_revision=3`，定位为真实前端竞态：`refreshFeedbackList()` 旧请求被 watcher 新请求废弃后会提前返回，命令调用方可能用旧的 `feedbackEdit.workers` 重建编辑表单。已改为 single-flight 刷新循环：并发调用共享一个 promise，若 GET 在途又收到新请求则继续读取最新一次，所有等待者等最后数据后才 resolve，避免旧版本覆盖表单基线（`frontend/src/store.ts`）。同时修正 smoke 的事件驱动断言：平台告警注入复用页面实际最后接收的 measurement 快照，drop 窗口内同时冻结 WS state 的 `latest_fitted`（测试脚本确定性修正，不改产品读取逻辑）。最终重新构建：`npm run typecheck` 通过，`npm run build` 通过（35 modules，2.03s；`index-CnJJodbW.js` 347479 B、`index-DYAz4FIU.css` 41102 B、`index.html` 1482 B）。最终独立定向测试：`--group phase2 --group tooling tests/test_application.py tests/test_web.py tests/test_feedback_command_worker.py tests/test_feedback_manager.py tests/e2e/test_web_flow.py` → **112 passed, 1 warning in 59.14s**（墙钟 60.73s）。最终真实 Edge smoke（项目 `.venv`，`node frontend/scripts/smoke.mjs`）→ **609 项断言通过，84.45s**（临时目录 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-tcgALP`）；既有全新无 Qt 临时 venv（检查 `PyQt6/PyQt5/PySide6/pyqtgraph/qasync` 均不可发现）以 `SCOPE_PYTHON` 运行同一最终构建/smoke → **609 项断言通过，86.16s**（临时目录 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-GsqeCU`）。两者均 exit 0、无 pageerror/console error（仅忽略脚本约定的断连/注入日志）。由此第二阶段验收证据含真实浏览器与无 Qt 环境实际闭环；仍为隔离 mock，不是实机验收。
- 文档：`scripts/validate_doc_governance.ps1` 通过；`git diff --check` 通过。

**未执行与证据边界**：以上浏览器 smoke 为隔离 mock 后端与浏览器/WS 注入；启动恢复 `failed`/`cancelled` 与恢复轮询 60 次耗尽路径未在浏览器中注入（后端失败/损坏配置路径由 `test_phase2_restore` 覆盖，轮询逻辑在 store/组件中），不据此声明这些 UI 路径已浏览器实测。未运行 `--full`、裸 pytest/全部 tests；未连接真实 ART/AD9910/RTMQ/DAC/反馈目标（DAC 编辑仅用回环地址且未成功 resume；真实目标 resume 在 mock 下被核心拒绝）；未做性能对照、长跑或现场验收；未改依赖清单/锁文件与包版本。第二阶段已在既有全新无 Qt 临时 venv 中复跑上述 609 项浏览器 smoke；未重新安装新的 venv，第一阶段 venv 记录不当作第二阶段结果。

## 2026-12-22 第一阶段服务化与 Qt 删除（V1–V5，工作树，离线证据）

本节记录 2026-12-22 第一阶段状态；当前架构状态见上方 2026-12-23 节，下方 2026-12-21 及更早的日期记录保留当时行为与证据，不代表现行入口或测试清单。第一阶段 V1–V5 已完成实现、测试/依赖/文档收敛与 lead 集成复核（真实 Edge 浏览器闭环、无 Qt 全新临时 venv 可运行、最终勾选见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)）。

- **独立 Python 运行时**：新增 [scope/application.py](../../scope/application.py) 的 `ScopeApplication`，统一装配 EventBus、设备/测量/反馈服务、RPyC、异步消费者/监控/指标和后台状态锁存。`start()` 不自动应用配置、不打开 ART/模拟器、不放行真实输出；设备线程以 `ConfigWorker(auto_start=False)` 运行，首次显式 apply 才启动会话。`stop()` 幂等，按依赖关闭入口、完成回执、停止线程并等待设备释放。`scope/main.py` 改为独立服务入口（`--mock/--no-rpyc/--rpyc-host/--rpyc-port/--host/--port`，仅回环，缺前端构建资源时启动前失败）；根 [main.py](../../main.py) 只转发；`scope/__init__.py` 不导入 UI/重型模块。
- **显式 mock 与安全边界**：`--mock` 的 apply 只启动 `SimulatorDevice`，绝不构造 ART；`test`/`retry` 仍拒绝 mock 硬件访问；非 mock 首次 apply 只走受隔离替身验证的 ART 路径，失败不构造模拟器。`DeviceManager` 保留一次自动恢复、首帧确认、过期/代次/释放失败与输出许可契约；`MeasurementProcessor.state_snapshot()` 在同一把锁内返回匹配的 `MeasurementStatus` 与完整定义，`runtime.metrics` 不再要求 `ui_bridge` 字段。第一阶段不自动恢复 `feedback_workers`，无真实输出放行。
- **配置数据层**：`scope/config/settings.py` 新增 `SettingsStore`（显式注入 `user_path`/`project_default_path`），保留旧 `channels/device/measurements/feedback_workers` 可读；用户文件优先、缺失时才用项目默认；用户文件缺 `feedback_workers` 键时仅该段回退默认，显式 `[]` 保留；未知/未编辑字段保留；读取不写文件/不应用；保存原子替换并保留 `.bak`，校验/写失败不损坏旧文件；`ConfigManager` 仅保留数据方法。
- **Web 接口**：新增 [scope/web.py](../../scope/web.py) 的 `create_web_app(app, *, static_dir=None, settings=None, action_timeout_s=10.0, session_token=None)`。同源静态托管与 `GET /api/state`、`POST /api/device/apply`、`PUT /api/measurements`、`GET/PUT /api/config`、`WS /api/stream`；写请求校验 cookie+`X-Scope-Token`+Origin（无 Origin 的本地客户端允许），WS 校验 cookie/Origin 与 `channels/points/hz` 范围；JSON 严格拒绝畸形/NaN/Infinity/超长/未知字段；等待原 completion 使用 `asyncio.shield`，超时 504 `outcome=unknown`、客户端取消均不取消/提前完成核心 Future；每连接独立有界队列、线程安全合并唤醒（每条连接至多一个待执行回调）、按代次/测量版本过滤、超时关闭连接并退订。`decimate_extrema` 为独立保极值显示抽取（非有限→None、长度硬上限、不修改输入）。
- **Vue 前端与静态资源**：`frontend/` 建立 Vue 3 + Vite + TypeScript 单页应用（设备草稿/显式应用、通道选择波形、Mean 编辑、配置保存/回读、连接/结果未知提示），顶部范围/页脚按服务端 `mock` 显示准确的设备访问提示（模拟模式仅模拟器、硬件模式显式 apply 会连接真实 ART、未知模式不作安全假定），构建产物 `frontend/dist/` 由 Python 服务同源托管；缺构建资源时服务明确失败。`start.bat`/`start_mock.bat` 使用 `.venv\Scripts\python.exe`；`.gitignore` 忽略 `frontend/node_modules/` 并保留构建产物。
- **Qt 删除与依赖/脚本**：删除 `scope/ui/**`（MainWindow/UIBridge/WaveformView/MiniChart/panels/.ui）及绑定实现的测试（`test_channel_panel.py`、`test_measurement_panel.py`、`test_feedback_panel.py`、`test_device_config_ui.py`、`e2e/test_scope_flow.py`）；`scope/main.py`、`scope/__init__.py`、测试夹具、运行器均无 Qt。`pyproject.toml`/`requirements*.txt`/`uv.lock` 移除 PyQt6/pyqtgraph/qasync 与 ui extra，核心依赖加入 starlette/uvicorn/websockets；`requirements-dev.txt` 增加 TestClient 所需 httpx。`scripts/mem_profiler.py` 改为无 Qt 的 `ScopeApplication` 内存/队列/指标观察；`scripts/run_offline_tests.py` 去掉 Qt 环境与旧 ui/e2e-ui 组，登记 application/web/config/e2e-web 等分组并纳入 `feedback-rpyc` 线程审计。ART 验收脚本与核心/PID/反馈/发送器/安全测试保留。
- **测试迁移与新增**：新增 `tests/test_application.py`、`tests/test_web.py`、`tests/test_display_decimation.py`、`tests/e2e/test_web_flow.py`；改写 `test_config_manager.py` 为 `SettingsStore`/旧文件行为；`test_feedback_safety.py`、`test_feedback_rpyc_server.py`、`test_plateau_measurement.py` 去掉 Qt/ScopeApp 依赖并保留安全/协议/核心行为；`test_device_manager.py` 更新显式 mock apply 语义（apply 只启模拟器且不触 ART；test/retry 仍 mock）；`test_offline_tests.py` 校验新分类、无旧 ui 组与线程审计。删除/承接对照见 [回归职责](../guides/REGRESSION_TESTS.md#qt-删除与有效行为去向)。

**本次实际验证（2026-12-22，离线/回环，不连接真实 ART/目标、不触碰 `~/.digital_scope` 或现场 logs/证据）**：工作树基线 `aae8e5fa8c53e45dad429e1846c42fefccb965c1`，以下为实际执行的定向范围与结果，不是完整回归或实机验收：

- 运行器 `--list`：exit 0，0.23s，列出 14 个主分类（27 个测试模块）；旧 `ui`/`e2e-ui` 组已移除。
- `-m scripts.run_offline_tests --group tooling`：**9 passed in 0.14s**（墙钟 0.64s）；`--group application`：**5 passed in 1.56s**（墙钟 2.09s）；`--group web`（test_web + test_display_decimation）：**42 passed in 9.67s**（墙钟 10.15s，1 个 StarletteDeprecationWarning 提示 TestClient 的 httpx 兼容层，非失败）；`--group config`：**17 passed in 0.18s**（墙钟 0.67s）；`--group e2e-web`（真实 HTTP/WS TestClient 闭环）：**1 passed in 1.66s**（墙钟 2.26s）。
- 迁移相关核心定向文件 `tests/test_feedback_safety.py tests/test_feedback_rpyc_server.py tests/test_plateau_measurement.py tests/test_device_manager.py`：**135 passed in 3.75s**（墙钟 4.25s）；ART 验收回归 `tests/e2e/test_art_acceptance.py`：**31 passed in 10.96s**（墙钟 11.56s），确认删除 UI 未破坏验收工具/报告复核；`python -m scripts.art_acceptance --config config/default_config.json` 预检只输出 `mode=plan`、`manual_acceptance=pending`，exit 0（1.3s），未打开 ART。
- 无 Qt 导入验证：在临时 `sitecustomize` 中阻止 `PyQt6/PyQt5/PySide6/pyqtgraph/qasync` 导入后，以离线运行器执行 `--group application --group web --group e2e-web`：**48 passed in 12.74s**（墙钟 13.43s）。另在阻止 Qt 与可选组 `serial/pymodbus/usb/scipy/h5py/httpx` 的隔离进程中，以默认安装依赖（含基础 rpyc）真实运行 `ScopeApplication(mock=True, rpyc_enabled=False)`：启动保持 stopped→显式 apply→simulating、收到 fitted `Vpp=2.0565`→停止退出、线程清空，exit 0（0.78s）；`--host 0.0.0.0` 被入口拒绝（exit 2），`main.py --help` exit 0。
- 初轮 lead 集成定向复核：使用项目 `.venv` 执行离线运行器选择 `--group application --group web --group config --group e2e-web --group tooling` 及相邻核心文件 `tests/test_device_manager.py tests/test_measurement_control.py tests/test_feedback_safety.py tests/test_feedback_rpyc_server.py tests/test_plateau_measurement.py`：**235 passed, 1 warning in 25.73s**（墙钟 27.64s；warning 仅为 Starlette TestClient 的 httpx 弃用提示）。该范围覆盖本次新增服务/Web/配置/E2E 与设备生命周期、测量控制、反馈安全和 RPyC 相邻边界；未运行全量。
- 2026-12-23 审阅修正复核（3 项 P2）：① `MeasurementProcessor.state_snapshot()` 在同一锁内返回版本与完整定义，`ScopeApplication.authoritative_state()` 只使用该配对，新增并发提交一致性回归；② WebSocket 每条连接用线程安全 `_WakeCoalescer` 合并尚未处理的唤醒，至多一个待执行 `call_soon_threadsafe` 回调，新增多线程高扇出回归；③ Vue 顶部和页脚按服务端 `mock` 动态显示访问范围：mock 仅模拟器、hardware 明确显式 apply 会连接并配置真实 ART 且可能中断采集、未知不作安全假定，真实 Edge smoke 注入 `mock=false/null` 验证且全程无写请求。复核命令：`-m scripts.run_offline_tests --group application --group web --group config --group e2e-web tests/test_measurement_control.py` → **94 passed, 1 warning in 18.19s**（墙钟 18.81s）。`npm run typecheck` / `npm run build` 通过（27 modules，519ms；`dist/index.html` 1.36 kB、CSS 27.92 kB、JS 189.81 kB）。
- 前端与真实浏览器（审阅修正后）：`npm run smoke` 用系统 Edge + Playwright-core 驱动真实模拟服务（`--mock --no-rpyc`、随机回环端口、隔离临时 USERPROFILE/cwd、浏览器侧仅注入 504/拒绝/旧代次/模式状态等测试消息），**221 项断言全部通过，墙钟 31.07s**；覆盖启动只读不自动应用、mock/硬件/未知模式访问范围、完整设备草稿/显式 apply、波形与通道 WS 重连、Mean 增改删/完整快照提交/版本读数配对、配置草稿保存/回读、重启新实例回读不自动应用/显式重新应用、390px/无障碍/无控制台异常。最近临时目录 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-8CSJwX`（截图、日志、临时用户配置，不在仓库/真实用户目录）。
- 干净无 Qt 环境实际闭环：用 `.venv\Scripts\python.exe -m venv` 新建临时 venv `C:\Users\79262\AppData\Local\Temp\scope-noqt-14e62149875448079a26bbe63108fb3b`，`pip install -e .` 按基础依赖安装；检查 `PyQt6/PyQt5/PySide6/pyqtgraph/qasync` 均不可发现，`scope/application/web`、Starlette/Uvicorn/WebSockets/RPyC 可导入。以该解释器经 `SCOPE_PYTHON` 在审阅修正后再次运行同一真实 Edge 浏览器 smoke：**221 项断言全部通过，墙钟 30.88s**（临时目录 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-OnRHXf`）；这验证了“未安装 Qt 的环境实际启动→显式采集/编辑→保存→重启回读→退出清理”，仍非实机验收。未运行 wheel 安装交付或现场切换。
- 依赖/脚本：`uv lock` 成功（Resolved 28 packages；移除 PyQt6/pyqtgraph/qasync，基础依赖含 `rpyc>=5.3`、`starlette`、`uvicorn`、`websockets`），`uv lock --check` exit 0；`scripts/mem_profiler.py` 去除 Qt monkey-patch 后短时 mock 诊断 exit 0（metrics=3、latest_seq=4）；改动脚本 `py_compile` exit 0。
- 文档：`scripts/validate_doc_governance.ps1` 通过（2 根控制文档、29 份受治理 Markdown、0 非 Markdown 资源、9 个 active canonical scope）；`git diff --check` exit 0。
- **未执行**：`--full`、裸 pytest/全部 tests、真实 ART/AD9910/RTMQ/DAC/反馈目标连接、实机长跑、物理闭环验收、性能基线对照、wheel/部署安装交付。定向/离线/TestClient/浏览器 mock/干净 venv 结果不代表完整基线重新通过或硬件验收。

**证据边界**：本轮未运行 `--full`/裸 pytest/全部测试，未连接真实 ART、AD9910、RTMQ、DAC 或反馈目标；真实浏览器 smoke 与干净 venv 只覆盖隔离 mock 服务，不替代物理/实机验收，定向通过不表示全量基线重新通过。第二阶段能力与遗留缺口见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)；旧 Qt 行为与完整基线仅作为历史由 Git 与下方日期记录追溯。

## 工程原则与迁移估算更新（仅文档）

参考邻仓 orchestrator 的 AGENTS 工程原则，结合本项目补充根 AGENTS 的需求边界、Deep Module、兼容性分层、可达故障与校验五问、行为测试及离线安全要求。架构校验表和回归职责保留本项目事实与入口，不引入邻仓 SQLite/配方/站点账本假设。Vue 方案撤下缺乏实测的固定人日预算，改为首条无 Qt 编辑闭环后校准剩余工作；迁移范围与安全要求不降低。本次仅文档；文档治理、根 AGENTS 相对链接/命令静态检查及 git diff --check 通过。未执行运行时测试或实机操作，既有实现与测试基线不变。

## Vue 替换 Qt 规划（仅文档）

以下为 2026-12-21 规划阶段的历史记录：当时已创建 `codex/vue` 分支（起点 `master@c6eabe117fe05bfa8923c659c46b11bd5f5d20e7`），细化实施包 V1–V5、接口草案、状态/配置与测试迁移边界，并按最终移除 Qt 的目标重写 [迁移提案](../project/VUE_MIGRATION_PLAN.md)。该方向取代此前保留双界面的提案。**该“仅文档、运行实现仍为 Qt”的状态已被本页顶部 2026-12-22 第一阶段实现取代**；实施项见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)，本条不刷新既有测试基线。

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
- 迁移前离屏 Qt 流程（`tests/e2e/test_scope_flow.py`，已随 Qt 删除；历史）覆盖反馈新增、编辑、暂停、恢复、移除、保存加载、测量类型和时间窗变更、同一 key 读数一致、延迟回执、文件确认与设备换代。替身驱动覆盖正常等待触发、读取停滞、静默恢复、重配回滚和模拟回退。输出断言观察模拟发送器调用；其第一阶段替代见 [e2e/test_web_flow.py](../../tests/e2e/test_web_flow.py)。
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
- 第三阶段覆盖 [设备状态机与配置回执](../../tests/test_device_manager.py)、迁移前 Qt 配置应用与无帧状态显示（`tests/test_device_config_ui.py`，已删除；现由 Web/应用测试承接）和 [ART 重试与关闭](../../tests/test_art_device.py)。
- 第四阶段新增 66 项用例。将 `test_measurement_control`、`test_measurement_config_worker`、`test_measurement_panel`、`test_device_config_ui`、`test_device_manager`、`test_art_device`、`test_feedback_safety` 和 `test_feedback_isolation` 连续复跑三次，每次 **216 项通过**（9.86 s、9.53 s、10.02 s），退出前均未发现上述运行线程残留。AGENTS 中的 12 个 topic 与实际注册一致，队列容量和淘汰策略也与 EventBus 规范逐项相符。
- 第四阶段的 [测量控制回归](../../tests/test_measurement_control.py) 覆盖双队列淘汰与拒绝、并发退出、重复请求、取消等待、计算跨版本及比值依赖。离屏 Qt 测试连续移除 13 项，确认无新帧时绘图对象、图例和缓存均清空。验证进程单独加载系统微软雅黑，核对 1024×720、1366×768、1920×1080 下的测量回执与重试入口。
- 实际 EventBus 容量下并发验证测量提交共 10 轮，每轮 6 个线程各提交 80 次，4 轮中途退出。4,800 个请求各有唯一终态，132 次应用、3,681 次被后续快照替代、987 次退出中止。正常结束的每轮最终规格都匹配最后一次提交。计数受线程调度影响，仅验证拥塞时的行为。
- 使用假 ART 驱动、真实 Qt 定时器和单调时钟进行一次断流验证。默认时限 5.5 s，本次约 5.55 s 观察到 `stalled`。恢复后读数由 0.25 更新至 0.75，设备先后进入 `starting → healthy → stalled → healthy → stopping → stopped`，退出时无残留工作线程。此观察不代表实机响应时间或调度上限。
- 其他验证覆盖 [模拟器与设备输出许可](../../tests/test_feedback_safety.py)、[慢目标、无效帧淘汰与十通道隔离](../../tests/test_feedback_isolation.py)、[真实回环 RPyC 与双向 TLS](../../tests/test_feedback_rpyc_server.py)、[连接回收](../../tests/test_rpyc_pool.py)；迁移前反馈卡片测试（`tests/test_feedback_panel.py`）已随 Qt 删除。使用实际模拟器和 ART、目标设备替身，未连接 ART、AD9910、RTMQ 或 DAC，未进行跨主机或物理闭环验收。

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

迁移前新增反馈面板回归（`tests/test_feedback_panel.py`，已随 Qt 删除）覆盖用户编号 `0,2,6,7,8,9,12,13,1,3,4,5`、加载后计数器为零/六、连续占用编号及空列表；通过实际 UI 新增命令与 FeedbackCommandWorker/Manager 验证新增成功。专项 **4 passed**；完整离线回归 **221 passed in 7.47s**，使用上述项目解释器及专用临时目录命令。未连接硬件。该修复现已提交为 `ccbe2a5`，包含在上方功能基线中；该 UI 行为属第二阶段缺口。

### 比值测量与 DAC 读取回退

v0.9.2 新增 Ratio 规格、测量面板比值行、同帧标量相除及源 tag 配置持久化；无效源或近零分母通过 `invalid_reasons` 让对应 worker 暂停并显示原因。v0.9.3 在 `b_voltage` 为空时解析 DAC 的串口回显，保留原有电压限幅与发送方式。新增比值测量、面板和 DAC 解析回归随完整离线测试通过；没有新增硬件观察。具体契约见反馈和 EventBus 规范。

## 当前实现

| 范围 | 当前实现 |
| --- | --- |
| 数据面 | `RawFrame` → `frame.raw` → `MeasurementProcessor` → `frame.fitted` → `ScopeApplication` 锁存 / WebSocket 显示投影 / 反馈 |
| 控制面 | `config.change`、`measurement.specs.changed`、`measurement.remove`、`feedback.worker.command` 分别由 runtime/命令 worker 消费；Web 经共享 Control 提交（设备 apply/test/retry、测量、反馈编辑/批量、启动/显式恢复），HTTP 等待原 completion |
| 状态面 | `device.status` 和 `measurement.status` 约束输出；`ScopeApplication.authoritative_state()` 锁存状态/最新 fitted/最新 feedback/恢复状态，`scope/web.py` 生成 `GET /api/state`/WS `state` 投影（含 `restore`；`GET /api/feedback` 由 Manager 当前 worker 读取编辑数据），`runtime.metrics` 由后台周期聚合发布 |
| 采集 | DeviceManager 统一会话和配置版本，ART CONTINUOUS + TriggerDetector 软件触发帧化，保留 FINITE；服务启动/首次 apply 前保持 `stopped` |
| 恢复 | 硬件失败记录日志，设备线程自动重连一次；再次失败停止恢复并锁存人工处理，无模拟回退/自动重启。Web 提供设备 test/retry、故障非模态提示/去重；启动/显式配置恢复只恢复 measurements+feedback_workers（先测量 applied 实际 revision 再反馈 load_batch；新恢复/手动反馈取消未投递旧恢复；不应用 device、不写文件）；恢复后真实输出需人工确认 resume 并由核心许可裁决，恢复的真实目标保持暂停 |
| 测量 | 时间窗内 Vpp、Vmax、Vmin、Mean；两个标量的同帧 Ratio；Vue 第二阶段支持完整标量/Ratio/平台检查草稿、窗口选择/锁定编辑/定位、16 通道固定色、趋势与 30 秒同 tag 平台告警；显示基于权威快照过滤，前端不重算核心测量 |
| 反馈 | 共享订阅、独立单槽消费、独立 PidController、暂停仍刷新有效读数、无效输入自动暂停、误差保护、趋势自动暂停、发送失败冷却；Web 完整编辑/CRUD 与恢复只经共享 FeedbackControl，PID/目标版本与人工 resume 许可保护保留 |
| 目标 | AD9910、RTMQ、DAC 发送器；DAC B 通道 0–5 V，支持负增益/负 scale |
| 界面/入口 | `scope.main` 独立 Python 服务 + Starlette HTTP/WS + Vue 3 SPA（`frontend/`，设备/波形/完整测量/趋势/反馈/配置恢复）；Qt UI/依赖/专用脚本已删除；第二阶段已通过 lead 最终集成复核（离线/mock 浏览器），实机/发布/未关闭项见 ACTIVE_TODO |
| 配置 | `SettingsStore` 读写旧 `channels/device/measurements/feedback_workers` 草稿，原子保存/.bak；配置读取/保存不自动应用；`scope.main` 默认启动恢复只恢复 measurements+feedback_workers（`ScopeApplication` 默认关闭，不读真实用户目录） |

## 证据边界与现存差异

迁移前文档记载 AD9910 端到端实测、CONTINUOUS 真机 6 小时长跑和 mock 内存修复后 2 小时长跑。本轮未复测，且未找到随文档保存的原始日志；这些结论保留为 [历史陈述](../archive/baseline/2026-10-05_TODO.md)，不由今天的离线测试刷新。

RTMQ 的远端 `set_sideband` 接口与真实服务兼容性、DAC 设备闭环效果仍需要端到端证据；sender 单元测试不能证明物理输出。

当前实现的边界如下。

- 第二阶段已把设备 test/retry 与故障提示、完整标量/Ratio/窗口/趋势/平台告警、反馈编辑/CRUD/人工确认恢复、启动/显式配置恢复迁入 Web/Vue；反馈表单保留旧 Qt 输入范围提示/校验，非 DAC 真实链路 Ratio 显示非阻断提示（仅前端提示/校验，业务由 Manager 裁决）；旧 Qt 比值测量 A/B 自动名称等纯展示细节未复刻（见 ACTIVE_TODO）。没有自动放行真实输出的接口；健康 ART 上经控制面直接新增的真实目标沿用核心既有 `add_worker(require_resume=False)` 规则，启动/显式恢复与目标更新后的真实目标保持暂停。
- 浏览器状态/显示以 `GET /api/state`/WS 投影、`GET /api/feedback` 和原 completion 为准；超时与客户端取消只结束等待，核心命令仍可能完成，客户端须把结果视为未知并重读状态，不自动重试。TestClient/ASGI 与浏览器隔离 mock 证据都不是物理链路或实机验收证据；第二阶段浏览器 smoke 已在隔离 mock 上整跑通过，并在既有全新无 Qt 临时 venv 中复跑通过（见本节“未执行与证据边界”）。
- 应用回执确认驱动已启动采集。切换会中断采集，没有帧边界原子切换、硬件参数读回或首帧有效性保证。通讯测试单独等待新帧。
- 连续软件触发等待期间可能仍有采样块。有限模式等待外部触发时，正常返回的 DONE 等待无法区分未触发与硬件丢失触发。驱动原生调用若长期不返回，退出只能有界等待。
- 测量命令按完整快照投递，中间快照可能被替代。结果广播与最新状态的队列均有界。逐请求终态只在进程内有效，不提供崩溃重放。
- 连接池 `min_size` / `idle_timeout` 只有配置定义，没有保底连接/空闲回收实现。

详见 [活跃待办](../status/ACTIVE_TODO.md)。架构见 [ARCHITECTURE](../project/ARCHITECTURE.md)，接口见 [EventBus](../specs/EVENTBUS_SPEC.md) 与 [反馈](../specs/FEEDBACK_SPEC.md)。
