# AGENTS.md

Rules for AI agents working in this repository.

## Project Shape

This project is a PyQt6 + EventBus based digital oscilloscope for ART USB acquisition hardware.

The intended runtime architecture is:

```text
hardware callback -> DeviceManager -> frame.raw -> MeasurementProcessor -> frame.fitted
frame.raw / frame.fitted -> UIBridge -> Qt UI
frame.fitted -> FeedbackManager -> FeedbackWorker

DevicePanel / file apply -> ConfigControl -> config.change -> ConfigWorker -> DeviceManager
DeviceManager -> device.status -> FeedbackManager / UIBridge
ConfigControl / ConfigWorker -> config.result -> UIBridge
MeasurementPanel / file load -> MeasurementControl -> measurement.specs.changed / measurement.remove
    -> MeasurementConfigWorker -> MeasurementProcessor -> measurement.status -> FeedbackManager / UIBridge
MeasurementControl -> measurement.result -> UIBridge
UI command -> EventBus command topic -> runtime worker -> state/data topic -> UI
```

## Non-Negotiable Architecture Rules

- Runtime and business events must use `scope.runtime.EventBus`.
- Qt signals are for local UI interactions and Qt main-thread bridging only.
- Hardware configuration changes and communication tests must use the shared `ConfigControl`, `config.change` and `ConfigWorker`.
- `DeviceManager` owns device lifecycle, state transitions and callback bindings. Run driver operations on the device thread. Only an `applied` receipt confirms that the requested configuration started acquisition.
- Acquisition callbacks must only create/publish `RawFrame` data and perform minimal bridge polling.
- `DeviceManager` checks ART progress independently of UI and frame delivery. Hardware faults receive at most one automatic reconnect on the device thread; no automatic simulator fallback or process restart. Only a fresh valid frame from the current recovery session restores acquisition health. Real outputs still need manual rearming.
- Measurement computation must live in `MeasurementProcessor`.
- Submit complete measurement snapshots through the shared `MeasurementControl`, including deletions. Use `measurement.result` for request outcomes and `measurement.status` for the active revision.
- PID math must live in `PidController`.
- Feedback runtime behavior must live in `FeedbackManager` and `FeedbackWorker`.
- Do not reintroduce `scope/processing/`.
- Do not reintroduce `FeedbackSlot`, `DataSubscription`, `PidFeedbackSlot`, or `dispatch_raw()`.
- Do not add blocking I/O to Qt UI slots or feedback processing.

## EventBus Topics

Current required topics:

- `frame.raw`
- `frame.fitted`
- `config.change`
- `config.result`
- `measurement.specs.changed`
- `measurement.remove`
- `measurement.result`
- `measurement.status`
- `feedback.worker.command`
- `feedback.status`
- `runtime.metrics`
- `device.status`

`frame.fitted` 的 `invalid_reasons` 按 tag 锁存，普通帧淘汰不能丢失暂停原因。每个 worker 独立消费最新值。真实输出要求 `device.status` 为健康 ART、帧来源和代次匹配、采集时间有效、测量定义仍有效、worker 已启用。模拟、重建、故障或退出时禁止真实输出，恢复后需手动放行。远程设定值不得改写误差保护。

## UI Rules

- UI panels may publish business commands to EventBus.
- UI panels must not directly call hardware methods.
- UI panels must not directly mutate runtime workers except through approved command APIs.
- `UIBridge` delivers frames, device, measurement and feedback status, and device and measurement command results on a Qt timer. Do not rely on new frames to update status.
- Keep local widget interactions as Qt signals/slots.

## Config Rules

- Device runtime configuration is `scope.hardware.DeviceConfig`.
- JSON persistence must explicitly serialize/deserialize dataclasses.
- Loading a config file may update UI state, but applying hardware changes must still publish `config.change`.

## Testing Rules

每个测试场景须说明触发条件、错误行为、可观察结果与独有覆盖；同入口同故障合并，源码形状检查改为行为验证。不得复制生产逻辑测试复制品，异常与时序测试须确保实际进入目标故障阶段。模块职责与合并依据见 [回归测试职责](doc/guides/REGRESSION_TESTS.md)。

- 后续修改优先定向回归：按改动模块选择分类、测试文件或具体节点；跨模块只增加受影响的相邻边界测试。选择范围与覆盖理由应向用户简要说明。
- **全量回归必须先向用户说明具体理由、执行范围、预期耗时/成本与定向回归无法覆盖的风险，并获得用户明确授权后才能运行。** “修改/修复/验证”不自动包含全量授权；此前任务的一次授权不沿用为后续任务的永久授权。
- 无授权不得运行 `--full`、裸 `pytest` / `pytest tests`，也不得通过分批执行所有分类等方式变相全量。定向失败先定位故障，不能自动升级全量。
- 纯文档修改只做文档治理与 diff 检查。共享基础设施或跨模块改动也先完成定向验证；只有确有剩余风险时才申请全量。用户明确要求全量时，说明理由与范围后直接执行，无需重复询问。
- 使用项目 `.venv\Scripts\python.exe`，优先使用带离线保护的分类入口：

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --list
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group measurement
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests tests/test_pid_controller.py::test_pid_step_basic
```

分类、改动影响映射和经授权的全量命令见[回归测试职责](doc/guides/REGRESSION_TESTS.md)。`--e2e` 选择完整端到端子集，仅在应用流程相关时运行；定向 E2E 可指定文件/节点。命令行显式选择不代替会话授权。实物操作与证据另按 [ART 验收](doc/guides/ART_ACCEPTANCE.md) 执行。

Current test baseline and evidence: [`doc/current/NOW.md`](doc/current/NOW.md).

If the project environment cache/temp directories deny access, use the dedicated temporary-directory command in [`doc/guides/ENVIRONMENT.md`](doc/guides/ENVIRONMENT.md).

## Documentation Rules

- Documentation navigation: [`doc/README.md`](doc/README.md).
- Current committed project state and test evidence: [`doc/current/NOW.md`](doc/current/NOW.md), the single current-state authority.
- Metadata, classification, lifecycle and authority: [`doc/governance/DOCUMENT_METADATA.md`](doc/governance/DOCUMENT_METADATA.md).
- If architecture changes, update `doc/project/ARCHITECTURE.md`.
- If topics change, update `doc/specs/EVENTBUS_SPEC.md` and the topic list above.
- If feedback behavior changes, update `doc/specs/FEEDBACK_SPEC.md`.
- If project status changes, update `doc/current/NOW.md`; maintain outstanding work only in `doc/status/ACTIVE_TODO.md`. Update `doc/status/ROADMAP.md` when development direction changes.
- New documents must have governance front matter and an index entry. Root documentation is limited to README.md, AGENTS.md and optional CONTEXT.md; dependency manifests remain runtime assets.
- Keep archived/superseded/deprecated material out of current authority. Preserve history under `doc/archive/`; dated records belong under `doc/status/`.
- Do not refresh `last_verified` merely because a file moved; separate offline evidence and hardware observations.
- Pure documentation changes require governance validation and `git diff --check`:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1
git diff --check
```

## Validation Rules

- 每一道校验必须说明它能发现哪一种上游无法发现的故障，否则就合并。外部输入、跨进程边界、硬件执行前和持久化完整性各有必要的校验，但同一份未变化的数据没必要层层自证清白。
- 具体校验职责及保留理由见 `doc/project/ARCHITECTURE.md` 的“校验职责与合并原则”。等待后复查可变状态，不重复验证已接受的不可变数值。

## Forbidden Patterns

- No direct hardware control from `DevicePanel` or `ScopeApp`.
- No runtime polling of UI state as the long-term mechanism for measurement specs.
- No new long-running work in the Qt main thread.
- No broad rewrites unrelated to the requested change.
