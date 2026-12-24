---
kind: reference
status: active
scope: measurement-history.contract
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue working tree first-version local measurement history and independent read-only replay
source: project-maintained
---

# 长期测量记录与独立回放规范（首版）

本文固定首版本地测量历史与独立只读回放的实际行为契约。需求、使用场景与容量估算见 [长期测量记录与独立回放方案](../project/MEASUREMENT_HISTORY_PLAN.md)；首版接口、存储、分工与实现后核对见[首版实现约定](../project/MEASUREMENT_HISTORY_IMPLEMENTATION.md)；实际验证范围与结果只在 [当前状态](../current/NOW.md) 维护，未完成事项只在 [活跃待办](../status/ACTIVE_TODO.md) 维护。

现有浏览器内存趋势（`watchHistory.ts`、多路趋势）继续独立工作：它是逐帧显示缓存，刷新即清空，不写库、不替代本页的后台记录与跨重启回放。

## 范围与边界

首版交付：

- 正式入口 `python -m scope.main`（非 `--mock`）在后台默认开启记录；启用记录本身不启动采集、不应用配置、不放行输出。浏览器关闭或刷新不影响记录。
- 自动覆盖全部生效标量/Ratio（含无反馈订阅的测量）；多个 Worker 共用一路时统计只存一份；暂停反馈仍记录有效测量。
- 每路默认每 5 秒（可配）形成一个在线统计区间，每 600 秒（可配）批量提交到本地 SQLite；按 UTC 自然月分库，保留解释数据所需定义、反馈状态与设备事件，并标记记录缺口。
- 独立只读回放入口（独立进程/端口、独立前端入口 `history.html`），只展示已提交到数据库的数据，不访问记录器内存、不请求强制提交、不初始化实时应用。
- 记录与实时链路隔离：写失败、队列溢出、退出超时有界并可见；正常退出封存不足一个周期的尾段并确认写线程退出。

非目标与不变量：

- 不记录原始波形、逐次 PID 运算或发送器输出指令；不把反馈/设备状态快照宣称为完整指令审计。
- 不做历史自动清理、降采样落库、数据库迁移、多用户、远程访问或跨重启资源账本。
- 不修改设备生命周期、测量计算、反馈许可与输出规则；记录器只汇总结果，不参与健康判断或反馈许可。
- 不为历史功能新增 EventBus topic；不把回放接入实时页面或现有 WebSocket `/api/stream`。
- 浏览器内存趋势与回放页面互不替代、互不写入。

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

- `enabled` 缺省 `true`；`directory` 缺省 `~/.digital_scope/history`；`interval_seconds`、`flush_interval_seconds` 缺省分别为 `5`、`600` 秒。
- 配置沿用 `SettingsStore` 来源语义：用户文件优先、缺失时用项目默认；整个 `history` 段缺失或 `history:{}` 时使用默认值（`enabled:true`、默认目录、5/600 秒），用户文件中的 `history` 覆盖项目默认；读取/解析不创建历史目录或用户文件。
- 两个周期为有限正数且限定在可实现有界缓存的支持范围：`interval_seconds` 为 `0.05..3600` 秒、`flush_interval_seconds` 为 `0.02..86400` 秒；允许小数、不要求整除或互相整除；`bool` 不是合法数字。`enabled` 非布尔、`directory` 为空字符串或非字符串、周期非正/非有限或超出支持范围均视为配置错误。
- 未知字段保留且不解释，沿用现有配置文档语义。
- `validate_config_document` 校验 `history`，字段名/类型错误走现有 `ConfigError`；`config/default_config.json` 写入默认 `enabled`、`interval_seconds`、`flush_interval_seconds`，不写机器相关 `directory`。
- 正式入口启动时读取一次历史配置并交给 `ScopeApplication`；`ScopeApplication` 自身不在未收到显式历史配置时读取真实用户目录，默认禁用。`scope.main` 在历史配置读取失败时禁用记录并明确记录日志，不阻塞服务（启动恢复仍按原有规则报告配置失败）。
- `--mock` 时即使配置开启也不构造记录器、不创建目录/库、不接收运行中的模拟来源事件；`GET /api/state.history` 明确 `enabled:false, reason:"mock"`。
- 只通过正式入口配置开启；测试/嵌入调用方必须显式传入临时目录配置。自动化验证不得写 `~/.digital_scope` 或现场历史库。

## 运行时装配

- 实现位于 `scope/history/`，由 `ScopeApplication` 管理 `HistoryRecorder` 生命周期。通过现有 EventBus 消费 `frame.fitted`、`measurement.status`、`feedback.status`、`device.status`，不新增 topic。
- `EventBus.subscribe(topic, *, on_publish=None, maxsize=None)` 增加可选的**单订阅者**容量覆盖；默认容量与行为不变。记录器使用独立容量（`frame.fitted` 1024，`measurement.status`/`feedback.status`/`device.status` 各 64；`queue_sizes` 可注入更小值以测试丢弃），其他订阅者仍用原容量；`frame.fitted` 丢弃回调只做有界内存统计，不执行 I/O。
- `MeasurementStatus` 增加带默认值的加性字段 `specs: tuple[MeasurementSpec, ...] = ()` 与 `timestamp: float`（默认 `time.perf_counter()`；两者 `compare=False`）。`MeasurementProcessor.set_specs` 在同一把锁内发布与 `tag_versions` 同一版本的完整不可变定义快照和发布时刻；现有 HTTP 渲染仍只输出 `revision/tag_versions`，不改变既有响应形状。记录器按事件内定义关联版本，并结合 `on_publish` 捕获的发布时刻与帧 `acquired_at` 排序；`tag_versions` 非空但 `specs` 缺失时记 `unknown_definition` 并跳过该帧，不猜测定义（`specs` 与 `tag_versions` 均空表示删除全部定义）。
- `ScopeApplication` 新增 `history_config` 参数（`HistoryConfig` 或映射；`None` 表示禁用）及可选的 `history_config_error`（`scope.main` 用于把配置读取失败的 `config_error` 原因带入只读状态）。`authoritative_state()` 增加 JSON 安全的 `history_status`；`build_state_dto` 增加只读 `history` 字段（加性字段，缺省归一化为 `enabled:false, reason:"not_configured"`，并保留附加诊断字段）。记录器失败只进入状态/日志，不改变设备/测量/反馈许可。
- 装配顺序：`ScopeApplication.start()` 在测量处理器/启动恢复开始前订阅并启动记录器；退出时先停止设备、测量、反馈与异步生产者，再停止记录器（有界等待 5 秒）并退订锁存。`--mock` 不读取历史配置也不构造记录器（`reason:"mock"`）；`history_config` 缺省为 `not_configured`；`history.enabled=false` 为 `disabled`；配置非法/读取失败为 `config_error`；构造或启动失败为 `start_failed`（实时服务继续运行）。
- 时钟注入：`ScopeApplication` 提供可选的 `history_clock`、`history_wall_clock` 与 `history_poll_interval_s`，只在构造记录器时透传给 `HistoryRecorder`（默认用真实时钟与 50 ms 轮询），不改变配置语义、状态字段或线程模型；单调与墙钟必须成对提供，只给一个在构造期抛 `ValueError`（两个时钟来源相减会写出错误 UTC 或以 `clock_jump` 误切分段）。`--mock` 不构造记录器，注入参数不生效。`tests/test_history_e2e.py` 的 app 层验收用例经 `running_history_app` 注入受控时钟（`env.clock`，起始墙钟对齐 `interval` 边界、轮询 5 ms）：区间边界、刷盘、故障持续与离开封存点由测试 `advance()` 推进，不再按真实 UTC 相位忙等；发布时序仍以注入单调时钟严格递增，记录线程按真实 5 ms 轮询消费队列。
- 线程名为 `history-recorder`（记录线程）与 `history-writer`（写盘线程），纳入离线运行器 `RUNTIME_THREADS` 退出审计。
- 退出顺序：先停止设备、测量、反馈与异步生产者，再停止记录器（封存尾段、刷盘、等待写线程，有界超时）；不因历史停止失败改变实时链路的既有清理语义。

### 记录器状态

`HistoryRecorder.status()` 与 `GET /api/state.history` 至少包含下列字段（可加，不可少）：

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

禁用时 `enabled:false`，`reason` 取 `mock`/`disabled`/`not_configured`/`config_error` 等；启用且运行中 `running:true`、`reason:""`；正常停止后 `enabled:true, running:false, reason:""`；记录线程启动失败为 `start_failed`。实现另提供诊断附加字段（不替代上述字段）：`session_id`、`active_segment_id`、`active_tags`、`seeded_months`、`queue_batches`、`writer_running`、`frames_seen`。

状态字段语义：

- `running`：`history-recorder` 线程是否存活；`writer_running` 为写线程状态。
- `last_commit_utc` 仅在成功提交后更新；`last_attempt_utc` 为每次月事务尝试时刻。
- `last_error`：失败尝试即写入，下一次成功提交清零；退出超时会写入明确的超时/未完成信息（即使写线程稍后自行落盘也不清除）。
- `consecutive_failures`：按失败的月事务尝试次数累计（`retry_count` 次尝试失败即 +`retry_count`），任一成功提交清零。
- `pending_records`/`pending_since_utc`：写队列与在途待写记录；`queue_batches` 为排队批次数。
- `unsaved_from_utc`/`unsaved_to_utc`：写失败重试耗尽后丢弃批次的时间范围（含退出等待时限内未写完而丢弃的批次）；本次运行内保持可见、不自动清除。跨月批次中某月失败不影响其他月。
- `lost_records`/`lost_from_utc`/`lost_to_utc`：写队列溢出丢弃最旧排队批次（在途批次不计入 `max_batches`）时累计。
- `records_written`：成功提交的实际 SQLite 行变更数（含月初种子行与 `feedback_closes` 的 UPDATE 行）；`batches_written`：成功提交的**月事务**数（不是入队批次数）。

上述状态与失败不改变实时链路状态，也不改变设备/测量/反馈许可。

## 时间、分段与统计语义

### 时间映射

- 样本间隔用采集单调时钟（`FittedSnapshot.acquired_at`，`time.perf_counter()` 基准）计算，结合观测时的 `time.time()`/`perf_counter()` 锚点映射到 UTC；每个分段维护自己的单调↔UTC 映射，不直接混用墙钟。`MeasurementStatus.timestamp`/反馈快照 timestamp 与记录器时钟明显不同基准（>300 秒）时回退到观测时刻。
- 月界切换先消费队列中按采集时间仍属旧月的积压事件，再按墙钟越过月界封口旧月并写新月种子；统计行按采集时间所属 UTC 月归属，不把旧月积压帧夹到新月起点。月界封口后到达的旧月帧，以及定时/停止提交已把对应区间封口后到达的帧（采集时间早于当前活动区间起点），均不改写当前/新月统计，也不静默改时间：记录 `queue_drop` 缺口（details 含 `reason:"late_frame"` 与 `acquired_at_utc`）显式标出该迟到样本；透传的定时/停止封口同样先消费积压再滚动。支持范围内超大时间间隔按有界策略跳过中间空区间并记录 `no_samples` 缺口，details `reason:"gap_collapsed"`、`skipped_intervals`，避免极端周期或长期积压耗尽内存。
- 检测到墙钟相对单调时钟跳变（默认阈值 1.5 秒，可注入 `clock_jump_threshold_s`）时分段并记录 `clock_jump` 缺口；映射后的 `*_utc` 列保存 UTC epoch 秒（REAL），API 输出 ISO 8601 UTC 字符串（毫秒精度、`...Z`）。
- 统计区间边界按 UTC 对齐到 `interval_seconds`；首段从首帧（分段开始）或定义生效时刻开始；定义切换可在区间中间切分旧/新定义。区间终点取 `min(下一对齐边界, 下月月初, 切换/停止时刻)`：跨月不拆统计行，区间在 UTC 月界处封口，使每行只属于一个自然月库。`first_sample_utc`/`last_sample_utc` 含无效样本尝试（不只有效样本）。
- 事件按发布时刻与帧采集时刻交错处理：定义切换前采集的旧 revision 帧按旧定义累计（不丢），切换后按新定义；无发布时刻的手工状态按状态优先处理，旧 revision 帧安全跳过、不误套新定义。
- 每段记录 `tag_version`、`revision`、`segment_id`、`session_id`、`source`、`device_generation`。统计区间与缺口记录都带 `segment_id`；查看器在版本、会话或分段变化处断线。

### 分段条件

- 应用实例 `session_id` 与分段 `segment_id` 均为唯一 uuid（含重启唯一）。应用重启、设备 `generation` 或 `source` 切换、映射后时钟跳变、设备离开 `healthy` 时，结束当前分段及所有开放区间；首帧/恢复帧开始新分段。
- 设备 `healthy` 且同源时，帧 `generation` 小于当前设备代次视为旧代次迟到帧忽略；`generation` 更大或来源不同按切换处理（不硬性要求先收到新 `device.status`）。
- **来源过滤**：记录器只接收可记录来源（非 `sim`/`simulator`/`mock`）；模拟来源的帧、事件与设备状态不进入记录器。正式 `--mock` 入口根本不构造记录器；即使非 mock 应用出现模拟来源，也不会写入历史库。
- 换窗、Ratio 来源变化获得新 `tag_version`；同名删除重建也有新 revision/version；无关 tag 变化不拆本路统计。
- 断流期间不重填上次读数：无样本区间以 `valid_count=0` 和 `no_samples`/`acquisition_interrupt` 标记；计算与查询都不修补缺失值。纯空区间（无其他缺口）额外写 `no_samples` 缺口记录（`tag` 为 NULL，details `reason:"no_frames"`）；采集中断期间按生效定义输出 `valid_count=0`、`gap_flags` 含 `acquisition_interrupt|no_samples`、数值为 NULL 的行。

### 统计与质量

- `mean/std` 为区间内有效样本的算术平均与**总体**标准差；`min/max` 记录有效样本极值及出现时刻（样本采集时间映射到 UTC）；`valid_count/invalid_count` 计数。
- 无有效样本时 `mean/std/min/max/min_at/max_at` 均为 NULL（JSON `null`）；绝不写入 NaN/Infinity。
- `quality_json` 至少包含 `invalid_reasons`（原因 → 次数）与 `plateau_exceeded`（次数）；非有限值按无效处理。平台告警是诊断，不改变有效测量值或反馈许可。
- `gap_flags` 位：`1=queue_drop`、`2=sequence_gap`、`4=acquisition_interrupt`、`8=no_samples`、`16=unknown_definition`、`32=clock_jump`。区间内出现对应事件时置位，并保存缺口记录。
- `queue_drop`：`frame.fitted` 队列丢弃时，窗口取被丢弃帧所在对齐区间（clamp 到分段起点/月界），details `{count, sequences}`；被丢弃且已被解释的缺号不再重复报 `sequence_gap`。
- `sequence_gap`：同一分段内 `sequence_num` 非连续递增或倒退；details 含 `from_sequence`/`to_sequence`/`missing_sequences` 或 `rollback`，并以 `valid_count=0` 行补齐受影响区间（`gap_flags` 含 `no_samples|sequence_gap` 等）。
- `unknown_definition`：`measurement.status` 被合并/丢弃导致无法匹配帧版本；从首个未知 revision 帧开始到下一个已知帧/分段结束/停止时刻，期间帧跳过不计数，details `{revision}`，相关区间置位 16 并补 `valid_count=0` 行。
- `acquisition_interrupt`：设备离开采集状态到恢复帧或停止（停止时 details `stopped_during_interrupt:true`），中断期按生效定义输出 `valid_count=0` 行（flags 4|8）。
- `clock_jump`：窗口 `[min/max(旧估计, 新墙钟)]`，旧分段开放区间置位 32，details `{expected_utc, actual_utc, delta_seconds}`；跳变前采集但跳变后才轮询到的旧帧被丢弃，不映射到新时间轴。
- `no_samples`：仅“纯空区间”额外写全局缺口（`tag` 为 NULL，details `reason:"no_frames"`）；带其他缺口标志的空区间由对应缺口记录覆盖（其行仍含 `no_samples` 位）。

### 定义与事件

- **定义**为 append-only 事件。`defined` 记录新版本及完整 `MeasurementSpec` 字段（`spec_json`）；`removed` 记录删除（`spec_json` 为 NULL，`version=revision=被删版本`，`name`/`unit` 沿用旧定义，`valid_from_utc=observed_at_utc=删除时刻`）。只记录生效事实，不读取配置编辑草稿。`defined` 的 `valid_from_utc` 为生效观测时刻；若该版本首帧早于观测时刻且定义行尚未落盘，会把 `valid_from_utc` 提前到首帧时刻，`observed_at_utc` 保留观测时间。
- `name` 取 `semantic`（空则 `tag`）；`unit` 标量为 `V`、Ratio 为 `""`；当前核心没有独立单位字段，这是一致的直接映射。
- `version` 来自 `MeasurementStatus.tag_versions`；`definitions.revision` 一律等于该 tag 的定义 `version`（删除行同理）。`session_id` 是记录器所属应用实例，用于区分应用重启后重复的 version/revision 号；`definitions` 主键为 `(tag, revision, event_kind, session_id)`，跨月复制按 `(session_id, tag, revision, event_kind)` 去重并取最早 `valid_from_utc`；查看器按 `(session_id, tag, version)` 关联定义并推导有效区间。
- 统计行的 `revision` 记录该 tag 当前定义版本对应的测量 revision（当前核心的 `tag_versions` 中，发生变化的 tag 版本号即变更时的 revision，因此通常等于 `tag_version`）；不要用无关 tag 改版后的帧 revision 覆盖它，也不要因无关 tag 改版拆分本路区间；`tag_version` 是定义关联键。
- **反馈状态**以 `feedback.status` 快照为准。按 `(worker_id, session_id)` 保存状态区间（`measurement_key/status/preset_value/stop_reason/chain_type/target_info`）；初始观测开始一段，状态字段变化时关闭旧段并开新段，worker 消失时关闭旧段；正常退出把开放区间关闭到停止时刻。区间按 UTC 月裁剪：跨月时旧月行 `UPDATE valid_to_utc=月初`（带 `session_id` 限定），新月种子行 `[月初, NULL)` 沿用同一会话，实际关闭时 `UPDATE` 当月对应会话行。`valid_from_utc` 为观测到的生效时刻，`observed_at_utc` 为首次观察时间；不宣称完整指令审计，状态快照可能合并中间变化。不同 `session_id` 的区间永不合并/互相封口；同一会话跨月相邻同状态区间仍可连续合并。月库 `meta` 以 `session_last_commit_utc:<session_id>` 记录每个会话在该月最近一次成功提交的观察边界；查询开放区间只封口到其会话已提交观察边界（旧库无会话/边界信息时回退该月 `last_commit_utc`），不得把未关闭状态延伸到查询终点 `to`。旧库缺少 `feedback_states.session_id` 列仍可只读（按旧会话/月边界解释）；新写入旧库时只追加该可选列，不改写既有历史行。
- **设备事件**在 `device.status` 变化时写入，含 `state/source/generation/incident_id/requires_attention/message/recovery_attempt`；故障/恢复通过状态变化体现。`effective_from_utc` 为生效起点，`observed_at_utc` 为实际观察时间；append-only，相同 `(state, source, generation, message, incident_id, requires_attention, recovery_attempt)` 去重。
- **月初种子**：跨月运行时，在新月库首次写入/首次观察到新月时，为仍生效的定义、反馈状态和设备状态写入新月可解释记录（`valid_from_utc`/`effective_from_utc` 截到月初；`observed_at_utc` 保留原观察时间或月初观察时间）；写入后以 `meta.seeded="1"` 标记（仅写过种子的月库；首月可能没有该键），重复批次幂等不重复种子。不伪造未知的月初历史；进程若在月中启动，首个观察时间即有效起点。查看器忽略未知 `meta` 键。

## SQLite 存储（schema version 1）

每个 UTC 自然月一个库：`<directory>/history-YYYYMM.db`。写入使用 WAL + `synchronous=FULL`，每库事务提交；跨月批次按数据所属月份拆分。只读回放以 `mode=ro` 打开，不修改库、不触发提交。`*_utc` 列均为 UTC epoch 秒（REAL）。

```sql
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;
-- 键：schema_version="1", month="YYYY-MM", created_at_utc, last_commit_utc（ISO Z）, seeded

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

写入语义：

- 独立写线程按行所属 UTC 月拆分批次（统计按 `interval_start_utc`、定义按 `valid_from_utc`、缺口按 `start_utc`、反馈按 `valid_from_utc`、设备事件按 `effective_from_utc`），每库独立 `BEGIN IMMEDIATE` / `COMMIT` 事务；`feedback_closes` 显式携带月份与 `session_id`，对当月库中对应会话 `valid_to_utc IS NULL` 的区间做 `UPDATE` 封口（状态变化/跨月）。每次成功月提交在同一事务内把相关会话的 `session_last_commit_utc:<session_id>` 与 `last_commit_utc` 更新为提交时刻。
- 失败有限重试（默认 3 次尝试、约 0.1 s 退避），仍失败则丢弃该月当批数据并累计 `unsaved_from_utc`/`unsaved_to_utc` 与 `last_error`，后续批次继续工作；跨月批次中某月失败不影响其他月。`consecutive_failures` 按失败尝试累计，任一成功提交后清零。首批或定义/反馈变化所在批失败或写队列溢出丢弃时，写入线程保存有界的解释上下文（定义、未关闭/关闭中的反馈状态与设备事件，不含统计点与种子），在下一批次自动随同写入，因此后续统计/状态仍能解释自身定义与当前反馈；被丢弃的原始记录仍计入 `unsaved_*`/`lost_*` 保持可见。
- 写入队列与待写缓存均有界（默认 8 批、200,000 条；测试可注入更小上限）；溢出丢最旧**已排队**批次（在途批次不计入 `max_batches`）并累计 `lost_records` 与 `lost_from_utc`/`lost_to_utc`。
- 记录器内存缓存硬界（不随配置周期或积压无限增长）：关闭区间达到 8,000 条或待写非统计记录达到 8,000 条即提前有界入队；单次推进最多展开 1,024 个空区间，超出以 `gap_collapsed` 缺口显式跳过；`queue_drop` 回调缓冲 4,096 项、延迟丢弃缓冲 8,192 项、丢弃序号 4,096 项、缺口范围 4,096 项、revision 快照 256 项；写入线程失败/溢出恢复上下文每上限 128 月、每类定义 1,024/反馈 1,024/设备事件 512 行。支持范围内的最小周期与最大提交周期组合仍受这些硬界约束。
- 写盘、重试与临时文件都不得阻塞采集、测量、反馈或 Web 事件循环；每个连接设置 WAL + `synchronous=FULL` 与 `busy_timeout`（默认约 1 秒）。
- `meta.last_commit_utc` 在成功提交后更新；只读查看器以该值报告最后已提交时间。`meta.seeded='1'` 标记该月库的月初种子已写入（幂等，重复批次不会重复种子；首月可能没有该键）；`meta` 还含 `schema_version`、`month`、`created_at_utc`。查看器忽略未知 `meta` 键。
- 正常停止时先消费已入队事件、以停止时刻封存不足周期的尾段，把写队列刷完并 `join` 两线程（`HistoryRecorder.stop(timeout=5.0)`，幂等）；超时/未完全确认时 `last_error` 必有明确信息，剩余批次计入 `unsaved_*`，且写线程可能在重试结束后自行退出（有界 daemon）。停止后同一实例不可再次 `start()`（返回 False，避免重复入库）。启动失败（如目录是文件）返回 False、`reason:"start_failed"` 并带 `last_error`，无线程/目录副作用；`enabled=false`/`None` 不订阅、不建目录。异常断电可能丢失上次成功提交后的全部缓存。

## 只读回放接口

独立 Starlette 应用位于 `scope/history/viewer.py`，入口 `scope/history_viewer.py`。它不导入 `ScopeApplication`、设备、反馈、RPyC 或实时 Web 模块，不创建记录器、设备、自管常驻线程池或后台记录线程；异步路由通过 Starlette/AnyIO 运行时的 `to_thread.run_sync` 复用运行时工作线程，每个应用持有独立 `CapacityLimiter`（重查询 4、`meta` 独立 1）。默认静态目录 `frontend/dist`，入口文件 `history.html`；缺失时启动前明确失败。

```powershell
& .\.venv\Scripts\python.exe -m scope.history_viewer [--directory DIR] [--host 127.0.0.1] [--port 8001] [--static-dir DIR]
```

- 未给 `--directory` 时只读读取配置中的 history 目录（用户配置优先、缺省回退项目默认；未写 `history.directory` 时用 `~/.digital_scope/history`）；配置损坏或 `history` 字段非法时明确失败并返回非零，不静默回退到错误目录。只允许回环监听（`127.0.0.1`、`::1` 或 `localhost`，`localhost` 规范化为 `127.0.0.1`）；非回环地址参数解析失败（退出码 2）；默认 `127.0.0.1:8001`，端口 0 由系统分配并在启动日志打印实际地址。`--static-dir` 缺省为仓库 `frontend/dist`；缺 `history.html` 时在绑定端口前失败（退出码 1）。目录不存在按空历史返回，**不创建目录**。
- `GET /` 或 `GET /history.html` 返回 `history.html`，`/assets/*` 提供构建资源。只允许只读 GET/HEAD；其他方法返回 405（带 `Allow` 头）。错误 JSON 形状沿用实时服务：`{"ok":false,"error_code":"…","message":"…"}`。
- 所有时间查询参数 `from`/`to` 为带时区的 ISO 8601（`Z` 或偏移），返回值为 UTC ISO 8601 字符串（毫秒精度，以 `Z` 结尾）；`tags` 为逗号分隔、去首尾空白并去重保序，最多 64 项，空项非法；`max_points` 默认 1200、范围 50–5000（按每路预算，非十进制整数或越界返回 400）。所有响应（含错误与静态资源）带 `Cache-Control: no-store`。
- 查看器只读已提交数据，不访问记录器内存、不请求强制提交，不因查询/刷新改写数据库。记录器**仍运行时**也可读取已提交库（不需要停止记录器或强制 flush）；后续提交在下次刷新/重新查询后可见。只读打开的库被写入方短暂锁住时以 `history_busy`（503）提示稍后重试。
- 同一查询请求固定一致只读视图：每个涉及的月库在打开后立即开始并保持读事务直到请求结束，多遍归并/多表读取（定义、缺口、反馈、设备事件）共享同一快照，活跃 WAL 在请求期间提交新帧不会改变本请求结果或造成越界。活跃 WAL（`-wal`/`-shm` 存在）直接 `mode=ro` + 读事务打开，不在原目录创建边车，也不阻塞写线程提交；无边车的干净 WAL 采用乐观只读 + 文件/边车 stat 指纹检测：不在原目录创建边车、不对写端加拒写/独占锁（写入永远优先），每次读取前后及 `series` 两遍之间检测主库与边车变化，发现并发提交立即放弃结果返回 `history_busy`（503，提示稍后重试），不会用错配元数据导致断言/越界；缺 `-shm` 或带热回滚日志时退回私有临时快照（复制到临时目录，不改原目录）。正常活跃/干净库路径不按请求复制 GB 级库。
- 查看器异步端点把完整读操作（解析/查询/序列化或 CSV 编码）移入 AnyIO 工作线程并用每应用独立 `CapacityLimiter` 限流；长 `series`/`summary`/CSV 查询期间 ASGI 事件循环仍可响应 `meta` 等请求，`meta` 独立 limiter（1）不被重查询占用。重查询 limiter 为 4，等待者在事件循环排队而非进入无界线程队列；使用默认 `abandon_on_cancel=False` 并以 shield 保持取消后的工作线程继续持有槽位直到结束，正常取消不放大并发；AnyIO 运行时工作线程随应用事件循环生命周期回收，不自行 shutdown/常驻池，不修改实时链路。限制：被取消的长查询线程仍会运行到当前只读操作结束（期间占槽）；排队请求无优先级/FIFO 保证（meta 独立通道除外）。

**错误语义（按实现裁决）：**

- 错误响应沿用实时服务的 `{"ok":false,"error_code":"…","message":"…"}` 形状。400：缺少必填参数 `missing_parameter`、时间格式/时区 `invalid_time`、`from>=to` `invalid_range`、`max_points` 非法/越界 `invalid_max_points`、`tags` 超限/非法 `invalid_tags`、未知查询参数 `unknown_parameter`、重复参数 `duplicate_parameter`（重复一律 400；`invalid_parameter` 保留未用）。各路由允许的查询键：`meta` 无参数；`items` 仅 `from`/`to`；`summary` 与 `export.csv` 仅 `from`/`to`/`tags`；`series` 另允许 `max_points`。未匹配路由 404 `not_found`；方法不允许 405 `method_not_allowed`；CSV 超出行数上限（默认 200,000）413 `export_too_large`；`series` 选中范围内不可合并统计点或辅助事件超过硬上限 413 `result_too_large`（提示缩小时间范围或减少测量项）；存储/数据库错误：`history_busy`（503，读取时库被锁约 2 秒 busy timeout 后报错，或干净 WAL 读取前后/两遍之间检测到并发提交而放弃结果，提示稍后重试），`history_corrupt`（含损坏/坏 `quality_json`/坏 meta 时间）、`history_schema_invalid`（缺表/缺列/旧 schema 无 `session_id`/meta 月份不一致/缺 `schema_version`）、`history_schema_unsupported`（`schema_version` 非 `"1"`）、`history_unavailable`（目录不可读/不是目录）（均 500），未预期异常 `internal_error`（500）。错误与损坏库读取都不得修改或重建历史库。
- `meta`/`items` 的首末时间取已提交 `stats` 行的 `min(interval_start_utc)` / `max(interval_end_utc)`；范围内没有统计行时为 `null`，不根据定义/事件伪造取值范围。

### `GET /api/history/meta`

```json
{
  "ok": true, "schema_version": 1, "directory": "…", "timezone": "UTC",
  "server_time_utc": "…", "latest_committed_utc": "…",
  "months": [{"month": "2026-12", "first_utc": "…", "last_utc": "…", "size_bytes": 0}]
}
```

扫描目录中的 `history-YYYYMM.db`（忽略非历史文件）；目录不存在按空历史返回，不创建目录。`directory` 为规范化绝对路径。`latest_committed_utc` 取各库 `meta.last_commit_utc` 最大值，没有则为 `null`。`months` 按月份稳定排序，`first_utc`/`last_utc` 取该库 `stats` 的 `min(interval_start_utc)`/`max(interval_end_utc)`（无 stats 为 null），`size_bytes` 为库文件大小。

### `GET /api/history/items?from=…&to=…`

```json
{"ok": true, "from": "…", "to": "…", "items": [
  {"tag": "signal", "name": "原始读数", "unit": "V", "feature": "Mean",
   "first_utc": "…", "last_utc": "…", "point_count": 1, "versions": [1]}
]}
```

列出该范围内有统计数据的 tag，按 `(name, tag)` 稳定排序；不包含未提交区间。`first_utc`/`last_utc` 取已提交 `stats` 行的 `min(interval_start_utc)`/`max(interval_end_utc)`（无 stats 为 null，`meta.months` 同理）；`point_count` 为原始统计行数；`versions` 为范围内出现过的 `tag_version` 升序去重；`name`/`unit`/`feature` 取覆盖该范围的最近生效定义（无覆盖定义时取历史最新定义）。

### `GET /api/history/series?from=…&to=…&tags=a,b&max_points=1200`

```json
{"ok": true, "from": "…", "to": "…", "max_points": 1200, "latest_committed_utc": "…",
 "items": [{
   "tag": "a", "name": "…", "unit": "V", "feature": "Mean",
   "definitions": [{
     "tag": "a", "version": 1, "revision": 1, "session_id": "…", "name": "…", "unit": "V",
     "feature": "Mean", "channel": 0, "start_ms": 0.0, "end_ms": 0.0,
     "semantic": "", "numerator_tag": "", "denominator_tag": "",
     "plateau_check": false, "plateau_abs_v": 0.01, "plateau_rel": 0.05,
     "valid_from_utc": "…", "valid_to_utc": null, "observed_at_utc": "…"
   }],
   "points": [{
     "start_utc": "…", "end_utc": "…", "mean": 1.0, "std": 0.1,
     "min": 0.8, "min_at_utc": "…", "max": 1.2, "max_at_utc": "…",
     "valid_count": 10, "invalid_count": 0, "gap_flags": 0, "quality": {},
     "tag_version": 1, "revision": 1, "segment_id": "…", "session_id": "…", "merged_count": 1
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

- `items` 按请求 `tags` 去重保序输出；`name`/`unit`/`feature` 取覆盖该范围的最近生效定义，无覆盖定义时回退 `tag`/`""`/`""`。`definitions` 为覆盖范围内生效过的定义快照（含 `from` 之前已生效的版本），带推导的有效起止（`valid_to_utc=null` 表示到当前/月末仍有效）与 `session_id`。`points` 同样带 `session_id`；点通过 `(session_id, tag, tag_version)` 关联定义，`revision` 只作追溯，不要假设每个统计点的 `revision` 都等于帧 revision 或都有独立的定义事件。查看器在版本、会话或分段变化处断线。
- `points` 为区间统计；未缩小时 `merged_count=1`。长时间范围按显示宽度合并：只在**同一 `(session_id, tag_version, segment_id)`、连续、且均为完整有效区间**内合并；遇到定义变化、分段/会话变化、任何 `gap_flags != 0`、`valid_count == 0`、区间不连续或超出 `max_points` 时不得跨段合并。合并公式：`N=Σnᵢ`，`mean=Σnᵢmeanᵢ/N`，`M2=Σ(nᵢ·stdᵢ²+nᵢ(meanᵢ−mean)²)`，`std=sqrt(M2/N)`；保留全局 min/max 及对应时间；计数、质量标记和 `invalid_reasons`/`plateau_exceeded` 累加/按位或；`start/end` 取并集边界；`merged_count=Σ`。无有效样本输出 `null` 数值，不修补。小规模不可合并行仍按原契约如实返回（可超过 `max_points`），但 `series` 设极端硬上限：单路不可合并/输出点数上限 5,000、选中范围输出总点数上限 350,000、缺口输出上限 20,000；定义事件、缺失/缺口、反馈状态、设备事件读取上限分别为 20,000 / 10,000 / 10,000 / 5,000；超限抛 413 `result_too_large` 并提示缩小时间范围或减少测量项。正常连续有效数据 30 天按 `max_points` 合并，不因这些上限被拒。
- `gaps` 为与 `[from,to)` 相交的缺口记录，不裁剪记录字段；`tag` 为 null 的全局缺口对所有 item 生效，匹配 tag 的缺口只进入对应 item；区间内无效样本另由 `invalid_count/quality` 表示。`feedback` 仅返回所选 tags 对应 `measurement_key` 的 Worker 状态区间，按 `(worker_id, session_id)` 隔离并在同会话内合并跨月同状态种子，裁剪到 `[from,to)`；显式已关闭区间保留实际 `valid_to_utc`，开放区间封口到该会话已提交观察边界（或旧库月提交边界）且不超过 `to`，返回的 `valid_to_utc` 非 `null`但绝不把查询终点当作运行证据；`observed_at_utc` 保持原始观察时间。`device_events` 包含 `from` 之前最后一条基线事件与范围内事件，`effective_from_utc` 裁剪到范围起点；跨月相邻同状态种子合并。
- 未知 `tags`：`series` 对范围内既无统计也无定义的 tag 返回空 item（`name=tag`、`unit=""`、`feature=""`、空 `definitions/points/gaps`）；若该 tag 在范围内有定义但无统计，仍作为已知项返回元数据/`definitions` 与空 `points/gaps`；`summary` 省略无统计行的 tag、保持请求 tags 顺序；`export.csv` 不产生数据行。
- 读取跨月库时，统计只取与 `[from,to)` 相交且按 `interval_start_utc` 归属该月库的统计行（跨月重复副本被月界去重）；反馈/设备区间按范围裁剪；定义/反馈相邻区间可跨月合并。不得重复计数。`items` 使用按月 SQL 聚合、`series`/`summary`/`export.csv` 使用逐行流式查询与有界聚合/两遍归并，不把全量统计行 `fetchall` 或长期持有全量字典；CSV 行数上限在流式读取中立即检查并抛 413，不等待读取整月或构建超限输出。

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

无可计算样本时数值为 `null`；`incomplete_count` 为带任意 `gap_flags` 的原始区间数。选区统计不跨定义语义作额外解释，界面应同时展示涉及的定义。

### `GET /api/history/export.csv?from=…&to=…&tags=a,b`

导出范围内所选 tag 的原始统计点（不按显示预算合并）。UTF-8 CSV，表头固定：

`tag,definition_version,revision,interval_start_utc,interval_end_utc,mean,std,min,min_at_utc,max,max_at_utc,valid_count,invalid_count,gap_flags,quality_json,segment_id,source,device_generation,session_id`

`Content-Type: text/csv; charset=utf-8`；`Content-Disposition: attachment; filename="history-<fromUTC>-<toUTC>.csv"`（UTC 时间戳 `YYYYMMDDTHHMMSSZ`），响应头 `X-History-Row-Count` 给出数据行数（不含表头）。UTF-8、`\n` 换行、无 BOM；行按 `(interval_start_utc, interval_end_utc, tag, session_id, tag_version, revision, segment_id)` 排序；数值用 `repr(float)` 文本、空值空串，不写 NaN/Infinity；`quality_json` 为规范化紧凑 JSON。设置合理行数上限（默认 200,000），超限返回 413 JSON 错误 `export_too_large` 并提示缩小范围。

## 独立回放前端

- 新增 `frontend/history.html` 与 `frontend/src/history/**`，不复用 `store.ts` 的实时初始化/WebSocket/写操作；只调用上述 `/api/history/*` 只读接口。Vite 构建同时输出 `index.html` 与 `history.html`，保留既有实时入口。
- 页面明确标注“只读 · 只显示已提交数据”、最后提交时间、浏览器显示时区（例如 `Asia/Shanghai (UTC+08:00)`）和刷新按钮；刷新重新读取，不请求强制 flush。未提交的最近区间允许暂不可见。
- 时间范围（快捷 + 自定义）、测量多选、跨月查询；缺省选择最近 24 小时（有历史时）和最先若干路，空历史有明确提示。
- 多图共享 x 轴：同步缩放/平移/重置、悬停/固定游标（显示时间与各路数值/目标）、均值线、min–max 包络（含极值点/时间提示）、±1σ 带、目标线（按 Worker 当前有效设定值分段）、反馈状态（运行/暂停/空闲及原因）、故障标记；定义变化、分段/会话/断流/缺口处断线，并给出缺口类型图例（无效、队列丢弃、序号缺口、采集中断等）。
- 选区统计：在图上选择时间区间后调用 summary，显示有效/无效计数、均值、总体标准差、极值及时间、涉及定义；可清除。定义查看：按游标时间展示所选路生效定义（特征、通道、窗口、Ratio 来源、版本/有效区间），不只显示最新。
- CSV 导出覆盖所选路和当前时间范围；不导出未提交内存数据。
- 不启动示波器/设备/反馈也可用；页面不请求 `/api/state`、`/api/feedback`、`/api/stream`，不发送写请求。桌面宽度可用，键盘可达；加载/空/错误态明确。
- 页面使用说明、稳定 `data-testid` 与浏览器检查边界见 [前端说明](../../frontend/README.md#独立回放测量历史)。浏览器级验证通过 `npm --prefix frontend run test:history`（即 `node frontend/scripts/history.mjs`，真实 Edge/Chrome 无头、合成 API 或隔离 viewer 数据）与构建/类型检查记录，实际结果只在 [NOW](../current/NOW.md) 维护。`npm run build`（先 `vue-tsc --noEmit`）同时输出 `index.html` 与 `history.html`；历史入口资源命名为 `assets/history-*`，既有实时入口与共享 chunk 保持 `assets/index-*`；同步 `frontend/dist` 时须整包同步（新 `index.html` 会引用新 `index-*` 共享 chunk）。

## 隔离、故障与退出语义

- 记录器运行在独立 `history-recorder` 线程，磁盘写入在独立 `history-writer` 线程；EventBus 入队与丢弃回调只做内存操作，采集回调、测量线程、反馈线程与 Web 事件循环均不等待磁盘。
- `frame.fitted` 队列满时淘汰旧项并计入 `queue_drop` 缺口；`measurement.status` 等丢失导致版本无法匹配时记 `unknown_definition`。记录写队列/缓存有界，慢盘或写失败不得反压实时链路。失败有限重试，重试耗尽记录 `last_error` 与未保存范围（写队列溢出另计丢失范围），后续批次继续尝试。
- 记录器启动/运行/退出异常只进入 `state.history` 与日志；不会停止采集/测量/反馈，不改变输出许可。查看器与记录器互不依赖：实时服务关闭或未启动时仍可只读回放；查看器失败不影响实时服务。
- 正常退出在停止实时生产者之后停止记录器，封存尾段并限时等待写线程；线程名由离线运行器审计。正常退出后线程不应存活；超时/失败状态可见，写线程可能在重试结束后自行退出（有界）。
- 自动化验证仅用临时目录、合成数据或受控替身，不连接真实 ART/反馈目标，不写 `~/.digital_scope` 或现场历史库。

## 限制与未实现项

- 不记录原始波形、逐次 PID 与输出指令；回放只显示区间统计、极值、目标/反馈状态与设备事件，不能还原区间内完整变化过程。
- 区间统计无法还原极值出现时刻之外的瞬时变化；长时间合并只在同一版本、会话与分段内进行，遇到缺口/无效/不连续不合并。
- 正常退出/写入失败/异常断电可能丢失上次成功提交后的缓存；默认正常写入时通常窗口约为最近 10 分钟（`flush_interval_seconds`），具体以 `state.history` 与库内 `latest_committed_utc` 为准。
- 历史库不自动清理、不降采样落库、不迁移 schema；月度文件按数据所属月份拆分。保留期、磁盘配额与容量告警不在首版范围。
- 历史库 schema version 固定为 1；首版不迁移旧/不兼容 schema，遇到时查看器明确报 `history_schema_invalid`/`history_schema_unsupported`，不修改库。
- 反馈/设备状态快照可能遗漏中间变化，不是完整指令审计；不据此推断设备健康或许可。
- 月份种子与首版时间语义不声称还原进程启动前的历史；进程若在月中启动，首个观察时间即有效起点。
- 回放只读已提交数据，未提交的最近区间暂不可见；查看器不触发强制 flush、不访问记录器内存。
- 极端不可合并数据/辅助事件有上述 413 硬上限；小规模超 `max_points` 如实返回；查询内存仍随输出点数与上限增长（请求方应缩小范围/降低 `max_points`）。
- 实机长期运行、容量/性能对照、真实磁盘故障与断电恢复的现场证据、发布交付不在离线验收范围；未关闭事项见 [活跃待办](../status/ACTIVE_TODO.md)。

## 验证与修改规则

- 定向分类 `history`（[离线运行器](../../scripts/run_offline_tests.py)）包含 `tests/test_history_recorder.py`（记录核心与独立算例）、`tests/test_history_viewer.py`（只读查询/API/错误/跨月合并）、`tests/test_history_integration.py`（`ScopeApplication`/`main`/Web 集成、mock 零写入与线程退出）、`tests/test_history_e2e.py`（独立验收：真实 recorder+writer+viewer 端到端、跨月、重启/缺口、只读与加权方差参考，含记录器仍在运行时读取已提交数据的回归）。分类完整性、线程审计与范围选择由 `--group tooling` 核对。
- 相关相邻回归：`application`、`web`、`config`、`tooling` 与既有 `phase2`；不把定向结果写成全量通过，不运行裸 pytest，不通过分批遍历全部组变相执行全量。
- 前端：`npm --prefix frontend run typecheck`、构建（含 `history.html` 入口）、`node frontend/scripts/history.mjs` 合成 API 真实浏览器无头检查、`node frontend/scripts/history-e2e.mjs --dist frontend/dist` 真实只读 viewer 子进程 + 独立跨月 SQLite 夹具 + 构建产物 + 真实浏览器检查；与实时页面 smoke 分开记录。同步 `frontend/dist` 时须整包同步（新 `index.html` 引用新的 `index-*` 共享 chunk）。
- `scripts/history_benchmark.py` 提供 30/50 路短时合成负载观察（真实 `HistoryRecorder`+`HistoryStore`+SQLite+`HistoryReader`，默认 3 秒/配置、临时目录，`--json` 可机读），以及 `--calibrate-5s --channels 30 50 --sample-hours N` 在临时目录用真实最终 schema 写入 5s 点校准每点字节、线性年估算与查询峰值（默认 1 小时采样，不写整月/整年并在退出前清理）；只说明短时相对开销与采样容量估算，不替代长期运行、真实磁盘/容量或现场性能验收。
- 本节只规定验证边界，具体执行结果、输入、耗时与未执行项只在 [NOW](../current/NOW.md) 维护；[AGENTS](../../AGENTS.md) 的离线、临时目录与全量授权规则同样适用。
