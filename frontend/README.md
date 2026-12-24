# ART 数字示波器 · 桌面反馈监控与波形诊断

`frontend/` 是 `codex/vue` 第二阶段的可运行单页应用（Vue 3 + Vite + TypeScript），由 `scope/web.py` 同源托管。它只拥有本地草稿、选择、颜色、趋势/告警显示状态与视野；设备健康、生效配置、测量 revision、读数和反馈运行状态全部来自服务端权威投影（`GET /api/state`、`GET /api/config`、`GET /api/feedback` 与显式写请求回执），不自行连接设备、不推断许可、不自动放行真实输出。页面按服务端 `mock` 状态显示访问范围：`--mock` 时只使用模拟器；**非 mock 硬件模式下，显式 apply/test/retry 会访问真实 ART 设备，请先核对设备名、接线与触发条件**；状态未确认时不作“不会访问真实设备”的保证。

## 桌面使用路径

- **反馈监控**是首页。15 路以内单列，16–30 路分两列纵向排，状态变化时行不跳动。悬停页眉的状态计数（如“30 项已暂停”）可预览下一项的任务编号，连续点击可按表序循环定位，不会提交暂停或恢复命令。双列下可输入 Worker 编号、测量标签或名称，回车循环定位，Esc 清空。
- **实收**来自 Worker 的 `last_value`。偏离取近 60 秒有效测量显示点的均值减去设定值，σ 是这些点的总体标准差。前者看长期偏高或偏低，后者能发现均值接近目标时的振荡。一个点不显示 σ。初始观察线取 10 mV 和 3 mV，设为 0 可分别关闭，仅标记运行中且有至少两个样本的电压项。比值无单位。提示只辅助观察，不能判定锁定、联动输出或修改 PID。
- **趋势**可选最近 1、4、8 小时，观察时间不足时先展开已有时段。长图显示均值、最小至最大范围和当时目标。悬停查看某一分钟，点选固定后右图按秒展开，点“回到最新”返回近 60 秒。时间取本页收到有效测量的时刻，历史仅驻留当前标签页内存，刷新清空，离线时段不会补录。设备换代、测量定义变化或任务改绑时清理受影响的记录。
- **波形诊断**按生效测量 tag 联动主图、两块固定小屏、一块预览屏、测量行和订阅任务。普通切页保留视野，“定位波形”才缩放到标量窗口。以默认配置为例，选 `w0` 可到 `m18` 的 CH5、96–103 ms。从右下角反馈任务返回反馈监控会保留该任务。多任务订阅同一测量时可切换，Ratio 同时关联分子、分母所在通道。
- **查电压**可输入 `35 ms`、`CH5 31-39 ms`、标签或 Worker 编号。主图单击固定时间，拖动查询区间，重叠窗口按通道和标签列出。读数取当前波形显示点的最近值或区间极值，显示流经过抽取，结果带 ≈。时间、电压和清除键分列显示，同一查询下实时读数更新时，匹配窗口的按钮保持原位。历史分钟只回看测量趋势，主示波器始终显示当前帧。
- 页眉左侧的两个主视图与四个工具入口相邻，右端可切换陶白色和石墨色。打开工具页后，左上的返回键会标明原来的主视图。切页重新锁定窗口，不会自动提交草稿或放行输出。

### 桌面工具页

| 入口 | 常用操作 |
| --- | --- |
| 采集设置 | 左侧修改设备、采样与触发草稿，并核对当前生效配置。右侧对照各通道量程。底部区分草稿测试、应用与按最近生效配置重试，可分别回看回执。 |
| 测量编辑 | 主波形旁查看生效列表，下方编辑完整测量草稿。按标签、显示名、通道或任务号查找，点行同步定位两个列表。点订阅编号打开反馈任务管理，同一测量有多个订阅时可选任务。 |
| 反馈任务管理 | 按任务、订阅测量或输出地址搜索。右侧核对实收、目标、误差、近 60 秒订阅测量、PID 和输出链路。可直接打开长期趋势、测量编辑或示波定位。切到其他任务后可以点“返回…的编辑草稿”继续原任务。 |
| 配置文件 | 对照文件来源、待保存的设备与测量草稿，以及恢复时将使用的反馈列表。运行任务的参数编辑不会写回文件。显式空列表会在恢复时清空任务。“从文件加载并应用”选择本机 JSON 后校验、替换草稿并依次自动应用设备、测量与反馈。 |
| 多路趋势 | 从测量编辑或波形诊断进入，按测量查找、单独显示或叠加比较。移动指针按同一帧核对读数，缺失值显示为横线。可回到波形诊断定位来源。 |
| 运行详情 | 从状态栏查看实例与连接、设备与输出许可、测量版本、任务计数和恢复进度。最新测量帧和帧龄与测量页同步。 |

## 第二阶段能力与边界

- 已实现：
  - 设备完整草稿与显式应用（`POST /api/device/apply`）、通讯测试（`POST /api/device/test`，当前草稿，不应用/不改代次）、人工重试连接（`POST /api/device/retry`，`{}`，最近生效配置、不读草稿）、非模态故障区与按 `incident_id` 去重的提醒。
  - 最多 4 路原生 Canvas 波形（WS 显示流）、固定通道配色、标量测量半透明窗口/边界/题注、按标签选择与定位、窗口默认锁定/选中解锁拖动或数字编辑、滚轮缩放/区间读数/Shift 拖动平移/恢复视野。
  - Vpp / Vmax / Vmin / Mean / Ratio 完整草稿编辑与 11 字段完整快照提交；Mean 平台检查（`plateau_check` / `plateau_abs_v` / 界面百分比→提交比例的 `plateau_rel`）；平台告警同 tag 30 秒去重（反馈继续、不清测量值、旧快照不提醒）；原生 Canvas 趋势（每 tag 约 3,600 点、显示抽取 ≤600 点、图例显隐、缩放/平移/恢复、换代/改定义清理）。
  - 反馈实时状态 + 完整 PID/目标编辑、新增（active 测量 tag、自动未占用 `wN`、none/AD9910/RTMQ/DAC 完整字段）、PID/target 版本约束、暂停/人工确认 `resume`/移除、确认对话框与回执/未知提示。
  - 配置“另存为…”（浏览器保存对话框写所选文件，不写默认用户配置）/回读、显式“应用当前草稿的测量与反馈”（`POST /api/config/restore`，不应用 device、不写文件）、启动恢复状态展示与 `applying_*` 有限轮询。
  - “从文件加载并应用”：选择本机 JSON → `POST /api/config/load` 校验（不写盘不应用）→ 替换草稿 → 自动 `POST /api/device/apply` → 设备 `applied` 后自动 `POST /api/config/restore`；设备未应用即停止，失败/未知不自动重试，不写用户配置文件，真实反馈目标仍需人工放行。
  - 代次与 revision 过滤、旧结果清理、未知结果不自动重试、启动只读不写。
- 明确边界：真实输出仍由核心健康/帧时效/测量版本/人工许可裁决，`resume` 回执不表示运行或已许可；由启动/显式恢复或目标更新得到的带真实目标任务保持暂停，健康 ART 上直接新增的真实目标按核心既有规则运行（模拟/无许可/故障时暂停）；没有自动恢复真实输出。多用户/远程/配方/数据库、趋势持久化/导出、跨重启资源账本不在本阶段；本页验证为隔离 mock/构建，不声明实机验收或全量回归。

## 环境与命令

- 构建沿用 Vite 7 的 Node.js 要求 `^20.19.0 || >=22.12.0`。`test:observations` 使用 Node 的 `--experimental-strip-types`，建议用 Node 22.12+，本次使用 Node `v26.15.0`、npm `11.21.3`。
- 依赖：运行时仅 `vue`；开发依赖 `vite`、`@vitejs/plugin-vue`、`typescript`、`vue-tsc`、`playwright-core`（仅可选浏览器冒烟使用，不会下载浏览器）。
- 无 CDN、外部字体、遥测；所有图标/字体为系统字体或内联 SVG。

```powershell
cd frontend
npm install            # 或 npm ci（package-lock.json 已提交）
npm run typecheck      # vue-tsc --noEmit
npm run build          # 先 typecheck，再 vite build → frontend/dist/
npm run test:observations  # 有界时间序列、观察统计和不等距显示点
npm run test:desktop       # 仅浏览器注入合成数据，检查桌面布局和双向索引
npm run smoke              # 真实 Edge/Chrome + 隔离的 Python 模拟服务
```

### 由 Python 服务同源运行（推荐 / 验收方式）

前端生产构建由唯一后端入口托管，默认 `GET /` 设置可读 cookie `scope_session`，所有写请求自动携带 `X-Scope-Token`（前端从 `document.cookie` 读取）。**请通过服务根地址 `/` 打开页面**，不要直接打开 `dist/index.html` 或 `file://`。

```powershell
# 仓库根目录；--mock 只允许显式 apply 后启动模拟器，不连接 ART
.\.venv\Scripts\python.exe -X utf8 -m scope.main --mock --no-rpyc --port 8000
# 浏览器打开 http://127.0.0.1:8000/
```

`scope.main` 产品入口默认开启启动恢复：启动后自动恢复配置中的 `measurements` 与 `feedback_workers`（不应用 device、不打开设备、不等待帧；真实目标保持暂停）；前端只读展示 `state.restore`，在 `applying_*` 阶段有限轮询。`ScopeApplication` 构造默认 `restore_config_on_start=False`，供测试/嵌入调用方显式开启。

验收请使用临时配置目录与临时 cwd（避免写入仓库 `config/config.json` 与仓库 `logs/`）：把 `SCOPE_CONFIG_DIR` 指向临时目录（默认用户配置随之落到 `<临时>/config.json`），并让 Python 从临时 cwd 启动、用 `PYTHONPATH` 指向仓库，`logs/hardware.jsonl`、`logs/plateau.log` 就落在该临时 cwd 内；`USERPROFILE`/`HOME` 仍用于隔离历史默认目录 `~/.digital_scope/history`。`npm run smoke` 已自动完成这套隔离。

### 开发模式（可选）

`npm run dev` 启动 Vite（`127.0.0.1:5173`）并把 `/api`（含 WS）代理到 `127.0.0.1:8000`。**注意：** 此模式下 `GET /` 由 Vite 提供，不会经过 Python 服务，因此不会下发 `scope_session` cookie；写请求会被服务端 403 拒绝，页面会显示“未检测到本地会话 cookie”提示。开发时若需写操作，推荐直接访问 Python 服务托管的生产构建；本仓库不承诺 dev 模式完成 cookie 引导。

## 目录结构

```text
frontend/
├─ index.html                  # 同源入口；lang=zh-CN；内联 SVG favicon
├─ package.json / package-lock.json
├─ tsconfig.json / env.d.ts / vite.config.ts
├─ src/
│  ├─ main.ts / App.vue        # 桌面双页与工具面板、初始只读加载（state/config/feedback → WS）
│  ├─ style.css / desktop.css  # 基础样式、双主题、桌面布局与焦点
│  ├─ tools.css                # 工具页、表格、回执和编辑布局
│  ├─ types.ts                 # 与 scope/web.py 固定的 DTO 类型（含 restore、反馈编辑、故障/平台告警）
│  ├─ format.ts                # 中文状态标签、固定通道配色、数值/时间格式（纯展示）
│  ├─ drafts.ts                # 设备/测量草稿模型、校验、载荷/配置写回（纯函数）
│  ├─ api.ts                   # 同源 fetch 封装、cookie/token、超时与错误归并
│  ├─ store.ts                 # 响应式状态、WS 重连、写请求语义、趋势/告警/恢复轮询、派生读数
│  ├─ workspace.ts             # 选择、页签、工具、按当前测量标签关联订阅
│  ├─ watchHistory.ts          # 近 60 秒统计、秒/分钟聚合、时轴刻度
│  ├─ voltageProbe.ts          # 波形最近显示点与区间极值
│  └─ components/
│     ├─ StatusBar.vue         # 导航、观察提示、模式/连接/设备状态与代次
│     ├─ RunDetails.vue        # 实例、设备、许可、测量、任务与恢复详情
│     ├─ RestoreStatus.vue     # state.restore 只读展示与有限轮询提示
│     ├─ DeviceFaultAlerts.vue # 非模态故障提醒（incident_id 去重、人工重试）
│     ├─ DevicePanel.vue       # 已生效摘要、完整 7+10 字段草稿、apply/test/retry、故障区
│     ├─ FeedbackBoard.vue     # 反馈监控、查找、观察线、实验趋势与分钟细节
│     ├─ DiagnosticDesk.vue    # 主图、小屏、测量索引与订阅联动
│     ├─ HistoryChart.vue      # 缩略图、长短趋势、预览与固定屏共享的 Canvas
│     ├─ WaveformCanvas.vue    # 时间检索、波形读数、通道选择、窗口锁定/拖动/定位/缩放
│     ├─ MeasurementEditor.vue # 已生效测量与完整标量/Ratio/平台检查草稿
│     ├─ PlateauAlerts.vue     # 平台告警与定位
│     ├─ TrendCanvas.vue       # 同帧读数、筛选、单路或叠加趋势、缩放/平移/恢复
│     ├─ FeedbackPanel.vue     # 任务索引、选中任务详情、新增/编辑/暂停/恢复/移除/确认
│     ├─ ConfigActions.vue     # 来源/保存/回读/显式恢复/保留语义
│     └─ NumberInput.vue       # 受控数值输入（空/非法→null，不悄悄替换 0）
└─ scripts/
   ├─ browser.mjs              # 系统浏览器发现、回环端口选择
   ├─ desktop.mjs              # 桌面合成数据、双页和六个工具页的布局与联动
   ├─ observations.test.mjs    # 无浏览器的观察统计与读数测试
   └─ smoke.mjs                # 真实浏览器配合隔离的 Python 模拟服务
```

组件使用 Vue 与原生 Canvas。小屏展示当前测量近 60 秒的变化，虚线标示当前设定参考。多路对比仍可从“多路趋势”进入 `TrendCanvas.vue`。

## 接口与行为约定（与 `scope/web.py` 对齐）

| 能力 | 请求 | 前端行为 |
| --- | --- | --- |
| 初始读取 | `GET /api/state`、`GET /api/config`、`GET /api/feedback` | 只读并行；不发送任何写请求、不自动应用/恢复。失败显示错误条并允许手动重试读取；`feedback` 读取失败不阻止其它区域。 |
| 设备应用 | `POST /api/device/apply`，body `{art_params, device_config}` | `art_params` 恰好 7 个字段、`device_config` 恰好 10 个 `DeviceConfig` 字段；`channels_enabled` 由 `ai_channels` 同步为连续 0-based 列表；量程数组保留已有条目并按通道索引补默认值（`vertical_ranges` 5 V、`min` −10 V、`max` 10 V）；`duration` 不进入 apply 载荷。仅 `ok:true && outcome=applied` 显示已应用。 |
| 设备通讯测试 | `POST /api/device/test`，body 同 apply | 发送当前草稿（7+10 字段）；独立 pending/结果（`data-phase`：idle/pending/passed/failed/unknown）；仅 `ok:true && outcome=test_passed` 显示通过；`mock` 显示未执行/未通过，不伪报成功；不改变代次/`config_revision`，不应用草稿。 |
| 设备重试 | `POST /api/device/retry`，body `{}` | 独立 pending/结果（idle/pending/accepted/failed/unknown）；核心用最近已生效配置、不读草稿；`ok:true` 且 outcome `applied`/`restored` 显示“请求已完成”，不表示草稿已应用、设备已健康或输出已放行；`mock`/`invalid` 等如实显示。 |
| 测量提交 | `PUT /api/measurements`，body `{specs}` | 每条 spec 恰好 11 个 `MeasurementSpec` 字段（`tag, channel, start_ms, end_ms, feature, semantic, numerator_tag, denominator_tag, plateau_check, plateau_abs_v, plateau_rel`）；剥离 `name`/`channel_name`/未知字段；空数组 `[]` 可清空。仅 `applied` 更新生效状态；`status.revision` 为处理器当时版本；旧读数/revision 清理。 |
| 反馈编辑数据 | `GET /api/feedback` | `{ok, workers:[{worker_id, measurement_key, status, pid_revision, pid_config(10 项), target}], running_count, total_count}`；用于表单初值与 `pid_revision`；`state.feedback` 的 worker 集合/revision 变化或命令完成后重新读取。 |
| 反馈新增/编辑/批量 | `POST /api/feedback/workers`、`PUT .../{id}/pid`、`PUT .../{id}/target`、`POST /api/feedback/batch` | body 字段严格对齐后端；PID 和 target 更新都带 `expected_pid_revision`；`target` 可 `null`（无目标/移除）；批量恢复保留 `expected_measurement_revision`；仅 2xx `ok:true` 视为成功，失败不改本地生效视图。 |
| 反馈暂停/恢复/移除 | `POST .../{id}/pause`、`POST .../{id}/resume`、`DELETE .../{id}` | pause/resume body `{}`、remove 无 body；暂停直接提交，恢复和移除需确认（`resume` 对真实目标明确“人工放行/恢复输出”）；`resume` 回执不把任务标为 running，运行状态以 `state.feedback` 为准。 |
| 配置读取 | `GET /api/config` | 回填设备/测量草稿、来源 `user/default/missing` 与 `feedback_source`；读取不写文件、不应用。 |
| 配置保存 | `PUT /api/config`，body `{config}` | 仅保存完整配置草稿（未知顶层字段、`channels`、`params/config` 未知字段、测量行 `name/channel_name`/未知字段原样保留；`feedback_workers` 显式 `[]` 保持为空、缺失保持缺失）；不应用到设备/测量/反馈。 |
| 配置加载 | `POST /api/config/load`，body `{config}` | 校验页面提交的外来配置文档并返回规范化副本与 `source:"file"`、`feedback_source:"file|none"`；不写文件、不读服务端路径、不应用；写守卫与写请求相同。前端随后替换草稿并自动 `POST /api/device/apply` → `POST /api/config/restore`；文件缺 `device`/`measurements` 段时不自动应用（只回填草稿并提示）；任一步失败/未知停止且不重试。 |
| 配置恢复 | `POST /api/config/restore`，body `{config, restore_feedback:true}` | 用当前完整草稿文档（含当前测量草稿与 `feedback_workers` 原样语义）显式恢复；不应用 device、不写文件；仅 `ok:true && outcome=applied` 显示完成；`feedback_failed` 分开显示“测量已生效、反馈未恢复”；失败/取消/未知不自动重试。 |
| 波形流 | `WS /api/stream?channels=0,1,2,3&points=12000&hz=10` | 通道来自选择，最多 4 路、至少 1 路（升序，0-based）；`points` 是可见通道共享的显示点总预算，前端按每路 3000 点 × 通道数发送（上限 12000）；选择变化关闭旧连接并用新参数重连；重连只读状态，不重放任何命令。 |

`GET /api/state` 与 WS `state` 还包含只读 `restore`：`{known:true, restore_id, source:"startup|web|none", phase:"idle|applying_measurements|applying_feedback|applied|failed|cancelled", outcome, message, measurement_revision}`。恢复不新增 EventBus topic，WS 不单独推送恢复阶段变化；前端在 `applying_*` 期间以 250 ms 间隔轮询 `GET /api/state`（最多 60 次/约 15 s），到终态/上限即停，超限提示不视为完成；支持手动“刷新恢复状态”。

### 写回执与未知结果语义

- 设备/测量只有 HTTP 2xx 且 `ok === true` 且对应成功 outcome（apply=`applied`、test=`test_passed`、measurement=`applied`）才显示“已应用/测试通过”并更新生效视图。
- 反馈命令：HTTP 2xx 且 `ok:true` 为成功；HTTP 200 `ok:false` 为已知业务拒绝；503（`queue_full`/`service_stopping`/不可用）为已知未执行；504 为 `outcome=unknown`/`error_code=wait_timeout`。命令成功后重读 `state` 与 `GET /api/feedback`；无论成功/失败/未知都只重读、不自动重发。
- 配置恢复：`applied`（ok:true）显示完成；`feedback_failed` 显示部分完成；`cancelled`、`measurement_*` 与其他 `ok:false` 显示未生效；504/客户端超时/网络异常/无法解析/未给明确 outcome 一律显示“结果未知，已重读状态与反馈任务”，不自动重试。
- 设备 test/retry：只有明确 `test_passed` 或 `applied`/`restored` 才显示成功/已受理；`mock`/`invalid`/`failed` 等如实显示；504/网络异常/无法解析显示未知并重读状态。
- 已知拒绝保留完整 `message`、`outcome`、`request_id`、`change_id`、`error_code`、HTTP 状态；未知结果自动 `GET /api/state`（反馈/恢复另重读 `GET /api/feedback`），**不自动重试写请求**，不把草稿标成已生效。
- 等待中：按钮禁用并显示本地待定请求编号与“等待结果…”；服务端 `request_id` 在回执到达时显示。设备 apply/test/retry、测量、配置保存、反馈命令、恢复各有独立 pending 状态；恢复或反馈命令 pending 时阻止并发的冲突写操作（避免与未投递恢复竞争）。
- 客户端超时只结束浏览器等待（`AbortController`），不会声称后端命令被撤销；`scope/web.py` 不取消核心 Future。客户端等待上限：普通读 10 s、普通写 20 s、设备 test/retry 30 s、配置恢复 60 s（后端默认 `action_timeout_s=10 s`，故正常会先收到服务端回执；恢复另有每阶段 `restore_timeout_s=10 s`）。
- 设备回执完成后也重读 state，避免用历史回执当作当前设备状态；刷新/重连只读现状。
- 反馈命令回执框（`feedback-command-result`）完成后面板底部仍可手动“关闭”（`feedback-command-dismiss`，等待回执期间禁用）；`ok` 回执 8 s 后自动收起，`failed`/`unknown` 保留到手动关闭或下一次操作。收起只清除显示，不改变 `state.feedback`、输出许可或已重读的编辑数据。

### 状态与读数的“未知不默认”语义

- `device.known !== true` 或未读取到 state：显示 `UNKNOWN · 状态未知`，不显示 STOPPED/健康/空闲；没有波形也只在设备状态为 `healthy/simulating` 且连接正常时解释为“等待触发/尚无波形帧”，设备故障（`stalled/error/fatal`）与 `message` 原样以服务端为准。
- 故障提示只在 `requires_attention === true` 时出现：同一 `instance_id + incident_id`（无 incident 时按 message）只提示一次；状态刷新/新帧不重复追加；新 incident 可再次提示；权威状态明确不再需要关注或实例变化时收起；状态未知不当作恢复、不清除当前故障提醒；最多保留 8 条。设备页故障区始终反映权威字段。
- 波形只在 `device_generation === 当前 device.generation` 且 `source === 当前 device.source` 时绘制；测量消息只在 `device_generation` 与 `measurement_revision` 均匹配当前 state 时显示。
- 当前读数 `activeFitted` 只接受同时匹配“当前设备代次 + 来源 + 当前 measurement revision”的快照，并在 WS `measurement` 与 `state.latest_fitted` 中取 `sequence_num` 更新者；`tag_versions` 用于“定义版本”列；不匹配显示等待本帧/本版本，不用旧结果填充。
- 收到 state 中设备代次/来源变化、`measurement.revision` 变化或实例更换：立即清除旧波形与旧读数；旧 revision 的快照不触发平台告警、不进入趋势、不更新读数。
- 断连时清除旧波形，波形区显示“连接断开，正在重连…”并自动指数退避（约 0.75 s 起，上限 8 s）；同实例链路瞬断恢复后自动重连成功，重新收到 `state` 与当前代次波形（不重放任何写命令）。服务端以 1008 拒绝（会话/参数）时不循环重连，显示错误与“重新连接”按钮（调整通道也会重连）。
- **服务重启与 cookie：** 每个 Python Web 实例生成新的随机会话令牌；重启服务后旧页面持有的 `scope_session` 对新实例无效，WS 自动重连会得到 403（认证契约）。因此跨服务重启需刷新页面，让 `GET /` 下发新 cookie 并读取新实例状态；刷新本身不会自动应用配置或重放旧命令。同实例内的短时断连无需刷新即可自动恢复。
- 波形帧龄超过 2.5 s 且连接正常、设备仍报告采集状态时，显示“当前波形帧已陈旧（可能等待触发或链路缓慢）”，不作为故障判断。
- `feedback.known:false` 显示“未知”，不伪装空闲、不显示 0 个任务作为事实、不提供改变运行时的操作；`state.feedback` 与 `GET /api/feedback` 分别用于实时状态与编辑数据，编辑失败时不覆盖运行时视图。

### 设备：测试、重试与故障

- 设备页三个按钮语义分离：**应用设备配置**（提交草稿并启动）、**测试硬件通讯**（提交当前草稿，不应用/不改代次/配置版本）、**重试连接**（`{}`，核心用最后生效配置，不读草稿；仅可恢复上下文接收）。底部按操作分别保留回执，默认选中最近一次操作。`apply` 进行时禁用其他设备写操作。
- 故障区（`device-fault`）显示 `state`、`incident_id`、`message`、`recovery_attempt`、日志提示与人工重试入口；提醒条（`DeviceFaultAlerts.vue`）为顶部非模态栈，可关闭单条提醒但保留设备页故障区；关闭提醒不影响重试按钮。
- 重试不会改变页面草稿；测试不会把草稿标成已应用；`test_passed` 或 `restored`/`applied` 均不表示真实输出已放行。

### 完整测量、窗口、趋势与平台告警

- 草稿行支持 feature `Mean`/`Vpp`/`Vmax`/`Vmin`/`Ratio`；标量行可编辑 tag、显示名（草稿字段）、通道、起止时间、`semantic`；Mean 额外提供平台检查三字段。Ratio 行只编辑 tag/显示名、`semantic`、分子/分母（从本快照内可用标量 tag 选择），不带通道/时间窗输入；校验拒绝重复 tag、空 tag、分子=分母、自引用、非法窗口/通道（业务合法性仍由后端裁决）。
- Mean 平台检查：`plateau_check`（默认关）、`plateau_abs_v`（V）、`plateau_rel` 以百分比输入、提交时换算为比例（5% → 0.05）；旧配置回读按比例换算显示；未启用时字段保留。
- 窗口交互：点击测量行或画布标注选择稳定 tag；通道固定配色（0–15）在波形、图例、测量行、窗口与趋势一致；选中只突出，不改变缩放；定位按钮/双击行显式缩放到窗口及两侧；选中隐藏通道时临时显示该通道。诊断联动取已生效定义，只有明确选择草稿行时才按草稿编辑。默认锁定；选中草稿标量行并点击“解锁窗口编辑”后才可拖动边界/整体或修改起止数字；拖动中只显示预览与“待提交”，松开（有移动时）只提交一次完整有效快照；解锁后数字在 change/blur 结束提交一次；pending 期间防重复，不连续写。取消/无效草稿不提交。滚轮缩放、Shift + 左键或中键拖动平移、恢复默认视野与选择/定位互不覆盖。
- 平台告警：当前配对快照的 `plateau_quality.exceeded` 项进入非模态列表（均值、Vpp、limit、窗口、tag），提示“反馈继续运行，请核对窗口位置”；同 tag 30 秒内不重复提示，30 秒后可再次提示；关闭仅移除该条显示；身份（实例/设备代次/来源/测量 revision）变化时清空旧提醒；不暂停 worker、不清除有效测量值、不修改状态告警字段。
- 趋势：按帧累积当前配对且有限、无无效原因的有效读数；每 tag 环形缓冲 3,600 点（超出裁掉最旧），绘制时保留极值抽取至 ≤600 点；设备换代/来源变化清空；测量 revision 变化保留未改定义 tag（重置帧号去重，让新版本第一帧可记录）并移除被删/改定义 tag；图例点击显隐、滚轮缩放、拖拽平移、恢复视野，按当前可见时段抽取极值以便放大后查看局部细节；无数据/全隐藏有明确空态；仅在浏览器内存，刷新清空、不写回、不持久化。

### 反馈：编辑、CRUD 与人工放行

- 任务索引与详情取自 `state.feedback.workers`。`GET /api/feedback` 补全与当前任务编号和 PID 版本匹配的参数及目标。`known:false` 时隐藏任务与写入入口，关闭确认对话框，保留未提交的草稿。已移除任务不会因旧的参数列表重新出现。
- 新增：仅当前 active 测量 tag 可选（无 active 项时按钮禁用并说明）；`wN` 自动生成未占用编号且只读；链路 none/AD9910/RTMQ/DAC 完整字段与默认值（AD9910 `192.168.1.100:3251`/`0x0D11`/profile 0；RTMQ `192.168.1.100:18861`/板卡 0/边带 0；DAC 端口 `18863`/scale 1.0；IP 需填写）；真实目标显示风险提示（健康 ART 上新建可能直接运行；模拟/不健康/失效时暂停；恢复或 target 变更后暂停待人工放行）。客户端提示/校验保留旧 Qt 输入范围：preset ±1000、Kp/Ki/Kd ±10000、i_limit/output_limit/deadband 0–1000、DAC scale ±1000、`window_size` 1–10000、`trend_window` 0–1000、`max_error_ratio` 0–1，以及端口 1–65535、AD9910 profile 0–7 与 device_id 十六进制、RTMQ card_index/sbg_channel 0–255；错误进入 `feedback-add-validation` / `feedback-edit-validation` 且不发请求，业务校验仍由 Manager 裁决。测量项为 Ratio 且链路为 AD9910/RTMQ 时显示非阻断链路提示（`feedback-ratio-chain-warning` / `feedback-edit-ratio-chain-warning`），不阻止保存、不写入校验错误。
- 编辑打开时记录 `pid_revision`。单独更新 PID 或目标时以该版本作为 `expected_pid_revision`。同时修改时先提交 PID，重读 `GET /api/feedback` 版本精确递增 1 才提交目标。PID 被拒绝、刷新失败或发现并发改写时不提交目标。若 PID 已确认而目标未提交或未获确认，保留原输入并锁定旧表单，需“重新读取最新编辑数据”后再修改。同一服务内删除或批次移除后同名重建不复用旧版本。“无目标”用 `target:null` 显式移除。目标更新后按核心暂停状态提示人工放行。
- 暂停/恢复/移除：pause 直接发送（带 pending 防重）；恢复、移除与编辑保存使用模态确认对话框（Esc 取消）；带真实目标的恢复文案为“确认人工放行 / 恢复输出”；`resume` 后不将列表中的状态改为 running，只重读 state/feedback，按核心 `status`/暂停原因展示（mock/不健康/测量失效等核心保持暂停并显示原因）；移除后重读列表与状态。
- 命令 pending 时阻止并发反馈写与显式恢复；成功/失败/未知均刷新 state 与编辑数据；RESTORE pending 或其它设备/测量/配置写 pending 时，不允许并发恢复（提示冲突原因）。

### 草稿、配置与恢复

- 设备状态推送**绝不**回填设备/测量草稿；只有启动读取与显式“重新读取配置”会替换草稿。
- `ai_channels` 编辑时同步 `channels_enabled` 与量程数组；连续模式下若 ART 触发源是原通道范围内的 `aiN` 且新范围不含它，会自动调整为首个新通道并在界面提示。`duration` 与 `record_length` 双向联动（钳制到 ≥2 点、≤60 s）；`sample_rate` 变化时保持 `duration` 并重算 `record_length`。
- `measurements` 草稿初始来自已保存配置，**不等于**当前已生效 specs：界面分别显示并提示“未提交更改/已生效一致/校验错误”。“另存为…”前要求草稿校验通过；若尚未成功读取过配置，另存按钮禁用，因为导出的配置文档以已读取内容为基底（保留 `channels`、`feedback_workers` 与未知字段）。另存用浏览器保存对话框（`showSaveFilePicker`）选路径与名称写所选文件，**不写** `config/config.json`（默认用户配置）、不应用到设备/测量/反馈；取消或不支持该 API 时不写文件并给出回执；写入前经 `POST /api/config/load` 校验/规范化文档。导出文档的 `feedback_workers` 取自当前运行任务（`GET /api/feedback`，只取 `worker_id`/`measurement_key`/`pid_config`/`target`），所以反馈面板里改的 `device_id`/IP/端口/PID 与任务增删会进入导出文件；读取当前任务失败时沿用文档里的原列表并在回执注明。
- 配置文档保留 `channels`、未知顶层字段、`params/config` 未知字段、测量行 `name/channel_name`/未知字段、读取到的 `feedback_workers` 显式 `[]`/缺失语义（另存为时该段改用当前运行任务）；设备草稿写回 `{params, config, duration}` 旧格式；运行时提交/恢复时 `measurements` 只取 11 个 `MeasurementSpec` 字段。
- 显式恢复面板显示当前草稿将提交的测量条数与 `feedback_workers` 语义（任务数/显式 []/缺失（不创建）/未识别（原样））；按钮在草稿未读取、校验失败、已有写/pending 或恢复 pending 时禁用并说明；结果区分 `applied`、`feedback_failed`（partial：测量已生效/反馈未恢复）、`cancelled`、`measurement_*`、未知/拒绝；恢复只读刷新 state/feedback，不重读配置以免覆盖草稿。
- 启动恢复由后端负责（`scope.main` 默认开启）；顶部显示恢复摘要，运行详情和配置页的 `restore-status`（`data-phase`/`data-source`/`data-restore-id`/`data-outcome`/`data-measurement-revision`/`data-known`/`data-polling`）显示阶段、来源、outcome、测量 revision 与轮询状态；`idle` 紧凑展示，终态/失败/取消给出对应说明，轮询耗尽有提示与“刷新恢复状态”；`applied` 只代表测量+反馈已提交，不代表 device 已应用或输出已放行。
- 页面不读取、也不写保存文件中的真实目标来探测；启动恢复的真实目标只保持暂停，不创建 sender。

## 稳定 `data-testid`（供 Playwright 闭环）

按区域列出当前模板中的稳定标识。`{tag}` 为稳定测量 tag，`{id}` 为 `worker_id`，`{i}` 为草稿行 0-based 索引，`{n}`/`{ch}` 为 0-based 通道号；`:data-*` 属性随节点给出，便于直接断言。

| 区域 | testid |
| --- | --- |
| 导航 | `tab-watch`、`tab-scope`、`open-device`、`open-measurements`、`open-feedback`、`open-config`、`open-trends`、`open-status`、`theme-switch`、`tool-back`、`reconnect-display` |
| 反馈监控 | `feedback-overview`、`watch-row-{id}`、`watch-search`、`watch-detail`、`watch-diagnose`、`watch-manage`、`watch-guides`、`bias-guide`、`sigma-guide`、`watch-hours-{1/4/8}`、`watch-now`、`issue-{issue/biased/noisy/paused/missing}` |
| 波形诊断 | `diagnostic-desk`、`wave-lookup`、`probe-reading`、`probe-matches`、`frame-details`、`index-{tag}`、`monitor-{tag}`、`pin-{i}`、`diagnosis-task-{id}`、`plateau-locate-{tag}` |
| 顶栏/状态 | `statusbar`、`run-details`、`reported-output`、`service-instance`、`service-mode`、`service-running`、`connection-status`（`data-connection=idle/connecting/open/reconnecting/closed`）、`device-state`（`data-state`、`data-known`）、`device-status`、`device-message`、`device-attention`、`device-generation`、`device-source`、`config-revision`、`measurement-revision`、`latest-frame-summary`、`feedback-summary` |
| 引导/通用告警 | `boot-loading`、`state-error`、`state-retry`、`config-error`、`config-retry`、`session-warning`、`service-stopped-notice`、`restore-status`（`data-phase`、`data-source`、`data-restore-id`、`data-outcome`、`data-measurement-revision`、`data-known`、`data-polling`）、`restore-title`、`restore-source`、`restore-meta`、`restore-refresh`、`restore-message`、`restore-polling-note`、`restore-poll-exhausted`、`restore-applied-note`、`restore-failed-note`、`restore-cancelled-note` |
| 故障提醒 | `device-fault-alerts`（`data-alert-count`）、`device-fault-alert`（`data-incident-id`、`data-recovery-attempt`、`data-state`）、`device-fault-alert-retry`、`device-fault-alert-dismiss` |
| 设备表单/故障区 | `device-panel`、`device-draft-form`、`device-name`、`ai-channels`、`terminal-config`、`read-timeout`、`art-trigger-source`、`art-trigger-slope`、`art-trigger-level`、`sample-rate`、`duration`、`record-length`、`acquisition-mode`、`hw-trigger-source`、`hw-trigger-slope`、`hw-trigger-level`、`channels-enabled-summary`、`channel-ranges`、`channel-range-row-{n}`、`channel-range-{n}`、`channel-min-{n}`、`channel-max-{n}`、`trigger-auto-note`、`device-load-notes`、`device-validation`、`device-draft-state`、`device-fault`、`device-fault-state`、`device-fault-incident`、`device-fault-message`、`device-fault-log-hint`、`device-fault-retry`、`device-test`、`device-retry` |
| 设备生效/回执 | `active-device-summary`、`active-device-state`、`active-device-config`、`active-device-none`、`active-device-unknown`、`apply-device`、`apply-result`（`data-phase`）、`apply-pending-request`、`device-test-result`（`data-phase=idle/pending/passed/failed/unknown`）、`device-test-message`、`device-test-pending-request`、`device-retry-result`（`data-phase=idle/pending/accepted/failed/unknown`）、`device-retry-message`、`device-retry-pending-request` |
| 波形/窗口 | `waveform-panel`、`channel-picker`、`channel-chip-{n}`、`channel-toggle-{n}`、`waveform-canvas`、`waveform-legend`、`waveform-legend-{n}`、`waveform-meta`（`data-meta=source/generation/frame/points/rate/age/received`）、`waveform-overlay`、`waveform-stale-note`、`waveform-reconnect`、`waveform-reset-view`、`waveform-view-meta`、`waveform-window-tools`、`waveform-window-lock`、`waveform-window-edit-toggle`、`waveform-window-edit-hint`、`waveform-window-picker`、`waveform-window-preview`、`measurement-window-chip-{tag}`、`measurement-selection-indicator`、`measurement-selection-clear` |
| 测量/读数/告警 | `measurement-panel`、`measurement-search`、`measurement-worker-{tag}`、`measurement-workers-{tag}`、`active-measurement-revision`、`active-measurements`、`active-measurement-{tag}`（`data-selected`）、`active-measurement-locate-{tag}`、`reading-{tag}`（`data-reading-state=value/invalid/waiting`）、`invalid-reason-{tag}`、`reading-meta`、`reading-waiting-all`、`active-measurements-empty`、`active-measurements-unknown`、`measurement-draft-state`、`measurement-add`（Mean）、`measurement-add-ratio`、`measurement-add-note`、`measurement-load-active`、`measurement-clear`、`measurement-submit`、`measurement-submit-hint`、`measurement-draft-rows`、`measurement-draft-empty`、`measurement-row-{i}`（`data-selected`）、`measurement-tag-{i}`、`measurement-name-{i}`、`measurement-feature-{i}`、`measurement-channel-{i}`、`measurement-start-{i}`、`measurement-end-{i}`、`measurement-numerator-{i}`、`measurement-denominator-{i}`、`measurement-semantic-{i}`、`measurement-plateau-fields`、`measurement-plateau-check-{i}`、`measurement-plateau-abs-{i}`、`measurement-plateau-rel-{i}`、`measurement-locate-{i}`、`measurement-delete-{i}`、`measurement-row-error-{i}`、`measurement-validation`、`measurement-warnings`、`measurement-window-edit-toggle`、`measurement-window-edit-state`、`measurement-window-hint`、`measurement-status`（`data-phase`）、`measurement-pending-request`、`plateau-alerts`（`data-count`）、`plateau-alert`、`plateau-alert-dismiss-{tag}` |
| 趋势 | `trend-panel`、`trend-canvas`、`trend-legend`、`trend-legend-{tag}`、`trend-legend-empty`、`trend-all-hidden`、`trend-empty`、`trend-visible-count`、`trend-view-meta`、`trend-frame`、`trend-only-{tag}`、`trend-locate-{tag}`、`trend-show-all`、`trend-reset-view` |
| 反馈列表/详情 | `feedback-panel`、`worker-search`、`worker-measurement`、`worker-diagnose`、`feedback-state-summary`、`feedback-loading`、`feedback-load-error`、`feedback-retry-load`、`feedback-unknown`、`feedback-refresh`、`feedback-restore-note`、`feedback-empty`、`feedback-workers`、`feedback-worker-{id}`、`feedback-worker-status-{id}`、`feedback-worker-measurement-{id}`、`feedback-worker-target-{id}`、`feedback-worker-chain-{id}`、`feedback-worker-pid-{id}`、`feedback-worker-revision-{id}`、`feedback-worker-values-{id}`、`feedback-worker-frames-{id}`、`feedback-worker-pause-reason-{id}`、`feedback-worker-reason-{id}`、`feedback-worker-stop-reason-{id}`、`feedback-worker-sender-error-{id}`、`feedback-edit-{id}`、`feedback-pause-{id}`、`feedback-resume-{id}`、`feedback-remove-{id}` |
| 反馈新增/编辑表单 | `feedback-add-open`、`feedback-add-unavailable`、`feedback-add-none-note`、`feedback-add-form`、`feedback-add-worker-id`、`feedback-add-measurement`、`feedback-add-target-type`、`feedback-add-risk`、`feedback-ratio-chain-warning`、`feedback-add-validation`、`feedback-add-cancel`、`feedback-submit-add`、`feedback-add-ad9910-fields`、`feedback-add-ad9910-ip`、`feedback-add-ad9910-port`、`feedback-add-ad9910-device-id`、`feedback-add-ad9910-profile`、`feedback-add-rtmq-fields`、`feedback-add-rtmq-ip`、`feedback-add-rtmq-port`、`feedback-add-rtmq-card`、`feedback-add-rtmq-sbg`、`feedback-add-dac-fields`、`feedback-add-dac-ip`、`feedback-add-dac-port`、`feedback-add-dac-scale`、`feedback-edit-{id}`、`feedback-edit-form`、`feedback-edit-state`、`feedback-edit-dirty`、`feedback-edit-base-revision`、`feedback-edit-reload`、`feedback-edit-risk`、`feedback-edit-ratio-chain-warning`、`feedback-edit-validation`、`feedback-edit-none-note`、`feedback-edit-cancel`、`feedback-submit-edit`、`feedback-edit-target-type`、`feedback-edit-ad9910-fields`、`feedback-edit-ad9910-ip`、`feedback-edit-ad9910-port`、`feedback-edit-ad9910-device-id`、`feedback-edit-ad9910-profile`、`feedback-edit-rtmq-fields`、`feedback-edit-rtmq-ip`、`feedback-edit-rtmq-port`、`feedback-edit-rtmq-card`、`feedback-edit-rtmq-sbg`、`feedback-edit-dac-fields`、`feedback-edit-dac-ip`、`feedback-edit-dac-port`、`feedback-edit-dac-scale`、`feedback-add-{preset\|kp\|ki\|kd\|i-limit\|output-limit\|window-size\|deadband\|max-error-ratio\|trend-window}`、`feedback-edit-{preset\|kp\|ki\|kd\|i-limit\|output-limit\|window-size\|deadband\|max-error-ratio\|trend-window}` |
| 反馈回执/确认 | `feedback-command-result`（`data-phase=idle/pending/ok/failed/unknown`）、`feedback-command-message`、`feedback-command-dismiss`、`feedback-confirm-dialog`、`feedback-confirm-title`、`feedback-confirm-message`、`feedback-confirm-ok`、`feedback-confirm-cancel` |
| 配置/恢复 | `config-panel`、`config-worker-preview`、`config-empty-risk`、`config-source`（`data-source=user/default/missing/unread/loading`）、`config-feedback-source`、`config-loaded-at`、`config-channels`、`config-feedback-workers`、`config-feedback-note`、`config-draft-summary`、`config-extra-keys`、`config-top-keys`、`config-top-keys-list`、`config-missing-notice`、`config-unread-notice`、`config-save`、`config-reload`、`config-status`（`data-phase=idle/pending/saved/reloaded/failed/unknown`）、`config-save-hint`、`config-pending-request`、`config-restore-block`、`config-restore-target-summary`、`config-restore-draft`、`config-restore-hint`、`config-restore-status`（`data-phase=idle/pending/applied/partial/cancelled/failed/unknown`、`data-outcome`、`data-measurement-revision`、`data-feedback-ok`、`data-restore-id`）、`config-restore-pending-request`、`config-restore-message`、`config-restore-measurement`、`config-restore-feedback` |
| 范围/说明 | `scope-notice`、`mode-access-notice`（`data-mode=mock/hardware/unknown`）、`scope-access-foot` |

索引约定：测量草稿 `index` 为当前草稿数组顺序（0-based）；`active-measurement-{tag}`、`reading-{tag}`、`plateau-alert-dismiss-{tag}` 按稳定 tag；通道 `n` 为 0-based 通道号（`CH1` 对应 `n=0`）。结果/状态节点另含完整可读文本（outcome、request_id、change_id、error_code、HTTP 状态、提示说明），适合直接断言。

## 浏览器冒烟（`scripts/smoke.mjs`）

```powershell
cd frontend
npm run build          # smoke 使用 frontend/dist，先构建
npm run smoke          # 或 node scripts/smoke.mjs [--headed] [--clean]
```

- 自动寻找系统 Edge/Chrome（`C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe` 等；也可用 `SCOPE_BROWSER` 指定）。
- 先屏蔽 `artdaq` 并安装 `scripts.run_offline_tests.offline_guard`，再以 `--mock --no-rpyc` 启动真实 `scope.main`，绑定 `127.0.0.1` 随机空闲端口；`USERPROFILE`/`HOME`、cwd 与 `SCOPE_CONFIG_DIR` 均指向系统临时目录，配置写入 `<临时>/config/config.json`、日志写入 `<临时>/work/logs/`，不触碰仓库 `config/config.json`、仓库 `logs/` 与项目默认配置。结束时只终止本脚本启动的后端进程（`proc.kill()`/`taskkill /PID`，仅用于临时 mock 实例）。
- 第二阶段脚本按新流程重写，分节覆盖：①启动只读与默认启动恢复（device 保持 stopped、无输出许可；真实目标 `w0` 暂停且不创建 sender；测量 revision/条数来自恢复）；②服务端 mock/未知模式访问提示（无写请求）；③设备 test（mock 不伪报）/retry（仅 `{}`）/故障 `incident_id` 去重/新 incident 再提示/504 未知不重试；④通道选择/重连/短时断连恢复/旧代次与错误来源过滤/null 断线；⑤完整测量（标量/Ratio/plateau/11 字段/校验失败不生效/选中 vs 定位/解锁拖动预览与数字单次提交/清空）；⑥平台告警 30 s 同 tag 去重与 30 s 后再次提示、旧 revision 不提示、反馈继续；⑦趋势累积/图例/换代清空与 revision 清理；⑧反馈真实 mock CRUD（新增无目标任务、PID、旧 `pid_revision` 冲突、PID 与目标之间插入另一客户端修改后的旧表单锁定与显式重读、目标改为回环 DAC 后核心暂停、人工确认 resume 仍暂停、`target=null`、暂停/恢复/移除）；⑨配置保存/回读/重启；⑩显式配置恢复（`[]` 只测量、有效批次先测量后反馈、`feedback_failed`、504 unknown 不重试、`cancelled`）；⑪1366×768 桌面/无障碍/无控制台异常。截图含 `01-initial-restored`、`02-device-test-fault`、`04-device-applied`、`05-channels`、`06-measure-applied`、`06b-trend`、`06d-plateau-alert`、`07b-feedback-target-paused`、`09b-explicit-restore-feedback`、`10-desktop` 等（以脚本当前实现为准）。
- 桌面改版前的集成记录：**609 项断言、16 个 section、29 张截图，全部通过（exit 0）**；tests-p2 两次 87.90 s / 87.43 s，lead 最终复核在项目环境 84.45 s、既有全新无 Qt 临时 venv 86.16 s。调试中的失败均逐项定位：多数为脚本时序/选择器问题；lead 独立复核另发现并修复反馈刷新竞态（见“验证记录”与 [NOW](../doc/current/NOW.md)）。
- 504 / 业务拒绝 / 取消 / plateau / 故障 / 旧 revision 等通过 Playwright `route` 或测试侧 WS 注入，仅影响浏览器侧，用于验证“失败/未知/旧快照不伪装、不过度显示、不自动重试”；未被拦截的请求全部打到真实 mock 后端。
- 脚本断言的是前端行为契约（含脚本自检、DOM 文本、请求体结构、配置文件内容与 Canvas 非背景像素）；后端权威行为另有 `tests/` 定向测试，不以此脚本代替。
- 脚本在失败时保留临时目录、`server.log` 与失败截图并打印路径；成功时打印截图目录与断言合计。

### 验证记录

当前构建资源、浏览器环境、验证范围与耗时见 [NOW](../doc/current/NOW.md)。

#### 桌面改版前的第二阶段记录

- 第二阶段最终 lead 复核构建：`npm run typecheck`、`npm run build` 均 exit 0（合计墙钟 15.47 s，构建 35 modules / vite 2.03 s）。最终产物 `dist/index.html` 1482 B（gzip 0.99 kB）、`dist/assets/index-CnJJodbW.js` 347479 B（gzip 109.64 kB）、`dist/assets/index-DYAz4FIU.css` 41102 B（gzip 8.75 kB）。frontend-p2 最终冻结时的 115 项受控验证和 609 项 tests-p2 smoke 针对其当时构建（`index-C73CvNE6.js`）通过；lead 发现反馈刷新竞态后修复并重建为上述最终资产。
- 第二阶段 frontend-p2 真实 Edge headless 验证（最终构建 + 隔离 mock 后端、临时 `USERPROFILE`/workdir、动态端口 18081、临时配置为无目标 `w0`、结束后清理；console/pageerror 均 0）：6 段受控脚本共 **115/115 断言通过**（check2 19/19、check4 41/41、check5 29/29、check6 8/8、check7 9/9、check8 9/9），覆盖 apply/窗口拖动单次提交/趋势保留与重置、反馈编辑/旧 revision 冲突/目标暂停/人工确认 resume 仍被核心拒绝、故障去重与 retry `{}`、显式恢复 applied/`[]` 清空、250 ms 有限轮询与终态即停、平台告警去重与旧告警清理、Ratio 链路提示与范围校验。未浏览器注入启动恢复 failed/cancelled、显式恢复 feedback_failed/partial/cancelled/unknown 与 60 次耗尽路径（逻辑已实现）。
- 第二阶段 `node frontend/scripts/smoke.mjs`：tests-p2 对 `index-C73CvNE6.js` 整跑 **609 项断言全部通过** 两次（87.90 s / 87.43 s，临时目录 `scope-vue-smoke-kv8zIR` / `scope-vue-smoke-9PNUtX`）。lead 独立复核发现 `target=null` 编辑后 `feedback-edit-base-revision` 偶发不刷新，根因是前端 `refreshFeedbackList()` 并发刷新时旧响应被丢弃导致编辑表单用旧 `pid_revision` 重建；已改为 single-flight 刷新循环（并发调用等待最新请求），重建最终 `index-CnJJodbW.js`。另修正 smoke 的确定性：平台告警复用页面实际最后接收的 measurement 快照，drop 窗口冻结 WS state 的 `latest_fitted`。最终 lead 在项目 `.venv` 跑 **609 项断言通过、84.45 s**（临时目录 `C:\Users\79262\AppData\Local\Temp\scope-vue-smoke-tcgALP`），在既有全新无 Qt 临时 venv 中跑同一最终构建/smoke **609 项通过、86.16 s**（`scope-vue-smoke-GsqeCU`）；16 个 section，无 pageerror/console error（仅忽略断连/重启连接日志与注入的 504 日志）。覆盖启动自动恢复、设备 test/retry/故障、504 未知不重试、apply、通道/断连/过滤/null、21 条 11 字段完整快照、选中/定位/窗口单次提交、趋势累积/清理/换代、平台告警 30 s 去重与反馈继续、反馈真实 CRUD/旧 revision 冲突/目标暂停/人工确认 resume 仍被核心拒绝/移除、配置保存回读、重启恢复、显式 restore（`[]`、有效批次、partial、504 unknown、cancelled）、390px 响应式与无障碍。详细过程与临时目录见 [NOW](../doc/current/NOW.md) 2026-12-23 节。**第一阶段 221 项断言与无 Qt venv 记录见 [NOW](../doc/current/NOW.md) 历史段，不代表第二阶段 smoke 结果。**
- 未连接真实 ART、未运行 Python 全量回归、未做真机/真实输出验收；这些由 lead 按权限另行安排。第二阶段浏览器 mock 结果不等于实机验收。

## 已知风险与后续（第二阶段边界）

- 单操作员、同源本机；多页面可同时写入，没有缓存 revision 的原子防覆盖（沿用迁移计划约定）；反馈 PID/target 编辑使用 `expected_pid_revision` 乐观保护，测量提交仍不做缓存 revision 拒绝。
- WS 握手鉴权失败在浏览器侧通常表现为异常关闭（1006），前端会按退避自动重连；若 cookie 未下发/已失效，会显示 `session-warning` 并持续重连提示，需刷新通过 `/` 打开的页面。
- 后端 1008 拒绝不会自动循环重连；需用户调整通道或点击“重新连接”。
- 重启服务会轮换会话令牌；旧页面必须刷新才能写入/重连 WS。不提供跨重启的浏览器会话保持或命令恢复，符合“新实例标识区分旧编号、旧命令不重放”的契约。
- 旧 Qt 测量面板的 A/B 自动名称等纯展示细节未逐一复刻（Ratio 需手动填写 tag/名称，见 [ACTIVE_TODO](../doc/status/ACTIVE_TODO.md)）；反馈旧输入范围与 Ratio 非 DAC 链路提示已保留（仅前端提示/校验，业务仍由 Manager 裁决）。
- 轮询仅在 `state.restore.phase` 为 `applying_*` 时以 250 ms 运行，最多约 60 次/15 s；耗尽显示提示并可手动刷新，不自动重试恢复；WS 不单独推送恢复阶段。浏览器 smoke 未注入启动恢复 `failed`/`cancelled` 与轮询 60 次耗尽路径（后端失败/损坏配置由 `test_phase2_restore` 覆盖，轮询逻辑在 store/组件中），不据此声明这些 UI 路径已浏览器实测。
- 趋势与平台告警仅浏览器内存显示，刷新即清空，不持久化、不作为验收证据。
- `frontend/dist/` 已由根 `.gitignore` 的 `!frontend/dist/` 规则纳入版本管理；`frontend/node_modules/` 忽略。若清理/克隆后 `dist` 缺失，重新执行 `npm ci && npm run build` 即可（`scope/web.py` 缺构建资源会在启动前明确失败）。

## 独立回放（测量历史）

`history.html` 是独立只读回放入口，由 `python -m scope.history_viewer` 同源托管（只允许回环监听；默认静态目录 `frontend/dist`，启动前要求存在 `history.html`）。它只读取已提交到本地历史库的数据，**不导入实时 `store.ts`/WebSocket/写操作，不请求 `/api/state`、`/api/feedback`、`/api/stream`、`/api/config` 或任何写接口**，只调用 `/api/history/meta|items|series|summary|export.csv` 五个只读 GET。无需启动实时示波器、设备或反馈任务即可使用；最后提交之后的最近区间不可见（页面不读取记录器内存、不请求强制 flush）。

### 入口、多入口构建与脚本

- `vite.config.ts` 改为多入口：`index`（实时控制台，行为不变）与 `history`（独立回放）。实时入口与共享 chunk 继续使用 `index-*` 产物命名，既有 `scripts/desktop.mjs` 的 `/assets/index-*` 路由与断言保持不变；回放入口产物为 `history.html` + `assets/history-*.js|css`。两个入口不共享运行时状态（仅共用 Vue 运行时 chunk）。**同步到 `frontend/dist` 时须整包同步**：除 `history.html` 与 `history-*` 资源外，新的 `index.html` 会引用新的 `index-*.js` 入口与共享 chunk，不能只拷 `history.*`。
- 独立临时构建（不清空/覆盖现有 `frontend/dist`）：

```powershell
cd frontend
npm run typecheck
npm run build -- --outDir C:\Temp\scope-history-dist   # 生成 history.html + index.html + assets/*
$env:HISTORY_DIST='C:\Temp\scope-history-dist'
node scripts/history.mjs                               # 或 npm run test:history；也可 --dist <目录> 或 SCOPE_BROWSER 指定浏览器
```

- 由真实查看器托管（示例；`--directory` 指向临时历史库，不写真实用户配置）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scope.history_viewer --directory <临时历史库目录> --static-dir <构建目录> --port 8001
# 浏览器打开 http://127.0.0.1:8001/history.html
```

- 新增 npm script：`"test:history": "node scripts/history.mjs"`。`history.mjs` 缺省使用 `frontend/dist`（需已由 lead 同步含 `history.html` 的构建），也支持 `HISTORY_DIST` 环境变量或 `--dist <目录>` 指向独立构建目录。

### 页面能力

- **只读语义**：页眉标注“只读 · 只显示已提交数据”，显示最后提交时间（本地 + UTC）、显示时区（如 `Asia/Shanghai (UTC+08:00)`）、服务端记录时区、可用历史库月份与“刷新”。刷新只重新读取 meta/items/series（重新锚定快捷范围），不请求强制提交、不发送写请求；只读说明明确“不访问实时示波器、设备或反馈”。空历史（`latest_committed_utc=null`）有明确空态、原因与刷新按钮，不渲染误导性图表。
- **时间范围**：快捷 1 小时 / 6 小时 / 24 小时 / 3 天 / 7 天 / 30 天（终点为最后提交时间，默认最近 24 小时，保证默认视图覆盖已提交数据）与自定义本地时间（`datetime-local`，跨月自动查询）；`from>=to` 或缺失时给出行内错误且不发请求；历史库月份列表与“跨月自动查询”提示。
- **测量多选**：从 `/api/history/items` 获取当前范围有统计的 tag，默认自动选前 3 路；支持搜索筛选、全选（筛选结果）、清空、最多 64 路；无数据/无选择分别给明确提示。
- **多图共享 x 轴**：每路独立图，共享同一视野。滚轮在指针位置缩放、放大/缩小按钮、左移/右移按钮、Shift+拖拽或中键拖动平移、重置视野；键盘支持 `←/→` 移动固定游标（按统计边界步进）、`Shift+←/→` 平移、`+/-` 缩放、`0` 重置、`Home/End`、`Esc` 清除选区或取消固定。缩放/平移后按新视图范围重新读取 `/api/history/series`（每路 `max_points=1200`）；放大到足够小后重新读取原始 5 秒统计点（`merged_count=1`），合并显示时在图上与图注说明。
- **每图绘制**：均值线、min–max 包络、±1σ 带（总体标准差）、按 Worker 分段的设定值目标线（虚线；目标或状态变化按段切换，颜色与事件面板 Worker 对应）、反馈状态带（每 Worker 一行：运行中/已暂停/空闲）、设备故障区间与故障/恢复标记、定义变化与分段/会话变化边界断线、缺口图带（同一区间的采集中断+无样本合并为一条，窄缺口至少给出可见标记）、无效/无有效样本底边标记与底边短线。统计点只在同一 `(session_id, tag_version, revision, segment_id)`、无 `gap_flags`、均有有效均值且区间连续时连线；不跨定义/分段/缺口连成直线，也不重复填入上次读数。
- **缺口图例**：固定列出 6 类缺口（队列丢弃、序号缺口、采集中断、无样本区间、未知定义、时钟跳变）及当前视图所选数据中的计数（优先按缺口记录计，避免重复计数）；附曲线/包络/σ/目标/故障/断线/无效等图例与断线规则说明。
- **游标（悬停/固定）**：悬停实时显示本地时间、UTC 时间、设备状态（最近生效事件，不推断）、每路统计点（均值、±1σ、min–max、统计区间、合并点数、有效/无效样本、版本/revision/分段、缺口/质量提示）及反馈（Worker、状态、目标、暂停原因、链路）。单击图面固定游标（鼠标移开不变；Esc 或“取消固定”解除），键盘方向键同样移动固定游标；游标晚于最后提交时间时明确提示数据尚未提交、不可见。
- **生效定义**：按游标时刻（悬停或固定）显示每路生效定义不可变快照——特征、通道（标量 `CHn`）与窗口 ms、Ratio 分子/分母来源（并解析可得的名称）、平台检查、版本与 revision、应用会话、有效区间（`至今` 表示未关闭）、观察时间、语义；同时列出视图内出现过的所有定义版本并高亮当前生效版本（含 `session_id` 区分；不只看最新版本）。该时刻无定义时明确“无生效定义”，不猜测、不套用最新版本。
- **选区统计**：在图上拖拽（位移 >4px）或“以游标为选区起点 → 用键盘/点击移动游标 → 设为选区终点并统计”调用 `/api/history/summary`（服务端对原始统计行加权，不使用显示合并点）；显示每路有效/无效样本数、原始统计行数/不完整行数、均值、总体标准差 σ、最小值/最大值及采集时间、数据跨度；列出与选区有交集的涉及定义（跨定义版本均列出）；可清除选区。选区/统计加载、失败与重试均有状态。
- **CSV 导出**：`<a href="/api/history/export.csv?...">` 带 `download` 文件名；有选区时导出选区，否则导出当前查询范围；导出所选路与原始统计点（不按显示合并）。点击优先 `fetch` 读取附件（能显示超限 413 等错误），成功后经 Blob 触发下载并优先采用服务端 `Content-Disposition` 文件名；失败不会离开回放页。
- **错误与空态**：meta 首次失败（错误页 + 重试）、刷新 meta 失败（保留上次内容 + 横幅）、items/series/summary 失败（行内/面板错误 + 重试）、CSV 超限/`series` 极端不可合并或辅助事件超限错误（413 `export_too_large` / `result_too_large` 文案提示缩小范围或减少测量项）、范围无数据、未选测量、加载中、序列请求过期响应丢弃（AbortController + 序列号）；不把失败结果伪装成空数据或旧数据。
- **主题与桌面**：陶白/石墨两套语义色（仅页面内存，不持久化，不写 localStorage）；1440×900、1280×720、1920×1080 实测无横向溢出；独立 CSS（`src/history/style.css`），不加载实时 `style.css`/`desktop.css`；键盘焦点可见、`prefers-reduced-motion` 下不播放旋转动画。

### 接口使用与契约说明

| 接口 | 使用方式 |
| --- | --- |
| `GET /api/history/meta` | 首屏与“刷新”；展示最后提交、时区、历史库月份、空历史判定；默认 24h 以 `latest_committed_utc` 为终点。 |
| `GET /api/history/items?from&to` | 查询范围变化/刷新时获取可选测量；多选默认前 3 路；失败可重试。 |
| `GET /api/history/series?from&to&tags&max_points=1200` | 当前视图范围 + 所选 tags；返回 items（definitions/points/gaps）、feedback、device_events；视图变化重取。 |
| `GET /api/history/summary?from&to&tags` | 仅拖拽/键盘设置选区后调用；显示加权计数/均值/总体σ/极值及时间。 |
| `GET /api/history/export.csv?from&to&tags` | CSV 链接 href + 点击 fetch 下载；有选区用选区，否则查询范围。 |

- 所有请求为同源只读 GET；不携带写 token、不读取 `scope_session`、不调用实时接口、不建立 WebSocket、不自动重试写或 POST 任何内容。
- **定义/断线身份**：`definitions` 与 `points` 均含 `session_id`（B 已按此输出）；前端以 `session_id + tag_version`（同时在断线判断中比较 `revision` 与 `segment_id`）区分定义/曲线段，不仅用 `version`——应用重启后 version 可从 1 重新开始。
- **反馈区间**：B 的 `series` 按 `(worker_id, session_id)` 隔离并把反馈区间裁剪到 `[from,to]`；显式关闭区间保留实际结束，开放区间封口到会话已提交观察边界（不延伸到查询终点），因此正常返回的 `valid_to_utc` 非 null；前端仍兼容 `valid_to_utc=null`（防御旧/合成数据）且仅展示与视图相交的区间（事件列表标注“当前视图”）。范围前已生效的区间由 B 裁剪后返回，前端照常显示（游标时刻停在该区间内时可查到）。
- **设备事件**：B 返回 `from` 前最近一条基线（`effective_from_utc` 裁剪到 `from`）与 `[from,to)` 内事件；前端按 `effective_from_utc <= 游标` 取最近事件作为设备状态，并在视图内绘制故障区间/标记（`requires_attention` 或 `stalled/error/fatal/recovering` 视为故障类）与恢复标记（故障后的非故障事件）。若某时刻之前没有事件记录，明确“无设备事件（不推断）”。`series.device_events` 的基线语义在实现约定未逐字规定，已按 B 的实现联调通过。
- **缺口**：`item.gaps` 按路返回；`gap_flags` 位（1/2/4/8/16/32）用于断线与图例兜底计数；`quality.invalid_reasons` 与 `plateau_exceeded` 的已知键按中文提示展示，未知键原样显示；`invalid_count>0` 在底边以短线标记。
- **未知 tag / 无数据**：B 对未知 tag 返回空序列 item；前端显示空画布/“服务端未返回”提示；范围无统计时 items 为空，给“该时间范围内没有已提交的统计数据”空态。
- **CSV**：表头固定 19 列；合成检查按契约校验 `quality_json` 可解析；真实 viewer 的附件名为 `history-YYYYMMDDTHHMMSSZ-YYYYMMDDTHHMMSSZ.csv`，前端优先使用服务端 `Content-Disposition` 文件名，缺失时回退 `history_<UTC起>_<UTC止>.csv`。
- 未新增任何后端路由、未改实时 `src/{store,api,types,App.vue}` 等文件；`frontend/dist` 不在此工作流内清理/覆盖（最终由 lead 同步构建产物）。

### 稳定 `data-testid`（回放）

| 区域 | testid |
| --- | --- |
| 顶栏/状态 | `history-readonly`、`history-readonly-note`、`history-last-commit`、`history-last-commit-value`、`history-timezone`、`history-refresh`、`history-theme`、`history-loading`、`history-meta-error`、`history-retry`、`history-refresh-error`、`history-refresh-retry`、`history-empty`、`history-empty-refresh` |
| 查询/测量项 | `history-query`、`history-preset-{1h/6h/24h/3d/7d/30d}`、`history-from`、`history-to`、`history-apply-range`、`history-range-error`、`history-range-label`、`history-item-search`、`history-select-all`、`history-clear-tags`、`history-selection-count`、`history-item-{tag}`、`history-item-row-{tag}`、`history-items-loading`、`history-items-error`、`history-items-retry`、`history-item-hint`、`history-range-empty`、`history-range-empty-main` |
| 视野工具条 | `history-view-toolbar`、`history-view-range`（`data-from`/`data-to`/`data-base-from`/`data-base-to`）、`history-view-span`、`history-zoomed-badge`、`history-zoom-in`、`history-zoom-out`、`history-pan-left`、`history-pan-right`、`history-reset-view`、`history-unpin`、`history-clear-selection`、`history-series-loading`、`history-series-initial-loading`、`history-series-error`、`history-series-retry` |
| 图表卡片/画布 | `history-card-{tag}`、`history-chart-{tag}`（`data-tag`、`data-points`、`data-visible-points`、`data-runs`、`data-merged`、`data-gaps`、`data-gap-groups`、`data-faults`、`data-recoveries`、`data-targets`、`data-boundaries`、`data-cursor`、`data-cursor-point`、`data-gap-hint`、`data-plot-left/right/top/bottom`）、`history-legend`、`gap-legend-{kind}`（`data-count`） |
| 游标/定义 | `history-cursor-panel`、`history-pinned-badge`、`history-cursor-empty`、`history-cursor-time`、`history-cursor-unpin`、`history-cursor-future`、`history-cursor-device`（`data-known`/`data-state`）、`history-cursor-row-{tag}`（`data-found`）、`history-cursor-mean-{tag}`、`history-cursor-issues-{tag}`、`history-cursor-missing-{tag}`、`history-cursor-feedback-{tag}`、`history-definitions`、`history-definition-{tag}`（`data-version`/`data-session`）、`history-def-feature-{tag}`、`history-def-window-{tag}`、`history-def-ratio-{tag}`、`history-def-version-{tag}`、`history-def-valid-{tag}`、`history-def-versions-{tag}`、`history-def-version-chip-{tag}-{i}`、`history-def-missing-{tag}` |
| 选区/统计/CSV | `history-summary-panel`、`selection-start`、`selection-end`、`history-anchor-note`、`history-selection-error`、`history-summary-empty`、`history-selection-range`、`history-selection-clear`、`history-summary-loading`、`history-summary-error`、`history-summary-retry`、`history-summary-item-{tag}`（`data-has-data`）、`summary-counts-{tag}`、`summary-mean-{tag}`、`summary-std-{tag}`、`summary-min-{tag}`、`summary-max-{tag}`、`history-summary-definitions`、`history-summary-def-{tag}`、`history-summary-def-chip-{tag}-{i}`、`history-export`、`history-csv`、`history-csv-error` |
| 事件 | `history-events-panel`、`history-events-empty`、`history-feedback-{worker_id}-{i}`（`data-status`）、`history-jump-{worker_id}-{i}`、`history-device-event-{i}`（`data-state`/`data-fault`）、`history-device-events-empty` |

### 浏览器检查（`scripts/history.mjs`）

- **离线合成栈**：脚本内用 Node `http` 启一个仅监听 `127.0.0.1` 动态端口的静态服务 + 合成 `/api/history/*`（不发真实设备/反馈请求、不写真实历史库）；用 `playwright-core` 启动系统 Edge/Chrome 无头（`locale=zh-CN`、`timezoneId=Asia/Shanghai`、视口 1440×900）。合成数据跨 2026-11-20 → 2026-12-01（默认 24h、7d 与自定义范围均跨 2026-11-30 → 2026-12-01 月界），包含 4 路测量（Mean/Ratio/Vpp）、`a` 定义 v1→v2、`queue_drop`/`sequence_gap`/`acquisition_interrupt`/`no_samples`/`unknown_definition`/`clock_jump`、w0/w1/w2/w3 反馈目标与暂停原因、`stalled`→`recovering`→`healthy` 设备故障/恢复；并对 meta/items/series/summary 注入 HTTP 500、CSV 注入 413 以覆盖错误态与重试。
- **覆盖场景**：①空历史与刷新；②默认 24h 三图/跨月/目标/故障/6 类缺口图例/事件面板/画布像素非空；③悬停（故障时刻、缺失时刻）、固定与 Esc、v1↔v2 定义、Ratio 来源与名称、键盘 ArrowRight/=/0；④按钮缩放、滚轮缩放、平移、重置、连续放大到原始统计点（`merged_count=1`）；⑤拖拽选区 → summary 数值/计数与响应一致、涉及定义、CSV 19 列表头/转义 `quality_json`/无效样本/跨月选区、清除选区 CSV 回退；⑥键盘选区（起点→ArrowRight→终点）；⑦多选/取消/搜索/清空/全选；⑧自定义跨月范围、最后提交之后游标提示与无数据、无效范围不发请求；⑨7d 长程、30d 触发 CSV 413；⑩meta 首次失败/刷新失败/items/series/summary 失败与重试；⑪石墨/陶白主题、1440/1280/1920 无横向溢出；⑫请求审计（服务端与浏览器两侧：全部 GET、仅 `/api/history/*`、无实时接口、无写请求、无 WebSocket、无 pageerror/非预期 console error）。
- **实际结果（2026-12-23，Windows，Node v26.15.0、npm 11.21.3、系统 Edge 无头）**：
  - `npm --prefix frontend run typecheck`：exit 0（约 2.7 s）。
  - 临时 outDir 构建：`npm --prefix frontend run build -- --outDir C:\Users\79262\AppData\Local\Temp\scope-history-build-beead2bf`，exit 0、约 4.5 s（60 modules，vite 1.10 s）。产物：`history.html` 1.48 kB、`index.html` 1.53 kB、`assets/history-Dx_TvtyI.js` 83.33 kB、`assets/history-faKpatWk.css` 22.05 kB、`assets/index-Bm92LtMu.js` 293.66 kB、`assets/index-j2NbuOp4.js` 71.10 kB（共享 Vue chunk）、`assets/index-C8RTqNGm.css` 59.78 kB。**未触碰 `frontend/dist`。**
  - `HISTORY_DIST=<上述目录> node frontend/scripts/history.mjs`：exit 0，**236 项断言通过，15.0 s**（进程合计约 15.7 s）；截图临时目录 `C:\Users\79262\AppData\Local\Temp\scope-history-75Cfth`（`01-empty`、`02-overview`、`03-cursor`、`04-selection`、`05-zoomed`、`06-custom-future`、`07-meta-error`、`08-dark`、`09-1280`、`10-1920`、`11-final`；不提交）。
  - 回归确认：`node frontend/scripts/desktop.mjs <上述临时构建目录>` 通过（15.2 s）——多入口构建仍保留实时入口资源命名与行为。
  - 真实 viewer 临时库联调（临时脚本，不提交）：用临时跨月 SQLite（2026-11/2026-12 两月库；`a` 在 00:05Z 换窗 v1→v2、`b` 为 Ratio(a/c)、`queue_drop`/`sequence_gap`、w0/w1 反馈分段、`stalled`→`healthy`）启动 `python -m scope.history_viewer --directory <临时库> --static-dir <临时构建> --port <动态回环端口>`，浏览器 **70 项断言通过**：真实 meta/items/series/summary/export.csv、真实跨月选区与 CSV（903 行覆盖两月库）、v1↔v2 定义、Ratio 来源、目标/暂停原因、故障/恢复、真实附件名均联调通过，且仅 GET `/api/history/*`、无实时接口/WS/pageerror/console error。临时库与脚本位于系统临时目录（`scope-history-real-de5ac054`），不提交；viewer 仅按本次启动 PID 停止。
- **真实只读 viewer + 真实构建的浏览器验收（`scripts/history-e2e.mjs`）**：`node frontend/scripts/history-e2e.mjs --dist frontend/dist` 用 `tests/test_history_e2e.py` 的独立跨月 SQLite 夹具、真实 `python -m scope.history_viewer` 子进程与 Edge 无头验证真实 meta/items/series/summary/export.csv、跨月/会话同号归属、选区独立对账、CSV 附件、只读库字节/mtime/条目不变与无实时请求/WS/pageerror。最终 `frontend/dist` 上 **91 项断言通过**（7.22 s，截图 `C:\Users\79262\AppData\Local\Temp\scope-history-e2e-Dy2Dp4\shots`）。
- **最终 `frontend/dist` 复核（lead）**：`node frontend/scripts/history.mjs` **236 项断言通过**（17.53 s，截图 `scope-history-8vEWd9`）；`node frontend/scripts/desktop.mjs` 通过（14.4 s，截图 `scope-desktop-33Us2v`）；`npm --prefix frontend run smoke` 在最终多入口构建上 **632 项断言全部通过**（48.81 s，临时目录 `scope-vue-smoke-whDSbA`），覆盖实时入口完整 mock 闭环；默认 `python -m scope.history_viewer --directory <空临时目录> --port 0` 可返回 `history.html` 与 `/api/history/meta`（默认静态目录 `frontend/dist` 已含 `history.html`），不触碰 `~/.digital_scope`。`frontend/dist` 由 lead 整包同步（`history.html`、`history-*`、新 `index.html` 及其新 `index-*` 入口/共享 chunk；旧资源保留）。
- **未覆盖边界**：未连接真实 ART/反馈目标或现场历史库；回放页本身不经过实时服务（由独立 viewer 提供，实时入口已由最终 `npm run smoke` 复跑）；未覆盖回放页的浏览器断网/请求超时（`fetch` 未设客户端超时，用户可刷新/重试）、损坏库/401/403 等错误映射、CSV 413 之外的导出错误；未做 64 路满载、超长历史（多年）、性能与触摸/移动端验证（桌面宽度 1280/1440/1920 已验证）；`scripts/history.mjs` 使用契约替身，真实后端行为以 `tests/test_history_*` 与 `history-e2e.mjs` 的真实 viewer 联调为准；真实记录器运行中查看器读取由 `test_viewer_reads_committed_data_while_recorder_is_still_running` 覆盖。
