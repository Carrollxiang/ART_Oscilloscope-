# ART 数字示波器 · 第一阶段 Vue 3 控制台

`frontend/` 是 `codex/vue` 第一阶段的可运行单页应用（Vue 3 + Vite + TypeScript），由 `scope/web.py` 同源托管。它只拥有本地草稿、通道选择、颜色与显示状态；设备健康、生效配置、测量 revision 与读数全部来自服务端权威投影（`GET /api/state`、`GET /api/config` 与显式写请求回执），不自行连接设备且不启用真实输出。页面按服务端 `mock` 状态显示访问范围：`--mock` 时只使用模拟器；**非 mock 硬件模式下，显式 apply 会连接并配置真实 ART 设备，请先核对设备名、接线与触发条件**；状态未确认时不作“不会访问真实设备”的保证。

范围与缺口（页面“第一阶段能力边界”和“反馈编辑 / 真实输出不在第一阶段”两处也会明示）：

- 可用：设备完整草稿与显式应用（`POST /api/device/apply`）、最多 4 路原生 Canvas 波形（WS 显示流）、Mean 草稿/完整快照提交（`PUT /api/measurements`）、配置草稿保存/回读（`GET/PUT /api/config`）、代次与 revision 过滤、未知结果不自动重试。
- 未启用：Ratio / Vpp / Vmax / Vmin 编辑、趋势、平台告警、设备通讯测试/人工 retry、波形窗口缩放/拖动/锁定、反馈任务编辑/暂停/恢复、真实输出放行、多用户/远程/配方/数据库。页面不提供这些占位按钮。

## 环境与命令

- Node.js：Vite 7 要求 `^20.19.0 || >=22.12.0`（本次使用 Node `v26.15.0`、npm `11.21.3`）。
- 依赖：运行时仅 `vue`；开发依赖 `vite`、`@vitejs/plugin-vue`、`typescript`、`vue-tsc`、`playwright-core`（仅可选浏览器冒烟使用，不会下载浏览器）。
- 无 CDN、外部字体、遥测；所有图标/字体为系统字体或内联 SVG。

```powershell
cd frontend
npm install            # 或 npm ci（package-lock.json 已提交）
npm run typecheck      # vue-tsc --noEmit
npm run build          # 先 typecheck，再 vite build → frontend/dist/
npm run smoke          # 可选：真实 Edge/Chrome 冒烟（见下）
```

### 由 Python 服务同源运行（推荐 / 验收方式）

前端生产构建由唯一后端入口托管，默认 `GET /` 设置可读 cookie `scope_session`，所有写请求自动携带 `X-Scope-Token`（前端从 `document.cookie` 读取）。**请通过服务根地址 `/` 打开页面**，不要直接打开 `dist/index.html` 或 `file://`。

```powershell
# 仓库根目录；--mock 只允许显式 apply 后启动模拟器，不连接 ART
.\.venv\Scripts\python.exe -X utf8 -m scope.main --mock --no-rpyc --port 8000
# 浏览器打开 http://127.0.0.1:8000/
```

验收请使用临时用户目录与临时 cwd（避免写入真实 `~/.digital_scope` 与仓库 `logs/`），例如把 `USERPROFILE`/`HOME` 指向临时目录，并让 Python 从临时 cwd 启动、用 `PYTHONPATH` 指向仓库：`logs/hardware.jsonl`、`logs/plateau.log` 与 `~/.digital_scope/config.json` 都会落在该临时目录内。`npm run smoke` 已自动完成这套隔离。

### 开发模式（可选）

`npm run dev` 启动 Vite（`127.0.0.1:5173`）并把 `/api`（含 WS）代理到 `127.0.0.1:8000`。**注意：** 此模式下 `GET /` 由 Vite 提供，不会经过 Python 服务，因此不会下发 `scope_session` cookie；写请求会被服务端 403 拒绝，页面会显示“未检测到本地会话 cookie”提示。开发时若需写操作，推荐直接访问 Python 服务托管的生产构建；本仓库不承诺 dev 模式完成 cookie 引导。

## 目录结构

```text
frontend/
├─ index.html                  # 同源入口；lang=zh-CN；内联 SVG favicon
├─ package.json / package-lock.json
├─ tsconfig.json / env.d.ts / vite.config.ts
├─ src/
│  ├─ main.ts / App.vue        # 装配与启动（先只读 GET，再建立 WS）
│  ├─ style.css                # 深色仪器风格、响应式、焦点/减少动效
│  ├─ types.ts                 # 与 scope/web.py 固定的 DTO 类型
│  ├─ format.ts                # 中文状态标签、配色、数值/时间格式（纯展示）
│  ├─ drafts.ts                # 草稿模型、校验、载荷/配置写回（纯函数）
│  ├─ api.ts                   # 同源 fetch 封装、cookie/token、超时与错误归并
│  ├─ store.ts                 # 响应式状态、WS 重连、写请求语义与派生读数
│  └─ components/
│     ├─ StatusBar.vue         # 实例/模式/连接/设备状态与代次/revision
│     ├─ DevicePanel.vue       # 已生效摘要 + 完整 7+10 字段草稿 + 显式应用
│     ├─ WaveformCanvas.vue    # 通道选择、Canvas 自绘、图例/元数据/空态/重连
│     ├─ MeasurementEditor.vue # 已生效测量+读数、Mean 草稿编辑、完整快照提交
│     ├─ ConfigActions.vue     # 来源/保存/回读/保留语义/反馈缺口说明
│     └─ NumberInput.vue       # 受控数值输入（空/非法→null，不悄悄替换 0）
└─ scripts/smoke.mjs           # 可选真实浏览器冒烟（Playwright-core + 系统 Edge/Chrome）
```

没有路由库、状态管理库、图表库或通用插件/配方框架；组件按实际页面流程拆分。

## 接口与行为约定（与 `scope/web.py` 对齐）

| 能力 | 请求 | 前端行为 |
| --- | --- | --- |
| 初始读取 | `GET /api/state`、`GET /api/config` | 并行只读；不发送任何写请求、不自动应用/恢复反馈。失败显示错误条并允许手动重试读取。 |
| 设备应用 | `POST /api/device/apply`，body `{art_params, device_config}` | `art_params` 恰好 7 个字段、`device_config` 恰好 10 个 `DeviceConfig` 字段；`channels_enabled` 由 `ai_channels` 同步为连续 0-based 列表；量程数组保留已有条目并按通道索引补默认值（`vertical_ranges` 5 V、`min` −10 V、`max` 10 V）；`duration` 不进入 apply 载荷。 |
| 测量提交 | `PUT /api/measurements`，body `{specs}` | 每条 spec 恰好 11 个 `MeasurementSpec` 字段（`tag, channel, start_ms, end_ms, feature, semantic, numerator_tag, denominator_tag, plateau_check, plateau_abs_v, plateau_rel`）；剥离 `name`/`channel_name`/未知字段；空数组 `[]` 可清空。 |
| 配置读取 | `GET /api/config` | 回填设备/测量草稿、来源 `user/default/missing` 与 `feedback_source`；读取不写文件、不应用。 |
| 配置保存 | `PUT /api/config`，body `{config}` | 仅保存完整配置草稿（未知顶层字段、`channels`、`params/config` 未知字段、测量行 `name/channel_name`/未知字段原样保留；`feedback_workers` 显式 `[]` 保持为空、缺失保持缺失）；不应用到设备/测量/反馈。 |
| 波形流 | `WS /api/stream?channels=0,1,2,3&points=1000&hz=10` | 通道来自选择，最多 4 路、至少 1 路（升序，0-based）；选择变化关闭旧连接并用新参数重连；重连只读状态，不重放任何命令。 |

写回执语义（设备/测量共用）：

- 仅当 HTTP 2xx 且响应 `ok === true && outcome === "applied"` 才显示“已应用成功”并标记草稿与上次成功应用一致。
- 已知业务拒绝（HTTP 200 `ok:false` + 非 `unknown` 的 outcome，或 400/401/403/404/405/409/413/415/422 等）显示“未生效”，保留完整 `message`、`outcome`、`request_id`、`change_id`、`error_code`、HTTP 状态；**不**把草稿标记为已生效。
- 504、网络异常、响应无法解析、缺少明确 outcome 的 5xx：显示“结果未知，已重读状态”，自动 `GET /api/state`，不自动重试写请求，不把草稿标成已生效。设备/测量在收到任何完成回执（含失败）后也会重读 state。
- 等待中：按钮禁用并显示本地待定请求编号与“等待结果…”；服务端 `request_id` 只在回执到达时可得，因此完成后显示服务端编号并注明本地号。pending 期间草稿输入锁定，避免提交后被继续编辑造成歧义。
- 所有超时/取消只结束浏览器等待（`AbortController`），不会声称后端命令被撤销；`scope/web.py` 负责不取消核心 Future。

### 状态与读数的“未知不默认”语义

- `device.known !== true` 或未读取到 state：显示 `UNKNOWN · 状态未知`，不显示 STOPPED/健康/空闲；没有波形也只在设备状态为 `healthy/simulating` 且连接正常时解释为“等待触发/尚无波形帧”，设备故障（`stalled/error/fatal`）与 `message` 原样以服务端为准。
- 波形只在 `device_generation === 当前 device.generation` 且 `source === 当前 device.source` 时绘制；测量消息只在 `device_generation` 与 `measurement_revision` 均匹配当前 state 时显示。
- 当前读数 `activeFitted` 只接受同时匹配“当前设备代次 + 来源 + 当前 measurement revision”的快照，并在 WS `measurement` 与 `state.latest_fitted` 中取 `sequence_num` 更新者；读到 `tag_versions` 用于“定义版本”列。
- 收到 state 中设备代次/来源变化、`measurement.revision` 变化或实例更换：立即清除旧波形与旧读数；新 revision 尚无匹配快照时读数区显示“等待本版本读数…”，不以旧值填充。
- 断连时清除旧波形，波形区显示“连接断开，正在重连…”并自动退避重连（1s→2s→4s→8s 上限）；同实例链路瞬断恢复后自动重连成功，会重新收到 `state` 与当前代次波形（不重放任何写命令）。服务端以 1008 拒绝（会话/参数）时不循环重连，显示错误与“重新连接”按钮（调整通道也会重连）。
- **服务重启与 cookie：** 每个 Python Web 实例生成新的随机会话令牌；重启服务后旧页面持有的 `scope_session` 对新实例无效，WS 自动重连会得到 403（认证契约）。因此跨服务重启需刷新页面，让 `GET /` 下发新 cookie 并读取新实例状态；刷新本身不会自动应用配置或重放旧命令。同实例内的短时断连无需刷新即可自动恢复。
- 波形帧龄超过 2.5 s 且连接正常、设备仍报告采集状态时，显示“当前波形帧已陈旧（可能等待触发或链路缓慢）”，不作为故障判断。
- `feedback` 只读展示（`known:false` 显示“未知”）；不提供任何反馈编辑或真实输出入口。

### 草稿与配置细节

- 设备状态推送**绝不**回填设备/测量草稿；只有启动读取与显式“重新读取配置”会替换草稿。
- `ai_channels` 编辑时同步 `channels_enabled` 与量程数组；连续模式下若 ART 触发源是原通道范围内的 `aiN` 且新范围不含它，会自动调整为首个新通道并在界面提示（可再手动修改）。
- `duration` 与 `record_length` 双向联动（`record_length ≈ duration × sample_rate`，钳制到 ≥2 点、≤60 s）；`sample_rate` 变化时保持 `duration` 并重算 `record_length`。
- `measurements` 草稿初始来自已保存配置，**不等于**当前已生效 specs（后者来自 `state.measurement`）；界面分别显示并在草稿上提示“未提交更改/已生效一致/校验错误”。非 Mean 已生效项只读展示；已加载的非 Mean 草稿行只读保留并可整体提交/删除。
- 配置保存前要求草稿校验通过；若尚未成功读取过配置，保存按钮禁用，避免用内置初始草稿覆盖未知的现有用户配置。配置读取失败时保留既有草稿（若首次即失败则显示内置初始草稿并提示）。
- 配置文件中的 `channels` 只展示与保留，不在第一阶段编辑。
- 模拟模式下核心把已生效摘要的设备名记为“模拟器”、ART 专属字段留空（`DeviceSettings.summary` 语义）；草稿中的 `Dev42`/自定义设备名仅用于后续 ART 配置，界面已注明。

## 稳定 `data-testid`（供 Playwright 闭环）

| 区域 | testid |
| --- | --- |
| 顶栏/状态 | `statusbar`、`service-instance`、`service-mode`、`service-running`、`connection-status`（`data-connection=idle/connecting/open/reconnecting/closed`）、`device-state`（`data-state` 原始值、`data-known`）、`device-status`、`device-message`、`device-generation`、`device-source`、`config-revision`、`measurement-revision`、`latest-frame-summary`、`feedback-summary` |
| 告警 | `boot-loading`、`state-error`、`state-retry`、`config-error`、`config-retry`、`session-warning`、`service-stopped-notice` |
| 设备表单 | `device-panel`、`device-name`、`ai-channels`、`terminal-config`、`read-timeout`、`art-trigger-source`、`art-trigger-slope`、`art-trigger-level`、`sample-rate`、`duration`、`record-length`、`acquisition-mode`、`hw-trigger-source`、`hw-trigger-slope`、`hw-trigger-level`、`channels-enabled-summary`、`channel-ranges`、`channel-range-{n}`、`channel-min-{n}`、`channel-max-{n}`、`device-validation`、`device-draft-state` |
| 设备生效/回执 | `active-device-summary`、`active-device-state`、`active-device-config`、`active-device-none`、`active-device-unknown`、`apply-device`、`apply-result`（`data-phase=idle/pending/applied/failed/unknown`）、`apply-pending-request` |
| 波形 | `waveform-panel`、`channel-picker`、`channel-chip-{n}`、`channel-toggle-{n}`（原生 checkbox，0-based；`n=0..15`）、`waveform-canvas`、`waveform-legend`、`waveform-legend-{n}`、`waveform-meta`（含 `data-meta=source/generation/frame/points/rate/age/received`）、`waveform-overlay`、`waveform-stale-note`、`waveform-reconnect`、`waveform-connection` |
| 测量 | `measurement-panel`、`active-measurement-revision`、`active-measurements`、`active-measurement-{tag}`、`reading-{tag}`（`data-reading-state=value/invalid/waiting`）、`invalid-reason-{tag}`、`reading-meta`、`active-measurements-empty`、`active-measurements-unknown`、`measurement-draft-state`、`measurement-add`、`measurement-load-active`、`measurement-clear`、`measurement-submit`、`measurement-submit-hint`、`measurement-draft-rows`、`measurement-row-{index}`、`measurement-tag-{index}`、`measurement-name-{index}`、`measurement-channel-{index}`、`measurement-start-{index}`、`measurement-end-{index}`、`measurement-semantic-{index}`、`measurement-delete-{index}`、`measurement-row-error-{index}`、`measurement-validation`、`measurement-warnings`、`measurement-status`（`data-phase`）、`measurement-pending-request` |
| 配置 | `config-panel`、`config-source`（`data-source=user/default/missing/unread/loading`）、`config-feedback-source`、`config-loaded-at`、`config-channels`、`config-feedback-workers`、`config-extra-keys`、`config-top-keys-list`、`config-save`、`config-reload`、`config-status`（`data-phase=idle/pending/saved/reloaded/failed/unknown`）、`config-save-hint`、`config-pending-request` |
| 范围/缺口 | `scope-notice`、`mode-access-notice`（`data-mode=mock/hardware/unknown`）、`scope-access-foot`、`scope-detail`、`feedback-gap-notice` |

索引约定：测量草稿 `index` 为当前草稿数组顺序（0-based）；`active-measurement-{tag}`、`reading-{tag}` 按稳定 tag；通道 `n` 为 0-based 通道号（`CH1` 对应 `n=0`）。`apply-result` / `measurement-status` / `config-status` 另含完整可读文本（outcome、request_id、change_id、error_code、HTTP 状态、提示说明），适合直接断言。

## 浏览器冒烟（`scripts/smoke.mjs`）

```powershell
cd frontend
npm run build          # smoke 使用 frontend/dist，先构建
npm run smoke          # 或 node scripts/smoke.mjs [--headed] [--clean]
```

- 自动寻找系统 Edge/Chrome（`C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe` 等；也可用 `SCOPE_BROWSER` 指定）。
- 以 `--mock --no-rpyc` 启动真实 `scope.main`，绑定 `127.0.0.1` 随机空闲端口；`USERPROFILE`/`HOME` 与 cwd 均指向系统临时目录，配置写入 `<临时>/home/.digital_scope/config.json`、日志写入 `<临时>/work/logs/`，不触碰真实用户配置、仓库 `logs/` 与项目默认配置。结束时只终止本脚本启动的后端进程（`proc.kill()`/`taskkill /PID`，仅用于临时 mock 实例）。
- 失败时保留临时目录、`server.log` 与 `failure.png` 并打印路径；成功时打印截图目录。截图含 `01-initial`、`02-device-unknown`、`03-device-applied`、`04-channels`、`04b-reconnected`、`04c-crafted-null`、`04d-after-craft`、`05-measure-applied`、`05b-reading-revision-match`、`06-config-saved`、`07-restart-readback`、`08-restart-applied`、`09-mobile`。
- 通过 Playwright `route` 在浏览器侧注入两类 HTTP 故障（仅影响浏览器收到的响应，真实后端未被改动；测试期间未拦截的请求全部打到真实 mock 后端）：
  - `POST /api/device/apply` 返回 504 `outcome=unknown`：验证“结果未知，已重读状态”、自动 GET state、仅 1 次 POST 不重试、草稿未生效；
  - `PUT /api/measurements` 返回 200 `ok:false, outcome=rejected`：验证“未生效”、保留 message/outcome/request_id/change_id、已生效列表/revision/草稿不被伪装更新、不自动重试。
- 通过 Playwright `routeWebSocket` 代理真实 WS（正常原样转发）并在显示注入窗口内暂停/注入消息，验证前端过滤与绘制：
  - 旧设备代次 waveform、来源不匹配 `device.source` 的 waveform 被忽略；含 `null` 的自定义 waveform 被接受：CH1 跳过 null 取最后有限值并标“含缺失”，全 null 的 CH2 显示 `—`（不是 `0 V`）；
  - 旧 measurement revision 的读数被忽略；匹配当前代次 + 当前 revision 的注入读数可更新 `m3`，恢复真实转发后回到真实读数；
  - 暂停真实波形 > 2.5 s（连接与设备状态仍正常）时显示“帧已陈旧 / 可能等待触发或链路缓慢”提示且不判故障；恢复后提示消失；
  - 通过测试侧 WS 路由关闭页面侧连接模拟同实例短时断连：验证重连提示、自动建立新连接、恢复当前代次波形、不重放写命令。
- 对 `GET /api/state` 与 WS `state` 的 `mock` 仅做浏览器侧显示注入（不改后端/不点击写按钮），验证模拟模式、硬件模式（明确显式 apply 会连接并配置真实 ART、可能中断采集）和未知模式（不作“不会访问真实设备”的假定）三态提示，注入页面全程无写请求。
- 其余全部走真实核心：初始只读加载 → 显式 apply（模拟器）→ Canvas 波形与元数据/图例 → 通道选择重连 → 同实例断连自动重连 → 显示过滤/null 绘制/慢帧提示 → 新增/编辑/单行删除 Mean/完整快照/读数配对/校验错误/清空草稿/空数组提交 → 配置保存/回读/未知字段与 `feedback_workers=[]` 保留 → 停止服务后的断连提示 → 新实例刷新回读草稿且不自动应用 → 重启后显式 apply/提交 → 390px 窄屏与基础无障碍/控制台错误检查。
- 该脚本断言的是前端行为契约（含脚本自检、DOM 文本、请求体结构、配置文件内容与 Canvas 非背景像素）；后端权威行为另有 `tests/` 定向测试，不以此脚本代替。

### 最近一次实测（本机，隔离临时目录）

- `npm run typecheck`：通过（`vue-tsc --noEmit`，无输出）。
- `npm run build`：通过（Vite 7.3.8），产出 `dist/index.html` 1.36 kB、`dist/assets/index-D0tx3Djf.js` 189.81 kB（gzip 64.74 kB）、`dist/assets/index-DcseYJ0B.css` 27.92 kB（gzip 6.58 kB）。
- `node scripts/smoke.mjs`（等价 `npm run smoke`；真实 Edge + Playwright-core、真实 mock 后端、隔离临时 `USERPROFILE`/cwd/随机端口）：**221 项断言全部通过**。最近一次临时目录为 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-8CSJwX`（含 `screenshots/`、`server.log`、`home/.digital_scope/config.json` 与 `work/logs/`），未触碰真实 `~/.digital_scope`、仓库 `logs/`、项目默认配置；未连接真实 ART。本机运行约 31 s；审阅修正后另在同一全新无 Qt 临时 venv 中通过 221 项断言（30.88 s）。
- 说明：504 / rejected 响应与 WS 显示消息（旧代次、错误来源、含 null、旧/匹配 revision 的读数）均为浏览器侧 route 注入，用于验证前端边界；未注入的请求全部打到真实 mock 后端。`smoke.mjs` 是开发验证工具，不代替 `tests/` 中的权威接口/核心测试。
- 未连接真实 ART、未运行 Python 全量回归、未做真机/真实输出验收；这些由 lead 按权限另行安排。

## 已知风险与后续（第一阶段边界）

- 单操作员、同源本机；多页面可同时写入，没有缓存 revision 的原子防覆盖（沿用迁移计划约定）。
- WS 握手鉴权失败在浏览器侧通常表现为异常关闭（1006），前端会按退避自动重连；若 cookie 未下发/已失效，会显示 `session-warning` 并持续重连提示，需刷新通过 `/` 打开的页面。
- 后端 1008 拒绝不会自动循环重连；需用户调整通道或点击“重新连接”。
- 未实现第二阶段的反馈编辑/真实输出放行、Ratio/其它标量编辑、趋势/平台告警、设备 test/retry、窗口交互等；页面只读展示对应已生效测量或缺口说明，不提供虚假入口。
- 服务重启会轮换会话令牌；旧页面必须刷新才能写入/重连 WS（见上）。第一阶段不提供跨重启的浏览器会话保持或命令恢复，符合“新实例标识区分旧编号、旧命令不重放”的契约。
- 浏览器的 `AbortController` 超时为 20 s（后端默认 `action_timeout_s=10 s`，故正常会先收到 504）；客户端超时同样按结果未知处理，不重试，也不会撤销后端命令。
- `frontend/dist/` 已由根 `.gitignore` 的 `!frontend/dist/` 规则纳入版本管理；`frontend/node_modules/` 忽略。若清理/克隆后 `dist` 缺失，重新执行 `npm ci && npm run build` 即可（`scope/web.py` 缺构建资源会在启动前明确失败）。
