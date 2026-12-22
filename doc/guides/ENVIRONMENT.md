---
kind: procedure
status: active
scope: development.environment
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-22"
applies_to: codex/vue first-stage Windows environment, Python service + Vue, Qt removed
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 环境、运行与验证

在仓库根目录运行命令。依赖声明见 [技术栈](../project/TECH_STACK.md)，最新测试结果见 [NOW](../current/NOW.md)。当前 `codex/vue` 第一阶段是**独立 Python 服务 + Vue 3 前端**（无 Qt）；完整能力缺口保留在 [ACTIVE_TODO](../status/ACTIVE_TODO.md)，本页不把第二阶段功能写成现状。

## 第一阶段可用操作

1. 构建前端并启动服务（见下文“启动与停止”）。默认只监听回环，浏览器打开 `http://127.0.0.1:8000/`。**启动后设备为 `stopped`，不会自动应用配置、打开 ART/模拟器或放行真实输出**；页面先读取 `/api/state` 和 `/api/config` 作为只读状态/草稿。
2. 在设备表单查看/编辑设备参数（设备名、AI 通道、采样率、每帧点数、连续/有限模式等），点击“应用配置到设备”。请求经 `POST /api/device/apply` → 共享 ConfigControl/ConfigWorker；只有返回 `ok:true` 且 `outcome=applied` 才表示请求的配置启动成功，此时才进入 `simulating`（显式 `--mock`）或 ART `healthy`（真实模式）。等待回执时按钮显示请求编号；超时/断网返回结果未知，页面重读状态，不自动重试。
3. 波形由同源 WebSocket `/api/stream` 显示。选择 0–3 个可见通道（最多 4 路、约 2,000 点、最高 10 Hz）；页面按设备代次/测量版本过滤旧数据，不把“没有波形”当成设备故障。`/api/state` 和 WS 初始 `state` 是设备健康、故障及当前读数的权威来源。
4. 测量列表显示已生效规格与当前读数。第一阶段页面可新增/修改/删除 Mean 的通道与起止时间并提交完整快照；“提交测量”经 `PUT /api/measurements` 走真实 MeasurementControl/MeasurementConfigWorker/MeasurementProcessor。读取当前读数时须与当前设备代次、测量版本匹配；未生效草稿不伪装成已生效。空列表表示清空全部测量。
5. 点击保存配置只写用户草稿（`PUT /api/config` → `SettingsStore`），不应用设备/测量/反馈；回读 `GET /api/config` 可查看保存内容。重启服务后再次读取草稿；**读取不自动应用**，仍需显式应用设备配置并显式提交测量。
6. 关闭服务使用 Ctrl+C（或结束由本次启动、身份已核实的进程）；退出会释放设备、关闭命令入口并回收后台线程。浏览器刷新/断连只释放该连接，不停止后台采集/测量；重连重新读取当前状态，不重放旧命令。
7. 第一阶段没有 ART 通讯测试/人工 retry 路由、完整标量/Ratio 界面编辑、拖拽/锁定窗口交互、趋势、平台告警弹窗或反馈编辑/真实输出放行；也**不自动恢复 `feedback_workers`**。这些缺口在第二阶段补齐，不能用第一阶段部署真实闭环现场。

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

- `--mock`：显式模拟模式。`apply` 只启动模拟器，绝不构造 ART；`test`/`retry` 仍被拒绝。
- `--host`：HTTP 监听地址，仅允许回环（`127.0.0.1`、`::1` 或 `localhost`，后者规范化为 `127.0.0.1`）；非回环会在启动前被拒绝。默认 `127.0.0.1`。
- `--port`：HTTP 端口，默认 `8000`，允许 `0` 由系统分配。
- `--no-rpyc`：关闭默认开启的入站 RPyC 反馈设定值服务。
- `--rpyc-host` / `--rpyc-port`：入站 RPyC 监听，默认 `127.0.0.1:18864`。

导入 `scope.main`/`scope.application`/`scope.web` 不会启动服务。正常退出（Ctrl+C）在 `finally` 中调用 `ScopeApplication.stop()`；退出后新命令收到 `shutdown` 回执，设备线程完成关闭，后台线程退出。不能用进程退出或超时证明驱动资源已释放，见下文“硬件错误与人工处理”。

## 设备配置、应用与查看

1. 页面初始为未采集状态；设备表单是草稿，运行配置摘要来自 `device.status` 的 `active`/`generation`/`config_revision`，两者分开展示。启动时不会用用户/默认草案偷偷应用硬件。
2. 显式点击“应用配置到设备”后，`scope/web.py` 严格校验 7 个 `art_params` 与 10 个 `DeviceConfig` 字段并提交 `ConfigControl`。队列满、参数非法、关闭/不可用或业务失败分别是明确回执；HTTP 200 `ok:true` 仅对应 `applied`。等待期间超时返回 504 `outcome=unknown`，核心命令仍继续，客户端应重读 `/api/state`，不要自动重试。
3. 成功应用会中断并重建采集会话（设备换代）；`config_revision` 只在成功应用新配置时递增。应用回执只证明驱动接受启动，不证明已有有效帧或硬件读回一致。首帧/故障恢复证据仍由 `device.status` 和日志判断。
4. 显式 `--mock` 应用只启动 `SimulatorDevice`，不构造 ART；真实模式失败不会回退模拟器。硬件故障时 `DeviceManager` 仍按既有策略在设备线程最多自动恢复一次（见下节），只有当前恢复会话的有效帧才恢复健康；真实反馈仍需人工放行，但第一阶段不提供该 Web 操作。
5. 第一阶段没有 Web 通讯测试、重试连接或 ART 专用参数编辑的完整流程；这些项只保留在核心/验收脚本与第二阶段待办中。不要把第一阶段页面当作 ART 现场操作界面。

## 测量编辑与删除

- 页面提交的是**完整 MeasurementSpec 快照**（`PUT /api/measurements`，字段仅限 `tag`、`channel`、`start_ms`、`end_ms`、`feature` 等核心字段）；空列表清空。只有 `outcome=applied` 的响应才更新生效状态，响应中的 `status.revision` 是处理器当时生效的版本。
- 应用新版本后旧读数不再与当前状态配对；页面清除旧读数并等待新版本数据。编辑/删除会触发既有反馈版本保护（暂停相关真实任务并待人工恢复）；第一阶段无反馈界面，因此真实输出仍不会被自动放行。
- 第一阶段页面只支持 Mean 的通道/时间窗编辑；Ratio 核心计算与配置字段仍保留，但 Ratio 编辑器、窗口锁定/拖动/定位、趋势和平台告警弹窗属第二阶段。旧 `name` 等仅供展示的字段可保留在配置草稿中，但提交运行时 `specs` 时不得携带未知字段。
- 手动验证窗口编辑时不要把界面显示的波形当成全精度数据；显示抽取只用于浏览器绘制，测量由后端在原始帧上计算。独立参考见 [e2e/test_web_flow.py](../../tests/e2e/test_web_flow.py) 中按同帧原始样本切片计算的 Mean。

## 配置保存与恢复

1. `GET /api/config` 只读取草稿：用户文件存在时优先用户；用户文件缺失才读项目默认 `config/default_config.json`；用户文件缺少 `feedback_workers` 键时仅该段回退项目默认；显式 `"feedback_workers": []` 保留为空（不恢复项目默认任务）。读取不创建用户目录/文件、不应用硬件或测量。
2. 旧格式 `channels/device/measurements/feedback_workers` 可直接读写；未编辑字段、未知额外字段和展示字段原样保留。用户配置默认位于 `~/.digital_scope/config.json`（测试必须注入临时路径，不触碰真实用户目录）。
3. `PUT /api/config` 验证并原子保存完整草稿：临时文件 + fsync + 替换，覆盖前把旧文件保留为 `<user_path>.bak`；校验失败返回 400 且不改文件，写盘失败返回 500 且旧文件保持不变。保存不触发设备/测量/反馈应用。
4. 重启服务只回读草稿，不自动应用；需要用户再次显式应用设备配置并提交测量。第一阶段不执行 `feedback_workers` 自动恢复，也不把草稿里的反馈目标隐藏应用到真实输出。
5. 第一阶段没有浏览器文件选择/另存为对话框，也没有“导出到专用验收路径”的界面；ART 验收所需专用 JSON 请复制/编辑项目默认配置或已保存草稿到证据目录（见 [ART 验收](ART_ACCEPTANCE.md)），不要把原始用户配置或敏感信息提交到仓库。

## 硬件错误与人工处理

1. 硬件首次启动失败、运行中读取失败、重新触发失败、音频/帧组装异常或静默断流时，程序记录错误并撤销真实输出许可，后台在设备线程最多自动重连一次。正常外部触发等待不算硬件失败；显式 `--mock` 永不构造 ART。
2. 再次失败会停止恢复并锁存 `error` / `requires_attention`，`device.status.message` 包含故障编号、首次原因、重连失败原因及日志位置。程序不会转模拟器、自动保存草稿或重启。
3. 第一阶段页面展示 `device.state/message/incident_id/requires_attention` 等权威字段，但没有“重试连接”按钮或通讯测试入口（第二阶段补齐）。检查连接、设备名、接线、触发条件和驱动后，可停止服务（确认设备释放或按现场流程处理），再重启并显式应用配置；不要把进程退出当作设备空闲，也不要在旧资源未确认释放时反复启动。
4. 日志在工作目录 `logs/hardware.jsonl`，每行是一个 JSON 对象，UTC 时间，包含 incident_id、阶段、尝试次数、最近生效配置和失败请求配置、设备代次、最近有效帧和异常堆栈。每份约 2 MB，保留 3 份轮转备份；可按故障编号查找 `failure`、`reconnect_started`、`reconnect_succeeded` / `reconnect_failed`。通讯测试失败以 `test_failed` 记录并关联请求号，不自动打断健康采集。
5. 日志磁盘不可写时会报告应用错误，内存暂存最近 256 条并限流重试写入；这不会额外重连硬件。旧设备无法关闭时停止切换并保留错误，不能因等待超时就假定驱动调用已经退出。
6. 恢复采集后观察新读数、核对来源与参数，再手动放行每项真实反馈；第一阶段无真实输出操作界面，因此不要开始任何依赖真实输出的实验。

## 识别等待触发和静默断流

1. `GET /api/state`（或 WS `state`）中 `device.silence_timeout_s` 给出当前 ART 的读取超时、触发参数与静默保护时限；默认连续配置为 5.5 秒，改变采样率、记录长度、模式或读取超时后可能不同。
2. 波形暂时不动时，先检查输入信号、触发源、边沿和电平。连续采样仍有数据块、有限采集仍在正常等待外部触发时可以长时间没有新帧；页面必须按设备状态/消息区分“连接断开”“等待触发”“设备故障”和“没有波形”，不能凭无帧推断健康或故障。正常等待期间旧值也不能用于真实写入。
3. 状态变为 `stalled` 时，当前采集配置仍保留，旧波形/测量会随代次变化清除、真实反馈暂停。设备线程随后自动重连一次；新恢复会话收到有效帧后恢复显示，再次失败则停止恢复并按 `error`/`requires_attention` 处理。旧会话迟到帧不能解除故障，恢复后真实输出仍需人工放行。
4. 第一阶段没有 Web 手动放行/恢复交互；不要用重连成功或通讯测试通过推断真实输出安全。

## 平台诊断与提醒

Mean 的 `plateau_check`/`plateau_abs_v`/`plateau_rel` 仍由 `MeasurementProcessor` 按同窗原始 Vpp 计算，超限仅告警、不撤销有效测量值或暂停反馈；超限信息进入 `frame.fitted.plateau_quality` 与 WS `measurement` 消息，并在 `logs/plateau.log` 按节流落盘（由测量线程写入，有界轮转）。旧 Qt 的非模态弹窗与 30 秒限流随界面删除；第一阶段页面未提供平台告警弹窗，该提醒交互属第二阶段。详情见 [反馈规范](../specs/FEEDBACK_SPEC.md#平台平均值诊断首版仅告警)。

## RPyC 测量设定值服务

默认监听 `127.0.0.1:18864`、默认只读；写入需令牌与 worker 范围，跨主机需双向 TLS，`--no-rpyc` 可关闭，`--rpyc-host`/`--rpyc-port` 可调整。第一阶段保留该服务与 `FeedbackControl`，但没有通过 Web/启动配置建立反馈任务的界面，`feedback_workers` 不会被自动恢复；因此可查询/修改的是由其他受控入口已添加到 Manager 的 worker，完整反馈界面与自动恢复属第二阶段。关闭/写入语义与错误表见 [远程反馈控制指南](FEEDBACK_RPYC.md)。

## 测试

后续修改优先按[功能分类与影响映射](REGRESSION_TESTS.md#功能分类与定向入口)选择组、文件或节点。运行器设置独立临时目录、asyncio 调试、`RuntimeWarning` 升级为错误，拒绝加载实际 artdaq、非回环连接与监听，结束时检查设备/测量/异步服务/模拟器/反馈 RPyC 运行线程；**不再设置离屏 Qt**。

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --list
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group application
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_dac_sender.py
```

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
