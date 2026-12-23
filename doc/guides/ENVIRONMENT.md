---
kind: procedure
status: active
scope: development.environment
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue second-stage Windows environment, Python service + Vue, Qt removed
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 环境、运行与验证

在仓库根目录运行命令。依赖声明见 [技术栈](../project/TECH_STACK.md)，最新测试结果见 [NOW](../current/NOW.md)。当前 `codex/vue` 第二阶段是**独立 Python 服务 + Vue 3 前端**（无 Qt），已提供设备 test/retry 与故障提示、完整测量/Ratio/窗口/趋势/平台告警、反馈编辑与启动/显式配置恢复；实机验收、性能对照与发布收敛仍未完成，未关闭事项见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。

## 第二阶段可用操作

1. 构建前端并启动服务（见下文“启动与停止”）。默认只监听回环，浏览器打开 `http://127.0.0.1:8000/`。**启动后设备为 `stopped`，不会自动应用 `device` 配置、打开 ART/模拟器或放行真实输出**。但产品入口 `scope.main` 默认会启动恢复已读取配置中的 `measurements` 与 `feedback_workers`（不打开设备、不等待帧；带真实目标的反馈任务保持暂停，无目标任务在模拟采集下可运行）。页面先只读读取 `/api/state`、`/api/config`、`/api/feedback` 并显示 `state.restore`；不发送写请求。`ScopeApplication(restore_config_on_start=False)` 默认不恢复，由测试/嵌入调用方显式开启。
2. 在设备表单查看/编辑设备参数（设备名、AI 通道、采样率、每帧点数、连续/有限模式等）。三个写操作语义不同：**应用配置到设备**（`POST /api/device/apply`；只有 `ok:true` 且 `outcome=applied` 表示请求的配置启动成功，进入 `simulating` 或 ART `healthy`）；**测试硬件通讯**（`POST /api/device/test`，使用当前草稿提交 action=test；只有 `ok:true` 且 `outcome=test_passed` 表示测试通过，不提交配置、不改变设备代次/`config_revision`；`--mock` 返回 `mock`、ok=false，不伪报通过）；**重试连接**（`POST /api/device/retry`，body `{}`；核心只用最后已生效配置，不读取页面草稿；仅故障/可恢复上下文接收，`--mock` 返回 `mock`，非故障上下文 `invalid`；不是暂停/继续）。三者等待回执时显示请求编号；超时/断网返回结果未知，页面重读状态，不自动重试。
3. 故障时页面显示非模态故障区域（`incident_id`、message、日志提示、人工重试/测试入口）；同一 `incident_id` 不重复提示或刷屏，新故障可再次提示，状态刷新/新帧不会消除故障。`device.state`/`message`/`requires_attention` 是权威依据，不以“没有波形”推断健康或故障。
4. 波形由同源 WebSocket `/api/stream` 显示。选择 0–3 个可见通道（最多 4 路、约 2,000 点、最高 10 Hz）；页面按设备代次/测量版本过滤旧数据。标量测量在画布显示半透明窗口/边界/题注，与测量行使用同一固定通道色；点击行或标注选择 tag，选中不改变缩放，定位按钮/双击另行缩放；“窗口锁定”默认开启，选中草稿标量行后解锁才可拖动边界/整体或改起止数字，松开/编辑结束只提交一次完整有效快照；支持滚轮缩放、拖拽平移与恢复默认视野。隐藏通道在选中时临时显示。
5. 测量列表显示已生效规格与当前读数；页面可新增/编辑/删除/清空 Vpp、Vmax、Vmin、Mean 与 Ratio，并提交完整 11 字段 `MeasurementSpec` 快照（`PUT /api/measurements` → 真实 MeasurementControl/MeasurementConfigWorker/MeasurementProcessor）。Ratio 只能引用本快照内可用标量 tag，不能自引用或相同源；Mean 可启用平台检查（`plateau_check`、`plateau_abs_v`、界面按百分比输入并提交比例的 `plateau_rel`）。只有 `applied` 才更新生效状态；旧读数/旧 revision 清理并等待新版本；未生效草稿不伪装成已生效；空列表清空全部测量。
6. 平台告警：当前配对快照 `plateau_quality.exceeded` 时显示非模态告警列表（均值/Vpp/limit/窗口/tag），同 tag 30 秒内不重复提示，提示“反馈继续运行，请核对窗口位置”；只针对当前设备代次+测量 revision，旧快照不提醒；不暂停 worker、不清除有效测量值。趋势图在浏览器内按帧累积当前有效读数（每 tag 环形缓冲约 3,600 点，绘制抽取至 ≤600 点），支持图例显隐、缩放/平移/恢复视野；设备换代清空，测量 revision 变化保留未改定义 tag、清理被移除/改定义 tag；趋势只显示、不回写、不持久化。
7. 反馈面板展示 `state.feedback` 实时状态（running/paused/idle、读数/误差、frames/跳过/合并、stop_reason、sender_error、pid_revision、目标/链路；`known:false` 不伪装空闲）与 `GET /api/feedback` 完整编辑数据。可新增（选择当前 active 测量 tag、自动生成未占用 `wN`，链路 none/AD9910/RTMQ/DAC 完整字段与默认值）、编辑 PID/目标（`expected_pid_revision`；PID 成功并刷新后才提交目标；旧版本/冲突拒绝）、暂停、人工确认恢复、移除（确认交互）。`resume` 只是人工放行请求，回执不授予许可，是否运行以 `state.feedback` 与核心原因（健康/时效/测量版本/输出许可）为准；目标更新后 worker 暂停等待人工恢复；真实目标恢复后不自动放行。
8. 配置保存只写用户草稿（`PUT /api/config` → `SettingsStore`），不应用设备/测量/反馈；回读 `GET /api/config` 可查看保存内容。显式“应用当前草稿的测量与反馈”调用 `POST /api/config/restore {config, restore_feedback:true}`，发送当前完整草稿文档（含当前测量草稿与 `feedback_workers` 原样语义），**不应用 device、不写文件**：后端先提交完整测量快照，只有 applied 且取得实际 revision 后才按该 revision 提交反馈 `load_batch`；`feedback_failed` 时显示“测量已生效、反馈未恢复”；失败/取消/超时（未知）明确提示且不自动重试。启动恢复的 `state.restore` 可见；`phase` 为 `applying_*` 时页面 250 ms 间隔有限轮询 `GET /api/state`（最多约 60 次/15 s）直到终态或耗尽，不依赖新帧。
9. 关闭服务使用 Ctrl+C（或结束由本次启动、身份已核实的进程）；退出会取消未完成恢复、释放设备、关闭命令入口并回收后台线程。浏览器刷新/断连只释放该连接，不停止后台采集/测量或恢复任务；重连重新读取当前状态，不重放旧命令。
10. 明确边界：没有自动放行真实输出或绕过核心许可的接口；由启动/显式恢复或目标更新得到的带真实目标任务保持暂停，需人工确认 `resume` 且核心许可成立（健康 ART 上直接新增的真实目标按核心既有 `add_worker` 规则运行；模拟/无输出许可/故障时保持暂停）。第二阶段验证为离线/回环/构建/浏览器 mock，**未获真实 ART/目标实机验收授权，本页不声明实机闭环或性能验收**；第三阶段与未关闭项见 [ACTIVE_TODO](../status/ACTIVE_TODO.md)。

## 解释器选择

生产机使用仓库内虚拟环境，2026-12-03 实测为 Windows venv 布局（`.venv` 下含 `Include`、`Lib`、`Scripts`、`pyvenv.cfg`，无 `conda-meta`），解释器是 `.venv\Scripts\python.exe`（Python 3.10.0），使用：

```powershell
& .\.venv\Scripts\python.exe -c "import sys; print(sys.executable); print(sys.version)"
```

统一使用该路径，不使用全局 Python 代跑测试，也不要依赖 `conda activate`。若另一台机器沿用 conda 布局，解释器可能位于 `.venv\python.exe`；此时以 `sys.executable` 的实测结果为准，并把差异回写本页。

## 新环境安装

Python >=3.10。默认安装（`pip install -e .` 或 `pip install -r requirements.txt`）包含核心与 Web 依赖（NumPy、Starlette、Uvicorn、websockets）以及 `rpyc`（`ScopeApplication` 装配时导入反馈/RPyC 模块；`--no-rpyc` 只关闭监听，不延迟导入），**不含 Qt**，可直接启动服务。需要串口/Modbus/HTTP 客户端、USB、分析或存储等可选能力时再装 extras：

```powershell
& .\.venv\Scripts\python.exe -m pip install -e .
& .\.venv\Scripts\python.exe -m pip install -e ".[feedback]"    # 串口/Modbus、httpx（RPyC 已在核心依赖）
& .\.venv\Scripts\python.exe -m pip install -e ".[hardware]"    # pyusb
& .\.venv\Scripts\python.exe -m pip install -e ".[analysis]"   # scipy
& .\.venv\Scripts\python.exe -m pip install -e ".[storage]"    # h5py
# 或一次装全部可选组
& .\.venv\Scripts\python.exe -m pip install -e ".[all]"
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

安装输入不是冻结环境清单。厂商 ART 驱动/DLL 需另行配置；安装 Python extras 不会替代硬件驱动。`frontend/` 的 Node 依赖与构建产物不进入 Python 包，按下一节在仓库内构建。旧环境中的 PyQt6/pyqtgraph/qasync 不再被声明或使用，不能以“已安装”为由恢复 Qt 路径。

## 启动与停止

先构建前端静态资源（`frontend/dist/index.html` 及 assets），再由 Python 同源提供；缺少构建资源时 `scope.main` 在启动任何后台线程/设备前明确报错并以非零码退出，不启动空白界面或采集：

```powershell
cd frontend
npm ci
npm run typecheck
npm run build
cd ..
# 模拟模式（推荐先验证；不会连接 ART 或放行真实反馈输出）
& .\.venv\Scripts\python.exe -m scope.main --mock
# 实际 ART 模式（省略 --mock；只有显式 apply 才会尝试打开 ART）
& .\.venv\Scripts\python.exe -m scope.main
```

也可运行 `start_mock.bat` / `start.bat`（均使用 `.venv\Scripts\python.exe` 且不再依赖 Qt）、或根 `main.py`（只转发 `scope.main`）。`scope.main` 选项：

- `--mock`：显式模拟模式。`apply` 只启动模拟器，绝不构造 ART；`test`/`retry` 仍被拒绝（返回 `mock`，不伪报通过）。
- `--host`：HTTP 监听地址，仅允许回环（`127.0.0.1`、`::1` 或 `localhost`，后者规范化为 `127.0.0.1`）；非回环会在启动前被拒绝。默认 `127.0.0.1`。
- `--port`：HTTP 端口，默认 `8000`，允许 `0` 由系统分配。
- `--no-rpyc`：关闭默认开启的入站 RPyC 反馈设定值服务。
- `--rpyc-host` / `--rpyc-port`：入站 RPyC 监听，默认 `127.0.0.1:18864`。

导入 `scope.main`/`scope.application`/`scope.web` 不会启动服务。`scope.main` 以 `restore_config_on_start=True` 构造 `ScopeApplication` 并让 Web 共用同一 `SettingsStore`；`ScopeApplication` 构造默认 `False`（不读取真实 `~/.digital_scope`，由测试/嵌入调用方显式开启）。产品入口启动时只恢复配置中的 `measurements` 与 `feedback_workers`（不应用 device、不打开设备、不等待帧）；`restore` 阶段经 `GET /api/state` 暴露，前端在 `applying_*` 期间有限轮询至终态。正常退出（Ctrl+C）在 `finally` 中调用 `ScopeApplication.stop()`，先取消未完成恢复，再关闭命令入口；退出后新命令收到 `shutdown` 回执，设备线程完成关闭，后台线程退出。不能用进程退出或超时证明驱动资源已释放，见下文“硬件错误与人工处理”。

## 设备配置、应用与查看

1. 页面初始为未采集状态；设备表单是草稿，运行配置摘要来自 `device.status` 的 `active`/`generation`/`config_revision`，两者分开展示。启动时不会用用户/默认草案偷偷应用硬件。
2. 显式点击“应用配置到设备”后，`scope/web.py` 严格校验 7 个 `art_params` 与 10 个 `DeviceConfig` 字段并提交 `ConfigControl`。队列满、参数非法、关闭/不可用或业务失败分别是明确回执；HTTP 200 `ok:true` 仅对应 `applied`。等待期间超时返回 504 `outcome=unknown`，核心命令仍继续，客户端应重读 `/api/state`，不要自动重试。
3. 成功应用会中断并重建采集会话（设备换代）；`config_revision` 只在成功应用新配置时递增。应用回执只证明驱动接受启动，不证明已有有效帧或硬件读回一致。首帧/故障恢复证据仍由 `device.status` 和日志判断。
4. 显式 `--mock` 应用只启动 `SimulatorDevice`，不构造 ART；真实模式失败不会回退模拟器。硬件故障时 `DeviceManager` 仍按既有策略在设备线程最多自动恢复一次（见下节），只有当前恢复会话的有效帧才恢复健康；恢复后真实反馈仍需在反馈面板人工确认 `resume` 且核心许可成立。
5. 设备页提供“测试硬件通讯”（`POST /api/device/test`，当前草稿，不应用）与“重试连接”（`POST /api/device/retry`，body `{}`，核心用最近生效配置、不读草稿）。`test_passed` 只表示通讯测试收到新帧并完成，**不是**配置生效、设备健康或输出放行；`mock`/`invalid`/`failed` 等如实显示。`retry` 只在核心认为需要关注/可恢复时接收，成功结果为 `applied` 或 `restored`，不表示草稿已应用，也不表示设备已恢复健康或输出已放行；它不是暂停/继续。通讯测试与应用/重试串行执行，测试失败不会打断健康采集。没有 ART 专用参数编辑的完整流程；不要把本页当作已获验收的 ART 现场操作界面。

## 完整测量、窗口与趋势

- 页面提交的是**完整 MeasurementSpec 快照**（`PUT /api/measurements`，每条恰好 11 个字段：`tag, channel, start_ms, end_ms, feature, semantic, numerator_tag, denominator_tag, plateau_check, plateau_abs_v, plateau_rel`）；空列表清空。只有 `outcome=applied` 的响应才更新生效状态，响应中的 `status.revision` 是处理器当时生效的版本。旧 `name`/`channel_name` 等仅供展示的字段可保留在配置草稿中，但提交运行时 `specs` 时不得携带未知字段。
- 支持 Vpp、Vmax、Vmin、Mean 与 Ratio 的草稿新增/编辑/删除/清空。Ratio 只能引用本快照内可用的标量 tag，不能自引用或分子/分母相同；Ratio 不使用通道与时间窗字段。Mean 可启用平台检查：`plateau_check`、`plateau_abs_v`（V）、`plateau_rel`（界面按百分比输入，提交为比例，如 5% → 0.05）；初值 0.01 V 与 5% 不是实测阈值，默认关闭。
- 窗口交互：点击测量行/画布标注选择稳定 tag，通道与测量行/窗口同色并突出；选中不改变缩放，定位按钮或双击行显式缩放到窗口及两侧。窗口默认锁定；选中草稿标量行并解锁后才能拖动边界/整体或修改起止数字。拖动中只显示预览/待提交，松开时提交一次完整有效快照；解锁状态下数字在 change/blur 结束提交一次；等待回执期间防重复，不连续写。Ratio 不画通道窗口。
- 应用新版本后旧读数不再与当前状态配对；页面清除旧读数并等待新版本数据。编辑/删除会触发既有反馈版本保护（暂停相关真实任务并待人工恢复）；Web 只展示核心原因，不自动恢复或自动放行真实输出。
- 平台告警与趋势：见上文操作与下文“平台告警与趋势”。趋势与告警只是浏览器内存显示，刷新即清空，不写回测量/反馈、不作为验收证据。
- 手动验证窗口编辑时不要把界面显示的波形当成全精度数据；显示抽取只用于浏览器绘制，测量由后端在原始帧上计算。独立参考见 [e2e/test_web_flow.py](../../tests/e2e/test_web_flow.py) 中按同帧原始样本切片计算的 Mean。

## 配置保存与恢复

1. `GET /api/config` 只读取草稿：用户文件存在时优先用户；用户文件缺失才读项目默认 `config/default_config.json`；用户文件缺少 `feedback_workers` 键时仅该段回退项目默认；显式 `"feedback_workers": []` 保留为空（不恢复项目默认任务）。读取不创建用户目录/文件、不应用硬件或测量。
2. 旧格式 `channels/device/measurements/feedback_workers` 可直接读写；未编辑字段、未知额外字段和展示字段原样保留。用户配置默认位于 `~/.digital_scope/config.json`（测试必须注入临时路径，不触碰真实用户目录）。
3. `PUT /api/config` 验证并原子保存完整草稿：临时文件 + fsync + 替换，覆盖前把旧文件保留为 `<user_path>.bak`；校验失败返回 400 且不改文件，写盘失败返回 500 且旧文件保持不变。保存不触发设备/测量/反馈应用。
4. 重启服务（产品入口）默认自动恢复配置中的 `measurements` 与 `feedback_workers`：先提交完整测量快照，只有 `applied` 且取得实际 revision 后才以该 revision 提交反馈 `load_batch`；不应用 `device`、不打开设备、不等待帧；带真实目标的 worker 保持暂停、不创建 sender，直到人工放行；`feedback_workers` 缺失时不提交批次、显式 `[]` 清空任务。`ScopeApplication(restore_config_on_start=False)` 默认不恢复。页面显示 `state.restore` 阶段/结果；`applying_*` 期间 250 ms 有限轮询（最多约 60 次/15 s）直到终态或耗尽。恢复完成后仍需显式应用设备配置；真实输出仍需人工 `resume`。
5. 显式“应用当前草稿的测量与反馈”调用 `POST /api/config/restore`（`{config: 当前完整草稿文档, restore_feedback: true}`）：不写文件、不应用 device；返回 `{ok, restore_id, outcome, message, measurement_revision, measurement, feedback}`。只有 `ok:true` 且 `outcome=applied` 显示恢复完成；`measurement applied` 但 `feedback_failed` 分开显示“测量已生效、反馈未恢复”；`cancelled`/`measurement_*`/未知明确提示，未知不自动重试。恢复与新的手动反馈操作会按后端语义取消未投递旧恢复；别在恢复 pending 时并发提交反馈写操作。
6. 没有浏览器文件选择/另存为对话框，也没有“导出到专用验收路径”的界面；ART 验收所需专用 JSON 请复制/编辑项目默认配置或已保存草稿到证据目录（见 [ART 验收](ART_ACCEPTANCE.md)），不要把原始用户配置或敏感信息提交到仓库。

## 反馈编辑与人工放行

1. 反馈面板的实时状态来自 `/api/state` 的 `feedback` 快照（`known:false` 显示未知，不伪装空闲），完整编辑数据来自 `GET /api/feedback`（`worker_id`、`measurement_key`、`status`、`pid_revision`、`pid_config` 10 项、`target`）。状态里的 worker 集合/`pid_revision` 变化或命令完成后面板会重新读取，避免用陈旧表单覆盖运行时；列表本身不靠新帧。
2. 新增任务：只能从当前已生效（active）的测量 tag 选择测量项，无 active 项时不能创建；`worker_id` 自动生成未占用的 `wN` 并跳过已有编号（只读）。可选链路为无目标 / AD9910 / RTMQ / DAC，完整字段与默认值沿用旧面板：AD9910 `192.168.1.100:3251`、`0x0D11`、profile 0；RTMQ `192.168.1.100:18861`、板卡 0、边带 0；DAC 端口 `18863`、scale 1.0（IP 需按现场填写）。客户端提示/校验保留旧 Qt 范围：preset ±1000、Kp/Ki/Kd ±10000、i_limit/output_limit/deadband 0–1000、DAC scale ±1000、`window_size` 1–10000、`trend_window` 0–1000、`max_error_ratio` 0–1，以及端口 1–65535、AD9910 profile 0–7 与 device_id 十六进制、RTMQ card_index/sbg_channel 0–255；错误显示在表单校验区且不发请求，业务合法性仍由 Manager 裁决。测量项为 Ratio 且链路为 AD9910/RTMQ 时显示非阻断链路提示（“比值反馈目前只在 DAC 链路…可能无法收敛”），不阻止保存。真实目标新建有风险提示；健康 ART 上直接新增的真实目标任务按核心既有 `add_worker(require_resume=False)` 规则可运行，模拟/无输出许可/故障时保持暂停，是否运行始终由核心许可决定。
3. 编辑任务：表单打开时记录 `pid_revision`。只改 PID 时发 `PUT /api/feedback/workers/{id}/pid`（带 `expected_pid_revision`）；PID 成功后重新读取 `GET /api/feedback`，若同时改了目标再用刷新后的 `pid_revision` 发 `PUT .../target`；PID 失败或刷新失败不提交目标修改。`target` 可选“无目标”（提交 `null`，显式移除目标）。旧版本/冲突/非法值被核心拒绝且不修改 worker、不递增 `pid_revision`；目标更新（含移除目标）成功后 worker 保持暂停等待人工恢复。失败/未知只重读状态与编辑数据，不自动重试。
4. 暂停/恢复/移除：`POST .../pause`、`.../resume` 与 `DELETE /api/feedback/workers/{id}` 都带人工确认（移除与恢复为自定义确认对话框）。对带真实目标的恢复，确认文案明确“人工放行/恢复输出”；`resume` **只是人工放行请求**，回执 `ok:true` 不表示任务正在运行或已获许可，必须以后续 `state.feedback` 的 `status`/暂停原因与核心判定为准。模拟、不健康、帧过期、测量无效/定义变化等情况核心保持暂停，页面如实显示原因，不绕过、不推断。
5. 回执语义：统一响应 `{ok, action, worker_id, request_id, change_id, error_code, message}`。HTTP 200 `ok:true` 才显示成功；业务拒绝 HTTP 200 `ok:false` 显示未生效；`queue_full`/`service_stopping` 为 503；等待超时 504 为 `outcome=unknown`/`error_code=wait_timeout`，核心命令仍可能完成——页面重读状态，不自动重试；客户端超时同理。恢复或某条反馈命令 pending 时，面板阻止并发的手动反馈写操作（避免与未投递恢复竞争）。
6. 反馈面板的编辑/暂停/恢复等操作不写回 `GET /api/config` 的草稿，也不会自动保存；若要把“配置草稿中的 `feedback_workers`”作为一批任务恢复，使用配置区的“应用当前草稿的测量与反馈”（见上一节），它按草稿文档原样提交（缺失跳过、显式 `[]` 清空、非法整批拒绝）且不应用 device。
7. RPyC 设定值写入与 Web 反馈操作共用 `FeedbackControl`，仍受令牌/范围/误差保护约束；RPyC 不能创建/删除/恢复任务，也不能授予输出许可。详见 [RPyC 指南](FEEDBACK_RPYC.md)。

## 硬件错误与人工处理

1. 硬件首次启动失败、运行中读取失败、重新触发失败、音频/帧组装异常或静默断流时，程序记录错误并撤销真实输出许可，后台在设备线程最多自动重连一次。正常外部触发等待不算硬件失败；显式 `--mock` 永不构造 ART。
2. 再次失败会停止恢复并锁存 `error` / `requires_attention`，`device.status.message` 包含故障编号、首次原因、重连失败原因及日志位置。程序不会转模拟器、自动保存草稿或重启。
3. 页面展示 `device.state/message/incident_id/requires_attention` 等权威字段，并在 `requires_attention` 时显示非模态故障区域（含 `incident_id`、message、日志提示）与“重试连接”；同一 `incident_id` 不重复提示或刷屏，新故障再次提示。检查连接、设备名、接线、触发条件和驱动后，可点击“重试连接”（`POST /api/device/retry`，使用最后已生效配置，不读草稿，不是暂停/继续）或停止服务（确认设备释放或按现场流程处理）再重启并显式应用配置；不要把进程退出当作设备空闲，也不要在旧资源未确认释放时反复启动。“测试硬件通讯”（`POST /api/device/test`）只测试当前草稿，不改变设备代次/`config_revision`，也不修复故障。
4. 日志在工作目录 `logs/hardware.jsonl`，每行是一个 JSON 对象，UTC 时间，包含 incident_id、阶段、尝试次数、最近生效配置和失败请求配置、设备代次、最近有效帧和异常堆栈。每份约 2 MB，保留 3 份轮转备份；可按故障编号查找 `failure`、`reconnect_started`、`reconnect_succeeded` / `reconnect_failed`。通讯测试失败以 `test_failed` 记录并关联请求号，不自动打断健康采集。
5. 日志磁盘不可写时会报告应用错误，内存暂存最近 256 条并限流重试写入；这不会额外重连硬件。旧设备无法关闭时停止切换并保留错误，不能因等待超时就假定驱动调用已经退出。
6. 恢复采集后观察新读数、核对来源与参数，再在反馈面板逐项核对并人工确认 `resume`；即使 `resume` 回执成功，也必须以 `state.feedback` 与核心原因确认任务是否运行，`resume` 不授予许可。无硬件验收授权时不要开始任何依赖真实输出的实验。

## 识别等待触发和静默断流

1. `GET /api/state`（或 WS `state`）中 `device.silence_timeout_s` 给出当前 ART 的读取超时、触发参数与静默保护时限；默认连续配置为 5.5 秒，改变采样率、记录长度、模式或读取超时后可能不同。
2. 波形暂时不动时，先检查输入信号、触发源、边沿和电平。连续采样仍有数据块、有限采集仍在正常等待外部触发时可以长时间没有新帧；页面必须按设备状态/消息区分“连接断开”“等待触发”“设备故障”和“没有波形”，不能凭无帧推断健康或故障。正常等待期间旧值也不能用于真实写入。
3. 状态变为 `stalled` 时，当前采集配置仍保留，旧波形/测量会随代次变化清除、真实反馈暂停。设备线程随后自动重连一次；新恢复会话收到有效帧后恢复显示，再次失败则停止恢复并按 `error`/`requires_attention` 处理。旧会话迟到帧不能解除故障，恢复后真实输出仍需人工放行。
4. Web 提供反馈面板的人工确认 `resume` 与设备“重试连接”；不要用重连成功、通讯测试通过、应用回执或恢复成功推断真实输出安全。未获实机验收授权时不要执行真实输出。

## 平台告警与趋势

Mean 的 `plateau_check`/`plateau_abs_v`/`plateau_rel` 仍由 `MeasurementProcessor` 按同窗原始 Vpp 计算，超限仅告警、不撤销有效测量值或暂停反馈；超限信息进入 `frame.fitted.plateau_quality` 与 WS `measurement` 消息，并在 `logs/plateau.log` 按节流落盘（由测量线程写入，有界轮转）。Vue 对当前设备代次与测量 revision 匹配快照中的 `exceeded` 项显示非模态告警列表（均值、Vpp、阈值、窗口、tag），同 tag 30 秒内不重复提示，提示“反馈继续运行，请核对窗口位置”；不暂停 worker、不清除有效测量值，旧快照不提醒；关闭提示仅移除该条显示，不改变反馈状态。详情见 [反馈规范](../specs/FEEDBACK_SPEC.md#平台平均值诊断首版仅告警)。

趋势图在浏览器内按帧累积当前有效读数：每 tag 环形缓冲 3,600 点、绘制时保留极值抽取至 ≤600 点；只接受与当前设备代次、来源和测量 revision 匹配的有限值；设备换代/来源变化清空，测量 revision 变化保留未改定义 tag 并清理被移除/改定义的 tag；支持图例点击显隐、滚轮缩放、拖拽平移与恢复视野，无数据时显示空态。趋势与告警均不持久化、不进入配置或验收证据。

## RPyC 测量设定值服务

默认监听 `127.0.0.1:18864`、默认只读；写入需令牌与 worker 范围，跨主机需双向 TLS，`--no-rpyc` 可关闭，`--rpyc-host`/`--rpyc-port` 可调整。该服务与 Web 反馈编辑/启动恢复共用 `FeedbackControl`；`scope.main` 启动默认恢复配置中的反馈任务，Web 反馈面板也可新增/编辑/暂停/恢复/移除（均经共享 Control）。启动/显式恢复的真实目标任务保持暂停、不创建 sender；健康 ART 上经控制面直接新增的真实目标按核心既有规则运行。RPyC 查询/修改的是 Manager 当前任务；关闭/写入语义与错误表见 [远程反馈控制指南](FEEDBACK_RPYC.md)。

## 测试

后续修改优先按[功能分类与影响映射](REGRESSION_TESTS.md#功能分类与定向入口)选择组、文件或节点。运行器设置独立临时目录、asyncio 调试、`RuntimeWarning` 升级为错误，拒绝加载实际 artdaq、非回环连接与监听，结束时检查设备/测量/异步服务/模拟器/反馈 RPyC 运行线程；**不再设置离屏 Qt**。

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --list
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group application
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group phase2
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_dac_sender.py
```

`phase2` 分类包含 `tests/test_phase2_web.py`（设备 test/retry、反馈 Web 路由/回执/超时/鉴权、批量与恢复安全）与 `tests/test_phase2_restore.py`（启动/显式恢复、取消与旧恢复竞争、真实目标暂停）。浏览器闭环由 `frontend/README.md` 的 `npm run smoke` 使用真实 Edge/Chrome 与隔离 mock 服务验证，不等同于 Python 离线测试或实机验收。

无范围参数会报错。**全量回归必须先说明理由、范围及耗时/成本，并取得用户明确授权。** 经授权才使用 `--full`；该范围已包含端到端。`--e2e` 对应 `e2e-web` + `e2e-art`，仅用于应用流程相关的端到端子集，亦可指定具体 E2E 文件/节点。不能通过裸 pytest 或分批跑完全部组变相全量。详见[授权规则](REGRESSION_TESTS.md#全量回归授权)。实机采集须另按 [ART 验收指南](ART_ACCEPTANCE.md) 准备配置和证据路径。

测试依赖见根目录 `requirements-dev.txt`；`httpx` 供 Starlette TestClient 使用，`trustme` 仅用于在临时目录签发回环测试证书，无需安装 OpenSSL 命令行程序或提供生产证书。

若已有 `.pytest_cache` 或系统 pytest 临时目录拒绝访问，可不改 ACL，使用新的临时目录：

```powershell
$scopeTestTemp = Join-Path $PWD ('.venv\pytest-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -m pytest -q --ignore=.pytest_cache -p no:cacheprovider --basetemp=$scopeTestTemp tests/test_pid_controller.py
```

`--basetemp` 会由 pytest 管理/清理该目录，所以每次使用新的专用路径，不指向已有工作文件目录。裸 pytest 仅用于上述受控临时目录的定向节点；完整回归仍须通过带离线审计的运行器并取得当次授权。

## 纯文档验证

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1
git diff --check
```

治理校验覆盖 front matter、分类/生命周期、权威唯一性、根目录文档范围、导航可达性、本地 Markdown 链接目标和非 Markdown 资源登记。人工检查技术语义和证据日期。文档变更未改代码时无需重跑硬件测试。
