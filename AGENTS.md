# AGENTS.md

Rules for AI agents working in this repository.

## Project Shape

This project is a PyQt6 + EventBus based digital oscilloscope for ART USB acquisition hardware.

The intended runtime architecture is:

```text
hardware callback -> frame.raw -> MeasurementProcessor -> frame.fitted
                                      |
                                      +-> UIBridge -> Qt UI
                                      +-> FeedbackManager -> FeedbackWorker

UI command -> EventBus command topic -> runtime worker -> state/data topic -> UI
```

## Non-Negotiable Architecture Rules

- Runtime and business events must use `scope.runtime.EventBus`.
- Qt signals are for local UI interactions and Qt main-thread bridging only.
- Hardware configuration changes must go through `config.change` and `ConfigWorker`.
- Acquisition callbacks must only create/publish `RawFrame` data and perform minimal bridge polling.
- Measurement computation must live in `MeasurementProcessor`.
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
- `measurement.specs.changed`
- `measurement.remove`
- `feedback.worker.command`
- `feedback.status`
- `runtime.metrics`

Intent-control simulation also registers `power.command` (PowerCommand with acknowledgement)
and `power.status` (optical target/settling state). See the EventBus and feedback specs.

`frame.fitted` 载荷 `FittedSnapshot` 含 `invalid_reasons`（tag → 原因）；比值测量分母接近 0 或源无效时不产出值而登记原因，`FeedbackManager` 据此让对应 worker 自动暂停。

Planned status topics:

- `device.status`

## UI Rules

- UI panels may publish business commands to EventBus.
- UI panels must not directly call hardware methods.
- UI panels must not directly mutate runtime workers except through approved command APIs.
- `UIBridge` is the bridge from runtime frame data into Qt display updates.
- Keep local widget interactions as Qt signals/slots.

## Config Rules

- Device runtime configuration is `scope.hardware.DeviceConfig`.
- JSON persistence must explicitly serialize/deserialize dataclasses.
- Loading a config file may update UI state, but applying hardware changes must still publish `config.change`.

## Testing Rules

Use the project's uv environment, not the global Python installation:

```powershell
& .\.venv\Scripts\python.exe -m pytest -q
```

Current local test evidence: [`doc/README.md`](doc/README.md). The original committed baseline remains in [`doc/current/NOW.md`](doc/current/NOW.md).

If the local conda cache/temp directories deny access, use the dedicated temporary-directory command in [`doc/guides/ENVIRONMENT.md`](doc/guides/ENVIRONMENT.md).

## Documentation Rules

- User direction (2026-11-17): consolidate ALL local changes, operations, explanations, validation and remaining work since the initial GitHub checkout in [`doc/README.md`](doc/README.md). Update that file for subsequent work; do not create separate local operating/change guides.
- User direction (2026-11-25): write all records for human readers. Lead with the outcome, practical steps, and relevant limitations; use clear language and meaningful headings, avoid repetition and chronological tool-call logs, and keep detailed evidence easy to find without crowding the main explanation. Preserve necessary history and technical detail.
- Documentation navigation and current local working-tree authority: [`doc/README.md`](doc/README.md). Original committed baseline and historical evidence remain in [`doc/current/NOW.md`](doc/current/NOW.md).
- Metadata, classification, lifecycle and authority: [`doc/governance/DOCUMENT_METADATA.md`](doc/governance/DOCUMENT_METADATA.md).
- Record local architecture, topic, feedback and status changes in `doc/README.md`, including affected files and validation boundaries. Keep the topic list above accurate. Existing specifications and backlog files remain reference material; local changes and current remaining work are maintained together in the central file per the user's instruction.
- New documents must have governance front matter and an index entry. Root documentation is limited to README.md, AGENTS.md and optional CONTEXT.md; dependency manifests remain runtime assets.
- Keep archived/superseded/deprecated material out of current authority. Preserve history under `doc/archive/`; dated records belong under `doc/status/`.
- Do not refresh `last_verified` merely because a file moved; separate offline evidence and hardware observations.
- Pure documentation changes require governance validation and `git diff --check`:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1
git diff --check
```

## Forbidden Patterns

- No direct `DevicePanel -> ScopeApp._on_art_config` control path.
- No runtime polling of UI state as the long-term mechanism for measurement specs.
- No new long-running work in the Qt main thread.
- No broad rewrites unrelated to the requested change.
