---
kind: reference
status: active
scope: project.measurement-history
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: first implementation of local measurement history and independent replay (implemented; behavior contract in HISTORY_SPEC)
source: project-maintained
---

# 长期测量记录与独立回放：首版实现约定

需求与目标见 [长期测量记录与独立回放方案](MEASUREMENT_HISTORY_PLAN.md)，实际行为契约见 [历史记录规范](../specs/HISTORY_SPEC.md)，当前验证结果与边界见 [当前状态](../current/NOW.md)。

**实现状态（2026-12-23）**：首版已落地——`scope/history/`（配置、schema、存储、记录器、只读查询与查看器应用）、`scope/history_viewer.py`、`ScopeApplication`/`scope.main`/`scope/web.py` 集成、`frontend/` 独立 `history.html` 回放页、`frontend/dist` 同步、`history` 离线分类、`frontend/scripts/history.mjs` 与 `history-e2e.mjs` 均已存在并完成定向验证（最终 `--group history` 166 passed；相邻 195 passed；前端 236+91 项浏览器断言；真实只读 viewer+Edge；详见 [NOW](../current/NOW.md)）。工作树定向验证的实际命令、结果与未验证边界只记录在 [NOW](../current/NOW.md)；未运行 `--full`/裸 pytest，未连接真实 ART/反馈目标。本文保留首版并行开发时固定的接口、存储与分工约定；与最终代码/测试有差异处，以 [HISTORY_SPEC](../specs/HISTORY_SPEC.md) 和实际代码为准（本页已同步 `session_id`、API 边界、`timestamp`、状态/缺口语义等裁决与实现后核对）。现场实机长跑、真实磁盘故障与容量/性能验收仍未完成，见 [活跃待办](../status/ACTIVE_TODO.md)。

## 范围与非目标

首版交付：

- 正式入口（`python -m scope.main`，非 `--mock`）默认在后台记录；模拟模式、包括其测量/反馈/设备事件，一律不创建、不更新历史库。
- 每路生效标量/Ratio 每 5 秒（可配）在线统计并按 600 秒（可配）批量提交；多个 Worker 共用一路时统计只存一份。
- 按 UTC 自然月分库的 SQLite 历史；维护定义版本、反馈状态、设备事件和缺口。
- 独立只读回放入口（独立进程/端口、独立前端入口），只读取已提交数据；支持选路、时间范围、跨月、同步缩放/游标、均值/极差包络/标准差/目标线/反馈状态/故障与缺口、定义查看、选区统计和 CSV。
- 故障隔离：记录不阻塞实时链路；写失败、队列溢出、退出超时有界并可见；正常退出封存尾段并确认线程退出。

非目标：原始波形录制、逐次 PID/控制指令审计、历史自动清理或降采样落库、历史库迁移/多用户/远程访问、把回放接入实时页面或现有 WebSocket、修改现有反馈许可/设备生命周期规则、为历史功能增加 EventBus topic。

## 配置契约

沿用 `SettingsStore` 本地 JSON，新增顶层 `history`：

```json
{
  "history": {
    "enabled": true,
    "directory": "D:/OscilloscopeHistory",
    "interval_seconds": 5,
    "flush_interval_seconds": 600
  }
}
```

- `enabled` 缺省为 `true`；`directory` 缺省为 `~/.digital_scope/history`；两个周期缺省分别为 `5`、`600` 秒。周期为有限正数且限定支持范围（`interval_seconds` 0.05–3600 秒、`flush_interval_seconds` 0.02–86400 秒，允许小数/不整除）；`bool` 不是数字。
- `directory` 为空字符串或非字符串、`enabled` 非布尔、周期非正/非有限或超出支持范围均视为配置错误。未知字段保留且不解释。
- `validate_config_document` 必须校验 `history`；字段名与类型错误走现有 `ConfigError`。`config/default_config.json` 写入默认 `enabled/interval_seconds/flush_interval_seconds`（不写机器相关 `directory`）。
- 正式入口启动时读取一次历史配置并交给 `ScopeApplication`；`ScopeApplication` 自身**不**在未收到显式历史配置时读取真实用户目录，默认禁用。`main` 在配置读取失败时禁用记录并明确记录日志，不阻塞服务（启动恢复仍按原有规则报告配置失败）。
- `--mock` 时即使配置开启也不构造记录器、不建目录/库、不接收运行中模拟来源事件；`/api/state.history` 明确 `enabled:false, reason:"mock"`。

## 运行时装配

- 新包 `scope/history/`，由 `ScopeApplication` 管理 `HistoryRecorder` 生命周期。通过现有 EventBus 消费 `frame.fitted`、`measurement.status`、`feedback.status`、`device.status`，不新增 topic。
- `EventBus.subscribe(topic, *, on_publish=None, maxsize=None)` 增加可选的**单订阅者**容量覆盖，默认行为不变；记录器使用独立较大容量（例如 fitted 1024、status/feedback/device 各 64），其他订阅者仍为原容量。记录器队列设置丢弃回调用于缺口统计，回调不做 I/O。
- `MeasurementStatus` 增加带默认值的 `specs: tuple[MeasurementSpec, ...] = ()`，`MeasurementProcessor.set_specs` 发布与 `tag_versions` 同一版本的完整不可变定义快照；现有 HTTP 渲染仍只输出 `revision/tag_versions`，不改变既有响应形状。记录器按事件内定义关联版本；无法匹配时记 `unknown_definition` 缺口，不猜测。
- `ScopeApplication` 参数新增 `history_config`（`HistoryConfig` 或映射；`None` 表示禁用）。`authoritative_state()` 增加 JSON 安全的 `history_status`；`build_state_dto` 增加 `history` 字段（加性）。记录器失败只进入状态/日志，不改变设备/测量/反馈许可。
- 退出顺序：先停止设备、测量、反馈与异步生产者，再停止记录器（封存尾段、刷盘、等待写线程，有界超时）；不因历史停止失败改变实时链路的既有清理语义。线程名 `history-recorder`、`history-writer`，纳入离线线程审计。
- 只通过正式入口配置开启；测试/库调用方必须显式传入临时目录配置。任何自动化验证不得写 `~/.digital_scope` 或现场历史库。

## SQLite 存储（schema version 1）

每个 UTC 自然月一个库：`<directory>/history-YYYYMM.db`。写入使用 WAL + `synchronous=FULL`，每库事务提交；跨月批次按所属月份拆分。只读回放打开 `mode=ro`，不修改库、不触发提交。

`*_utc` 列均为 UTC epoch 秒（REAL）；API 输出 ISO 8601 UTC 字符串。表：

```sql
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;
-- 键：schema_version="1", month="YYYY-MM", created_at_utc, last_commit_utc（ISO Z）, seeded="1"

CREATE TABLE IF NOT EXISTS definitions (
  session_id TEXT NOT NULL,
  tag TEXT NOT NULL,
  version INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  event_kind TEXT NOT NULL CHECK (event_kind IN ('defined','removed')),
  name TEXT NOT NULL,
  unit TEXT NOT NULL,
  spec_json TEXT,
  valid_from_utc REAL NOT NULL,
  observed_at_utc REAL NOT NULL,
  PRIMARY KEY (tag, revision, event_kind, session_id)
);
CREATE INDEX IF NOT EXISTS definitions_time ON definitions(session_id, tag, valid_from_utc);

CREATE TABLE IF NOT EXISTS stats (
  tag TEXT NOT NULL,
  tag_version INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  segment_id TEXT NOT NULL,
  interval_start_utc REAL NOT NULL,
  interval_end_utc REAL NOT NULL,
  mean REAL, std REAL,
  min_value REAL, min_at_utc REAL,
  max_value REAL, max_at_utc REAL,
  valid_count INTEGER NOT NULL,
  invalid_count INTEGER NOT NULL,
  gap_flags INTEGER NOT NULL DEFAULT 0,
  quality_json TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL,
  device_generation INTEGER NOT NULL,
  session_id TEXT NOT NULL,
  first_sample_utc REAL,
  last_sample_utc REAL,
  PRIMARY KEY (tag, tag_version, revision, segment_id, interval_start_utc)
);
CREATE INDEX IF NOT EXISTS stats_time ON stats(interval_start_utc);
CREATE INDEX IF NOT EXISTS stats_tag_range ON stats(tag, interval_start_utc, interval_end_utc);

CREATE TABLE IF NOT EXISTS gaps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('queue_drop','sequence_gap','acquisition_interrupt','no_samples','unknown_definition','clock_jump')),
  tag TEXT,
  start_utc REAL NOT NULL,
  end_utc REAL,
  observed_at_utc REAL NOT NULL,
  segment_id TEXT,
  details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS gaps_time ON gaps(start_utc, end_utc);

CREATE TABLE IF NOT EXISTS feedback_states (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  worker_id TEXT NOT NULL,
  measurement_key TEXT NOT NULL,
  status TEXT NOT NULL,
  preset_value REAL,
  stop_reason TEXT NOT NULL DEFAULT '',
  chain_type TEXT NOT NULL DEFAULT 'none',
  target_info TEXT NOT NULL DEFAULT '',
  valid_from_utc REAL NOT NULL,
  valid_to_utc REAL,
  observed_at_utc REAL NOT NULL,
  session_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS feedback_time ON feedback_states(valid_from_utc, valid_to_utc);

CREATE TABLE IF NOT EXISTS device_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  effective_from_utc REAL NOT NULL,
  observed_at_utc REAL NOT NULL,
  state TEXT NOT NULL,
  source TEXT NOT NULL,
  generation INTEGER NOT NULL,
  message TEXT NOT NULL DEFAULT '',
  incident_id TEXT NOT NULL DEFAULT '',
  requires_attention INTEGER NOT NULL DEFAULT 0,
  recovery_attempt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS device_events_time ON device_events(effective_from_utc);
```

约定：

- **定义**为 append-only 事件。`defined` 记录新版本及完整 `MeasurementSpec` 字段（`spec_json`）；`removed` 记录删除（`spec_json` 为空）。只记录生效事实，不读配置草稿。`name` 取 `semantic`（空则 `tag`），`unit` 标量为 `V`、Ratio 为 `""`；当前核心没有独立单位字段，这是首版可追溯的直接映射。`version` 来自 `MeasurementStatus.tag_versions`；删除时沿用被删版本。`session_id` 是记录器所属应用实例，必须写入定义与统计：应用重启后测量 revision/version 会从 0/1 重新开始，因此定义事件不能只用 `(tag, revision)` 做主键；跨月复制的记录按 `(session_id, tag, revision, event_kind)` 去重并取最早 `valid_from_utc`。查看器按 `(session_id, tag, version)` 关联定义并按事件时间推导有效区间。
- 统计行的 `revision` 记录**该 tag 当前定义版本对应的测量 revision**（当前核心的 `MeasurementStatus.tag_versions` 中，发生变化的 tag 版本号即变更时的 revision，因此通常等于 `tag_version`）；不要用无关 tag 改版后的帧 revision 覆盖它，也不要因无关 tag 改版拆分本路区间。`tag_version` 是定义关联键。
- 换窗、Ratio 来源变化会获得新 `tag_version`；同名删除重建也有新 revision/version。无关 tag 变化不拆本路统计。
- **统计区间**边界按 UTC 对齐到 `interval_seconds`，但首段从定义/分段生效时刻开始，定义切换可在区间中间切分旧/新定义。区间结束时间取下一对齐边界或切换/停止时刻。每段记录 `tag_version/revision/segment_id/session_id/source/device_generation`。`mean/std` 为有效样本的算术平均与**总体**标准差；`min/max` 及出现时间为样本采集时间映射到 UTC；`valid_count/invalid_count` 计数。无有效样本时 `mean/std/min/max/min_at/max_at` 为 NULL。`quality_json` 至少包含 `invalid_reasons`（原因→次数）与 `plateau_exceeded`（次数）；非有限值按无效处理，绝不写入 NaN/Infinity。
- `gap_flags` 位：`1=queue_drop`、`2=sequence_gap`、`4=acquisition_interrupt`、`8=no_samples`、`16=unknown_definition`、`32=clock_jump`。区间内出现队列丢弃/序号缺口/采集中断/未知定义/时钟跳变时置位并保存缺口记录；采集中断期间无样本的区间以 `valid_count=0` 和 `no_samples/acquisition_interrupt` 表示，不重填上次读数。
- **分段**：应用重启（新 `session_id`）、设备 `generation`/`source` 切换、映射后时钟跳变、设备离开采集状态时结束当前分段及所有开放区间；下个有效采集从新 `segment_id` 开始。`segment_id` 写入各统计与缺口记录；查看器在版本或分段变化处断线。
- **时间**：用采集单调时钟（`FittedSnapshot.acquired_at`，`perf_counter` 基准）计算样本间隔，结合观测时的 `time.time()`/`perf_counter()` 锚点映射到 UTC；每个分段维护自己的单调↔UTC 映射。检测到墙钟相对单调时钟跳变（阈值约 1–2 秒）时分段并记录 `clock_jump` 缺口。月界先消费按采集时间属旧月的积压事件再封口/滚动；封口后才到达的旧月帧以 `queue_drop`（`reason:"late_frame"`、`acquired_at_utc`）显式标记而不是静默夹到新月起点；超过缓存预算的大间隔记录 `gap_collapsed` 空缺口并跳过中间空区间。
- **队列/序号缺口**：`frame.fitted` 队列丢弃时以下一帧/时钟走过受影响窗口记录 `queue_drop`，相关区间置位；同一分段内 `sequence_num` 非连续递增（或倒退）记录 `sequence_gap` 并置位受影响区间。`measurement.status` 丢事件导致无法匹配帧版本时记录 `unknown_definition`，跳过该帧。
- **反馈状态**：以 `feedback.status` 快照为准。按 `(worker_id, session_id)` 保存状态区间（`measurement_key/status/preset_value/stop_reason/chain_type/target_info`）；初始观测开始一段、值变化时关闭旧段并开新段，worker 消失时关闭旧段。`valid_from_utc` 为观测到的生效时刻，`observed_at_utc` 为首次观察时间；不宣称完整指令审计。状态快照可能合并中间变化。月库 `meta` 记录每会话已提交观察边界（`session_last_commit_utc:<session_id>`）；查询不跨会话合并，开放区间只到该边界，旧库缺列仍可读。
- **设备事件**：`device.status` 变化（含 `state/source/generation/incident_id/requires_attention/message/recovery_attempt`）写事件；故障/恢复通过状态变化体现。`effective_from_utc` 为生效开始，`observed_at_utc` 为实际观察时间（月初种子可用较早的观察时间与月初生效时间）。
- **月初种子**：跨月运行时，在新月库首次写入/首次观察到新月时为仍生效的定义、反馈状态和设备状态写入新月可解释记录（`valid_from_utc`/`effective_from_utc` 截到月初；`observed_at_utc` 保留原观察时间或月初观察时间）。不伪造未知的月初历史；进程若在月中启动，首个观察时间即有效起点。
- **写入**：独立写线程按库 BEGIN/COMMIT 事务写入；失败有限重试（例如 3 次、短退避），仍失败则该批丢弃并报告未保存范围，后续继续工作。写入队列与待写缓存均有界（默认 8 批/约 20 万条，测试可注入更小上限）；溢出丢最旧记录并累计丢失范围。失败/溢出批次的有界解释上下文（定义/反馈/设备）保留并随下一批写入，丢失仍可见。不得阻塞采集/测量/反馈/Web 线程。`meta.last_commit_utc` 在成功提交后更新。
- **退出**：正常停止时以停止时刻封存不足周期的尾段，请求最终提交，限时等待写线程完成并退出；失败/超时写入状态并保留可见错误。退出后线程不应存活。

## 记录器状态

`HistoryRecorder.status()` 与 `/api/state.history` 至少包含（字段可加，不可少）：

```json
{
  "enabled": true,
  "reason": "",
  "running": true,
  "directory": "…",
  "interval_seconds": 5.0,
  "flush_interval_seconds": 600.0,
  "last_commit_utc": null,
  "last_attempt_utc": null,
  "last_error": "",
  "consecutive_failures": 0,
  "pending_records": 0,
  "pending_since_utc": null,
  "unsaved_from_utc": null,
  "unsaved_to_utc": null,
  "lost_records": 0,
  "lost_from_utc": null,
  "lost_to_utc": null,
  "records_written": 0,
  "batches_written": 0
}
```

禁用时 `enabled:false`，`reason` 取 `mock`/`disabled`/`not_configured`/`config_error` 等；启用且运行中 `running:true`。

## 独立只读回放接口

入口：`python -m scope.history_viewer [--directory DIR] [--host 127.0.0.1] [--port 8001]`。未给 `--directory` 时只读读取配置中的 history 目录（缺省同上）；只允许回环监听。独立 Starlette 应用 `scope/history/viewer.py` 不导入 `ScopeApplication`、设备、反馈、RPyC 或实时 Web 模块，不创建记录器/设备/后台记录线程或自管常驻线程池；异步端点通过 Starlette/AnyIO `to_thread.run_sync` 与每应用独立 `CapacityLimiter`（重查询 4、meta 独立 1）执行同步只读查询（含序列化/CSV 编码），长查询不阻塞 ASGI 事件循环，meta 在长查询期间仍可独立响应；取消用 shield + 默认不放弃线程保证不提前释放槽位放大并发；AnyIO 运行时工作线程随事件循环回收。默认静态目录 `frontend/dist`，入口文件 `history.html`；缺失时启动前明确失败。`GET /` 返回 `history.html`，`/assets/*` 提供构建资源。只允许只读 GET；其他方法 405。错误 JSON 形状沿用实时服务：`{"ok":false,"error_code":"…","message":"…"}`。

所有时间查询参数 `from`/`to` 为带时区的 ISO 8601（`Z` 或偏移），返回值为 UTC `...Z` 字符串；`tags` 最多 64 项；`max_points` 默认 1200、范围 50–5000（按每路预算）。响应 `Cache-Control: no-store`。

边界与错误裁决：

- 错误 JSON 沿用 `{"ok":false,"error_code":"…","message":"…"}`。400 错误码：`missing_parameter`（缺必填参数）、`invalid_time`（时间格式/时区）、`invalid_range`（`from>=to`）、`invalid_parameter`（其他参数值非法）、`invalid_max_points`、`invalid_tags`、`unknown_parameter`（未知查询参数）、`duplicate_parameter`（重复参数）；未匹配路由 404 `not_found`；方法不允许 405 `method_not_allowed`；CSV 超限 413 `export_too_large`；`series` 极端不可合并统计点（单路 5,000 / 总 350,000）或辅助事件（定义 20,000 / 缺口 10,000 输出 20,000 / 反馈 10,000 / 设备事件 5,000）超硬上限 413 `result_too_large` 并提示缩小范围；存储/数据库错误 `history_busy`（503）、`history_corrupt`/`history_unavailable`/`history_schema_invalid`/`history_schema_unsupported`（500），未预期异常 `internal_error`（500）。
- 未知 `tags`：`series` 对范围内既无统计也无定义的 tag 返回空 item（`name=tag`、`unit=""`、`feature=""`、空 `definitions/points/gaps`；有定义无统计时仍返回定义与空 points/gaps）；`summary` 省略无统计行的 tag；`export.csv` 不产生数据行。
- `meta`/`items` 首末时间取已提交 `stats` 行的 `min(interval_start_utc)`/`max(interval_end_utc)`；无 stats 为 null。
- `gaps` 返回与范围相交的记录且不裁剪字段；`tag` 为 null 的全局缺口对所有 item 生效。
- `feedback` 仅返回所选 tags 对应 `measurement_key` 的 Worker；按 `(worker_id, session_id)` 隔离，区间裁剪到 `[from,to)`，开放区间封口到会话已提交观察边界或旧库月提交边界（不延伸到查询终点），`observed_at_utc` 保持原观察时间。`device_events` 包含 `from` 前最后一条基线事件并裁剪 `effective_from_utc`；跨月相邻同状态种子合并。

### `GET /api/history/meta`

```json
{
  "ok": true, "schema_version": 1, "directory": "…", "timezone": "UTC",
  "server_time_utc": "…", "latest_committed_utc": "…" ,
  "months": [{"month": "2026-12", "first_utc": "…", "last_utc": "…", "size_bytes": 0}]
}
```

扫描目录中的 `history-YYYYMM.db`；目录不存在按空历史返回，**不创建目录**。`latest_committed_utc` 取各库 `meta.last_commit_utc` 最大值，没有则为 null。只读已提交数据。

### `GET /api/history/items?from=…&to=…`

```json
{"ok": true, "from": "…", "to": "…", "items": [
  {"tag": "signal", "name": "原始读数", "unit": "V", "feature": "Mean",
   "first_utc": "…", "last_utc": "…", "point_count": 1, "versions": [1]}
]}
```

列出该范围内有统计数据的 tag，按 `(name, tag)` 稳定排序；不包含未提交区间。`point_count` 为原始行数，`versions` 为 `tag_version` 升序去重；`first_utc`/`last_utc` 取已提交 `stats` 行的 `min(interval_start_utc)`/`max(interval_end_utc)`，无 stats 为 null（`meta.months` 同理）。

### `GET /api/history/series?from=…&to=…&tags=a,b&max_points=1200`

```json
{"ok": true, "from": "…", "to": "…", "max_points": 1200, "latest_committed_utc": "…",
 "items": [{
   "tag": "a", "name": "…", "unit": "V", "feature": "Mean",
   "definitions": [{
     "session_id": "…", "tag": "a", "version": 1, "revision": 1, "name": "…", "unit": "V",
     "feature": "Mean", "channel": 0, "start_ms": 0.0, "end_ms": 0.0,
     "semantic": "", "numerator_tag": "", "denominator_tag": "",
     "plateau_check": false, "plateau_abs_v": 0.01, "plateau_rel": 0.05,
     "valid_from_utc": "…", "valid_to_utc": null, "observed_at_utc": "…"
   }],
      "points": [{
     "start_utc": "…", "end_utc": "…", "mean": 1.0, "std": 0.1,
     "min": 0.8, "min_at_utc": "…", "max": 1.2, "max_at_utc": "…",
     "valid_count": 10, "invalid_count": 0, "gap_flags": 0, "quality": {},
     "session_id": "…", "tag_version": 1, "revision": 1, "segment_id": "…", "merged_count": 1
   }],
   "gaps": [{"kind": "queue_drop", "start_utc": "…", "end_utc": "…",
             "observed_at_utc": "…", "details": {}}]
 }],
 "feedback": [{"worker_id": "w0", "measurement_key": "a", "status": "running",
   "preset_value": 2.0, "stop_reason": "", "chain_type": "none", "target_info": "",
   "valid_from_utc": "…", "valid_to_utc": null, "observed_at_utc": "…"}],
 "device_events": [{"effective_from_utc": "…", "observed_at_utc": "…", "state": "healthy",
   "source": "art", "generation": 1, "message": "", "incident_id": "",
   "requires_attention": false, "recovery_attempt": 0}]}
```

- `definitions` 为覆盖范围内生效过的定义快照（含 `from` 之前已生效的版本），带推导的有效起止；`valid_to_utc=null` 表示到当前/月末仍有效。点通过 `(session_id, tag, tag_version)` 关联定义，`revision` 只作追溯；不要假设每个统计点的 `revision` 都等于帧 revision 或都有独立的定义事件。
- `points` 为区间统计；未缩小时 `merged_count=1`。长时间范围按显示宽度合并：只在**同一 `(session_id, tag_version, segment_id)`、连续、且均为完整有效区间**内合并；遇到定义变化、分段变化、任何 `gap_flags != 0`、`valid_count == 0`、区间不连续或超出 `max_points` 时不得跨段合并。合并公式：`N=Σnᵢ`，`mean=Σnᵢmeanᵢ/N`，`M2=Σ(nᵢ·stdᵢ²+nᵢ(meanᵢ−mean)²)`，`std=sqrt(M2/N)`；保留全局 min/max 及对应时间；计数、质量标记和 `invalid_reasons/plateau_exceeded` 累加/按位或；`start/end` 取并集边界；`merged_count=Σ`。无有效样本输出 null 数值，不修补。
- `gaps` 为范围内与所选 tag 相关的缺口（`tag` 为 null 的全局缺口和匹配 tag 的缺口），返回与范围相交的记录且不裁剪字段；区间内无效样本另由 `invalid_count/quality` 表示。`feedback` 仅返回所选 tags 对应 `measurement_key` 的 Worker 状态区间（含范围开始前已生效者），按 `(worker_id, session_id)` 隔离并在同会话内合并跨月相邻同状态种子，裁剪到 `[from,to)`；开放区间封口到会话已提交观察边界或旧库月提交边界，不延伸到查询终点，`observed_at_utc` 保持原观察时间。`device_events` 返回覆盖范围内的事件，并包含 `from` 之前最后一条基线事件（`effective_from_utc` 裁剪到范围起点）；跨月相邻同状态种子合并。
- 未知 `tags` 在 `series` 中以空 item 返回（`name=tag`、`unit=""`、`feature=""`、空 `definitions/points/gaps`）；`summary` 省略该 tag；`export.csv` 不产生数据行。
- 读取跨月库时，统计只取与 `[from,to)` 相交且按 `interval_start_utc` 归属该月库的统计行（跨月重复副本被月界去重）；反馈/设备区间按范围裁剪；定义/反馈相邻区间可跨月合并。不得重复计数。`items` 按月 SQL 聚合，`series`/`summary`/`export.csv` 逐行流式读取与有界聚合/两遍归并；CSV 限额在流式读取中立即检查。

### `GET /api/history/summary?from=…&to=…&tags=a,b`

对所选范围已提交的**原始**统计行做加权合并（独立于显示 `max_points`），返回每路：

```json
{"ok": true, "from": "…", "to": "…", "items": [{
  "tag": "a", "valid_count": 30, "invalid_count": 0, "point_count": 3,
  "incomplete_count": 0, "mean": 1.0, "std": 0.1,
  "min": 0.8, "min_at_utc": "…", "max": 1.2, "max_at_utc": "…",
  "start_utc": "…", "end_utc": "…"
}]}
```

无可计算样本时数值为 null；`incomplete_count` 为带任意 `gap_flags` 的原始区间数。选区统计不跨定义语义作额外解释，界面应同时展示涉及的定义。

### `GET /api/history/export.csv?from=…&to=…&tags=a,b`

导出范围内所选 tag 的原始统计点（不按显示预算合并）。UTF-8 CSV，表头固定：

`tag,definition_version,revision,interval_start_utc,interval_end_utc,mean,std,min,min_at_utc,max,max_at_utc,valid_count,invalid_count,gap_flags,quality_json,segment_id,source,device_generation,session_id`

`Content-Type: text/csv; charset=utf-8`；`Content-Disposition: attachment; filename="history-<fromUTC>-<toUTC>.csv"`（`YYYYMMDDTHHMMSSZ`），`X-History-Row-Count` 为数据行数。数值为空/文本合理编码，不写 NaN/Infinity；`quality_json` 为排序紧凑 JSON。行数上限默认 200,000，超限返回 413 `export_too_large` JSON 错误并提示缩小范围。

## 回放前端（独立入口）

- 新增 `frontend/history.html` 与 `frontend/src/history/**`，不复用 `store.ts` 的实时初始化/WebSocket/写操作；只调用上述 `/api/history/*` 只读接口。Vite 构建同时输出 `index.html` 与 `history.html`；保留既有实时入口。
- 页面明确标注“只读 · 只显示已提交数据”、最后提交时间、浏览器显示时区（例如 `Asia/Shanghai (UTC+08:00)`）和刷新按钮；刷新重新读取，不请求强制 flush。未提交的最近区间允许暂不可见。
- 时间范围（快捷 + 自定义）、测量多选、跨月查询；缺省选择最近 24 小时（有历史时）和最先若干路，空历史有明确提示。
- 多图共享 x 轴：同步缩放/平移/重置、悬停/固定游标（显示时间与各路数值/目标），均值线、min–max 包络（含极值点/时间提示）、±1σ 带、目标线（按 Worker 当前有效设定值分段）、反馈状态（运行/暂停/空闲及原因）、故障标记；定义变化、分段/断流/缺口处断线，并给出缺口类型图例（无效、队列丢弃、序号缺口、采集中断等）。
- 选区统计：在图上选择时间区间后调用 summary，显示有效/无效计数、均值、总体标准差、极值及时间、涉及定义；可清除。定义查看：按游标时间展示所选路生效定义（特征、通道、窗口、Ratio 来源、版本/有效区间），不只显示最新。
- CSV 导出覆盖所选路和当前时间范围；不导出未提交内存数据。
- 不启动示波器/设备/反馈也可用；页面不请求 `/api/state`、`/api/feedback`、`/api/stream`，不发送写请求。桌面宽度可用，键盘可达；加载/空/错误态明确。

## 实现后核对补充（2026-12-23）

首版实现与最初约定相比的加性/精确化差异，以代码与 [HISTORY_SPEC](../specs/HISTORY_SPEC.md) 为准：

- `MeasurementStatus` 除 `specs` 外还带 `timestamp: float = time.perf_counter()`（`compare=False`）；记录器用 `on_publish` 捕获的发布时刻与帧 `acquired_at` 排序，定义切换前采集的旧 revision 帧按旧定义累计；`specs` 空而 `tag_versions` 非空不解释（相关帧记 `unknown_definition`），两者均空表示删除全部定义。
- `definitions.revision` 一律等于该 tag 的定义 `version`；`removed` 行 `version=revision=被删版本`、`spec_json` 为 NULL、`name`/`unit` 沿用旧定义、`valid_from_utc=observed_at_utc=删除时刻`；`defined` 的 `valid_from_utc` 可在首帧早于观测时提前到首帧（`observed_at_utc` 保留观测时间）。
- 统计区间终点取 `min(下一对齐边界, 下月月初, 切换/停止时刻)`，统计行绝不跨月；`first_sample_utc`/`last_sample_utc` 含无效样本尝试。
- 缺口细节：`queue_drop` details `{count, sequences}`（已解释的缺号不重复报 `sequence_gap`）；`sequence_gap` details `from_sequence`/`to_sequence`/`missing_sequences` 或 `rollback`；`unknown_definition` details `{revision}`；`acquisition_interrupt` 停止时 `stopped_during_interrupt:true`；`no_samples` 仅纯空区间写全局记录（`tag` NULL、`reason:"no_frames"`），带其他缺口的空行 `gap_flags` 仍含 `no_samples`；`clock_jump` details `{expected_utc, actual_utc, delta_seconds}`。
- 反馈区间按 UTC 月裁剪（旧月 `UPDATE`、新月种子）；设备事件 append-only 且按签名去重；`meta.seeded="1"` 仅写过种子的月库有（首月可无此键），查看器忽略未知 `meta` 键。
- 状态：`last_error` 失败尝试即写、下一次成功清零（退出超时设置后不清）；`consecutive_failures` 按失败月事务尝试次数累计；`unsaved_*` 仅在重试耗尽/退出超时丢弃后累计且本次运行内不自动清除；`lost_*` 仅写队列溢出丢最旧**已排队**批次；`records_written` 为实际 SQLite 行变更数（含种子行与 feedback close 的 UPDATE 行），`batches_written` 为成功月事务数；附加 `frames_seen`；停止后 `enabled:true/running:false/reason:""` 且同一实例不可再 `start()`。
- 起点：`ScopeApplication.start()` 先订阅并启动记录器，再启动测量处理器与启动恢复；退出在实时生产者（含设备线程）停止后再以 5 秒上限停止记录器。
- 工作树增补修复（2026-12-23，契约与测试同步）：查询改为按月过滤/SQL 聚合与流式两遍归并/有界聚合（`items`/`series`/`summary`/`export.csv`，CSV 限额流式即时 413），保持跨月去重、定义/段/缺口/极值语义；写入线程对首批/换窗批写失败及队列溢出保留有界解释上下文并在下一批恢复定义、反馈与设备事件，丢失范围仍可见；`feedback_states` 增加可选 `session_id` 与每会话 `session_last_commit_utc:<session_id>` 观察边界（旧库缺列可读、写入旧库仅追加列），跨会话不合并、跨月同会话可连续、开放区间不延伸到查询终点；月界先消费按采集时间归属的旧月积压再滚动，已封口/迟到帧显式记 `late_frame` 缺口而不静默改时刻（包括同月定时提交后采集时间落入已封口区间）；周期支持范围收窄至 `interval_seconds` 0.05–3600 秒、`flush_interval_seconds` 0.02–86400 秒，记录器缓存/展开/折叠有硬界；`scripts/history_benchmark.py --calibrate-5s` 以真实最终 schema 临时写入校准 30/50 路 5 秒点（1 小时采样约 319 字节/点，年估算约 60.3/100.8 GB；查询峰值见 NOW），不写整年并在退出前清理。复审补充：同一查询固定一致只读事务快照（活跃 WAL 直接只读事务；干净 WAL 乐观只读+文件/边车变化检测或必要时私有快照，不建原目录边车、不每次复制 GB 库）；`series` 对极端不可合并点与定义/缺口/反馈/设备事件设 413 `result_too_large` 硬上限，保留小规模超 `max_points` 如实返回。
- 复审第二轮修正：删除“拒绝写入共享/独占锁”式稳定读保护（它会阻塞记录器第二批提交产生只读错误）；无边车干净 WAL 改为乐观只读 + 主库/边车 stat 指纹检测（读取前后与 `series` 两遍之间），并发提交时放弃结果返回 503 `history_busy` 重查，写入永远优先且正常路径不复制大库；查看器异步端点收口为 AnyIO `to_thread.run_sync` + 每应用独立 `CapacityLimiter`（重查询 4 / meta 独立 1），不自建常驻线程池、取消不放大并发，长查询不阻塞 ASGI 循环。

## 工作分解与并行方式（5 个子 Agent）

| 工作流 | 主要写入范围 | 依赖 | 相对工作量 |
| --- | --- | --- | --- |
| A 记录核心 | `scope/history/{config,schema,recorder,store}.py` 及核心运行时小改、`tests/test_history_recorder.py` | 无；先供出稳定存储/事件语义 | 最大，约 35% |
| B 回放查询与运行时集成 | `scope/history/{query,viewer}.py`、`scope/history_viewer.py`、`scope/{application,main,web}.py`、`tests/test_history_viewer.py`、`tests/test_history_integration.py` | 依赖 A 的 schema/记录器接口；可先用契约和临时库开发查询 | 大，约 20% |
| C 独立回放前端 | `frontend/history.html`、`frontend/src/history/**`、Vite/package 历史入口、`frontend/scripts/history.mjs` | 依赖 B 的 API 契约；可先用合成 API 数据开发并做浏览器检查 | 大，约 20% |
| D 文档与测试入口 | `doc/**`、`README.md`、`frontend/README.md`、`scripts/run_offline_tests.py`、`tests/test_offline_tests.py` | 契约先行，实施后按真实结果更新 | 中小，约 10% |
| E 独立验收 | `tests/test_history_e2e.py`、独立验算/故障与跨月检查、`scripts/history_benchmark.py`（可选） | 依赖 A/B/C 可运行后集中验证；先搭验收矩阵 | 中，约 15% |

关键路径：A 记录核心 → B 集成/API → C 真实接口联调 → E 端到端与浏览器验收。D 可全程并行。第一波先以静态契约并行开发；第二波在 A/B 落地后联调；第三波由 lead 集成、复核 diff、运行定向回归和浏览器检查。以上比例只用于并行分工，不作为工期承诺；实际耗时按首轮可运行闭环校准。

## 验证要求（离线，不连 ART/反馈目标，不写真实用户配置）

- 新增定向分类 `history`：`test_history_recorder.py`、`test_history_viewer.py`、`test_history_integration.py`、`test_history_e2e.py`。不改全量授权规则；不运行裸 pytest。
- 记录核心：默认/非法配置；无订阅测量与 Ratio、共用订阅、暂停仍记录；区间均值/总体标准差/极值时间独立算例；定义切换/删除/同名重建/Ratio 来源变化；缺帧、无效值、队列丢弃、序号缺口、采集中断、时钟跳变、重启/代次/来源分段；无帧时反馈变化仍提交；跨月拆分与月初种子；30/50 路同负载（至少合成负载/短时）、慢盘/写失败/队列溢出/退出尾段与线程退出有界。
- 回放：只读且不创建/修改库；跨月查询与合并加权方差/极值独立参考；定义与反馈目标变化；缺口头寸；选区统计精确；CSV；错误/空历史/损坏库；记录器仍运行时读取已提交数据（后续提交刷新可见，不要求停止/强制 flush）；不导入设备/反馈/实时应用。
- 前端：`npm --prefix frontend run typecheck`、构建（含 history 入口，整包同步 `frontend/dist`）、`node frontend/scripts/history.mjs` 真实 Edge/Chrome 无头 + 合成 API（空/错误/多图/缩放/游标/选区/定义/CSV 下载/断线缺口，并确认未请求实时接口）、`node frontend/scripts/history-e2e.mjs --dist frontend/dist`（真实只读 viewer 子进程 + 独立跨月 SQLite 夹具 + 构建产物 + Edge）；实际结果与边界只记录在 [NOW](../current/NOW.md)。
- 正式入口默认开启且模拟模式零写入用隔离配置/临时目录验证；不启动真实 ART。运行时定向检查 `application`/`web`/`config`/`tooling` 与相邻回归；不把定向结果写成全量通过。
