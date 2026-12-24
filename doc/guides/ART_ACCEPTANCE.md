---
kind: procedure
status: active
scope: acceptance.art
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue second-stage working tree, offline verification only; ART acceptance tool unchanged
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# ART 采集验收

本流程把离线回归、指定 ART 的自动采集检查和人工验收分开。自动检查会切换模式并重建 Task，**只在获准独占的隔离测试台上运行**。实际执行记录见 [NOW](../current/NOW.md)。程序、驱动或接线发生变更时，用新的运行编号记录结果。

| 步骤 | 会访问 ART | 通过条件 |
| --- | --- | --- |
| 离线回归 | 否 | 替身驱动、Web/应用、命令与错误路径用例通过，进程无残留运行线程（不再包含 Qt） |
| 配置预检 | 否 | 输出 `mode=plan`，操作者核对设备、通道、触发、量程和两种模式 |
| 自动采集 | 是 | 指定设备完成三段采集，命令、帧和退出符合预期，产生完整的 JSONL |
| 报告复核 | 否 | `--verify` 返回 0，核对同一 `run_id` 下的自动证据 |
| 人工验收 | 按批准项目 | 完成实物、参考信号、触发、故障恢复、输出许可和资源复核，写明未执行项和结论 |

## 1. 离线准备

在仓库根目录的 PowerShell 中使用[项目环境](ENVIRONMENT.md)。开发修改优先按[功能分类](REGRESSION_TESTS.md)定向验证。下列完整回归仅在用户已明确授权本次验收的全量验证后执行；先说明其用于覆盖验收入口与运行时组合的风险、执行范围及预计耗时。端到端已包含在全量中，独立运行只用于隔离复核。

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --e2e
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --full
```

[离线入口](../../scripts/run_offline_tests.py)使用独立 pytest 临时目录、asyncio 调试和 Python 审计钩子（不再设置离屏 Qt）。测试采用临时配置、模拟器或[厂商 Task 替身](../../tests/e2e/conftest.py)。允许本机回环测试，拒绝加载实际 artdaq 和非回环套接字操作。这些约束只覆盖当前测试进程中受检查的 Python 接口。不要把离线用例产生的临时报告当作实机证据。

1. 记录代码版本、工作树差异、解释器、驱动和 DLL 版本。按设备标签与厂商工具核实型号、序列号和系统设备名。使用实际资料确认允许的接线、端接、量程、触发来源和工况，不采用代码中的默认设备名或静态设备信息作为实物确认。
2. 确认该设备允许停止、重建、驱动重试及可能的复位。关闭同设备的浏览器/GUI、诊断和采集程序，隔离作用于实验装置的反馈链路。事先写下每个待验通道的参考波形、预期均值、峰峰值、容差和触发条件。缺少现场条件时停在预检步骤。
3. 准备专用 JSON：复制 `config/default_config.json`（或经现行 Vue 服务保存后复制临时用户草稿）到证据目录，按批准工况编辑其中 `device` 段；保留操作员原配置，不要把测试配置写回现场用户配置（默认 `config/config.json`）。文件内 `device.params` 提供设备名、AI 范围、端接、读取超时及触发参数，`device.config` 提供采样率、启用通道、每帧点数、模式和各通道量程；时间长度最终以 `record_length / sample_rate` 为准。请确认文件内的实际数值，不要通过验收脚本隐含自动应用草稿。
4. 将专用 JSON 放在已有且可写的证据目录。工具只使用 `device` 段，忽略保存的反馈、显示和测量配置。不要把原始用户配置、令牌、私钥或未经审核的日志放进仓库。

## 2. 预检与信号准备

```powershell
$scopeConfig = (Resolve-Path -LiteralPath (Read-Host '输入专用 JSON 完整路径')).Path
$scopeConfigHash = (Get-FileHash -LiteralPath $scopeConfig -Algorithm SHA256).Hash
& .\.venv\Scripts\python.exe -X utf8 -m scripts.art_acceptance --config $scopeConfig --frames 3 --timeout 30
if ($LASTEXITCODE -ne 0) { throw '预检失败，请检查配置' }
```

- 核对 `device.params`、`device.config`、`modes` 和各段 `silence_timeout_s`。工具先验证两个模式。连续模式要求指定的触发源位于所选 AI 范围内。两个模式均保持设备和其他参数不变。
- 连续模式下，硬件启动触发和后续软件触发帧化要分别满足。关闭硬件触发后，软件仍在首个采集通道寻找指定斜率和电平的边沿。有限模式每帧重新武装，启用硬件触发时需提供重复触发。整个过程都要有足够的有效信号，包含通讯测试和最后一次拒绝后的新帧。
- `--frames` 至少为 2，默认每段核对 3 帧。`--timeout` 默认 30 秒，限制各个等待步骤，另用于设备线程退出等待。它不改变驱动的 `read_timeout`、通讯测试的新帧等待期或静默断流时限，也无法强制终止阻塞的原生调用。按信号间隔和帧时长选择时间预算，改变后重新预检。

## 3. 在隔离测试台上采集

**只有下列命令中的 `--hardware` 会打开指定 ART。** 操作者确认预检结果与实物一致后单独执行。工具不启动网络服务、目标探测、反馈 worker 或发送器。首次打开即使用指定设备，启动和重配都禁止模拟回退，首次失败仅允许一次自动重连；工具仍把恢复或故障状态判为验收失败。

```powershell
if ((Get-FileHash -LiteralPath $scopeConfig -Algorithm SHA256).Hash -ne $scopeConfigHash) {
    throw '配置已经改变，请重新预检'
}
$scopeReport = Join-Path (Split-Path -Parent $scopeConfig) ('art-' + [guid]::NewGuid().ToString('N') + '.jsonl')
& .\.venv\Scripts\python.exe -X utf8 -m scripts.art_acceptance --config $scopeConfig --frames 3 --timeout 30 --hardware --output $scopeReport
$scopeExit = $LASTEXITCODE
Write-Output "exit=$scopeExit report=$scopeReport"
```

[采集工具](../../scripts/art_acceptance.py)独占新建文件，已有文件不会被覆盖。每行独立写入并刷新，保留失败和中断前的记录。遇到设备身份不符、异常状态或信号偏离批准工况时中止，按现场流程确认 Task 释放并保留现场信息。不要连续重复启动，也不要通过拔线或破坏生产配置来制造故障。

1. 通过 `MeasurementControl` 应用每个启用通道的整帧 Mean 和 Vpp 规格。标签按物理通道命名，例如采集 `ai2:3` 时，帧第 0 行对应 `ai2.mean` 和 `ai2.vpp`。
2. 启动初始模式，再切换到另一模式，最后回到初始模式。`healthy` 的配置版本应依次为 0、1、2，设备代次递增。每次重配须收到对应请求的 `applied`，再核对新代次的原始帧和测量结果。`restored` 即使恢复健康也判本轮失败。
3. 每段核对来源、形状、采样率字段、代次、递增帧号、时效、测量版本及所有通道读数的有限性。按代次、序号和采集时间配对原始帧与测量。队列允许淘汰中间帧。每段还要通过一次通讯测试，收到同会话新帧并保持状态不变。
4. 最后经同一控制入口提交一次 `sample_rate=0`，预期在软件校验时得到 `invalid`，保持当前会话并收到新的有效帧。这个步骤覆盖参数拒绝。真正的重建失败、回滚、断流和恢复需分别记录。
5. 正常或异常结束都进入关闭流程。检查 `cleanup.stopped=true`、`state=stopped`、`threads=[]`。出现模拟、恢复中、静默断流、故障、超时、检查到无效帧、进度监控异常退出或资源回收失败，均不可判为自动通过。

## 4. 离线复核与故障定位

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.art_acceptance --verify $scopeReport
if ($LASTEXITCODE -ne 0) { throw '报告未通过完整性检查' }
Get-FileHash -LiteralPath $scopeReport -Algorithm SHA256
```

`--verify` 只读取文件，不能与 `--hardware`、`--output`、`--frames` 或 `--timeout` 合用。它按原报告的帧数计划核对运行编号、设备状态序列、配置版本、请求与回执、样本帧、各通道测量字段、停止前状态及清理统计。输出的 `samples` 按三段采集和拒绝后的新帧排列，含配置版本、代次、帧号及各通道读数。最后一项标有 `after_rejection=true`。报告未签名，复核不鉴别报告来源，也无法证明板卡身份、实际采样率、精度或物理输出。将原文件和交接时计算的摘要一起保存。

| 退出码 | 含义和处理 |
| --- | --- |
| 0 | 结合运行方式判读。预检只产生 `mode=plan`。采集须有 `result.outcome=automated_pass`。报告复核返回 `mode=verified`。三者都保留 `manual_acceptance=pending` |
| 1 | 自动检查失败或复核未通过。检查原始记录和错误信息 |
| 2 | 参数、配置或证据文件创建和写入错误。运行中写入失败也可能返回 2，需确认设备状态 |
| 130 | 采集过程中收到中断。保留现有文件并确认现场设备已释放 |

缺少最终 `result`、报告截断、运行编号混杂、非零采集退出码或复核失败都不能确认通过。不要拼接或手工补写记录。重试使用新文件，并引用上次失败的运行编号。

| 记录 | 重点核对 |
| --- | --- |
| `start` | UTC、`run_id`、设备配置、模式顺序、帧目标、超时、Python、系统、Git 基线及执行工作树的源码摘要。摘要覆盖验收脚本和仓库内 `scope`、`artdaq` 的 Python 源文件，驱动 DLL 另记 |
| `device.status` | 实际状态序列、`generation`、`config_revision`、`active`。`observed_s` 为本次运行中观察到状态的相对时间，可能早于写入时刻 |
| `measurement.result`、`config.change`、`config.result` | 测量版本。设备请求按 `change_id` 和 `request_id` 配对，正常顺序为 `test_passed → applied → test_passed → applied → test_passed → invalid` |
| `frame`、`frames_checked` | 该代次首个原始帧头、首个配对样本、各通道读数、处理延迟、通过帧数和末帧号。`acquired_at` 是进程内单调时钟。文件不存原始波形，不能据此复算全部样本 |
| `before_stop`、`cleanup`、`result` | 停止前步骤和进度快照、清理结果及自动结论。停止前快照在资源回收后写入，按 `observed_s` 判读顺序 |

超时时检查 `before_stop.device`。持续 `samples` 且无帧时核对软件触发条件。`waiting_trigger` 表示有限模式在等待 DONE，长时间无外部触发与硬件未上报 DONE 仍需现场区分。进度超过静默时限时检查 `stalled`、`progress_age_s` 和 `frame_age_s`。具体计算见[架构](../project/ARCHITECTURE.md#采集静默断流保护)。

## 5. 人工验收与交接

额外 Web/浏览器验收需单独安排；当前 Vue 页面覆盖设备 apply/test/retry 与故障提示、完整测量/Ratio/窗口/趋势/平台告警、反馈编辑与配置恢复，但 ART 实操仍以本页批准流程为准。`scope.main` 启动不自动应用设备配置、不打开 ART，只有显式 apply 才尝试 ART；产品入口默认启动恢复配置中的 `measurements` 与 `feedback_workers`（不打开设备、不等待帧）。`--no-rpyc` 只关闭入站服务，不解除对 RPyC 包的导入依赖。启动/显式恢复的带真实目标 worker 保持暂停，需经人工 `resume` 确认与核心健康/时效/版本/输出许可后才会写入。人工验收前先核对默认设备、用户配置和项目配置文件，确保测试环境没有未批准的输出或网络目标；禁止与命令行采集同时占用设备。

| 项目 | 通过所需人工证据 |
| --- | --- |
| 身份和信号 | 实物序列号、通道顺序和参考仪器记录一致。分别比较三段的均值、峰峰值、触发对齐和实际采样时序，按事先确定的容差判定。`active` 和帧上的采样率来自提交配置 |
| 触发等待 | 连续模式仍有样本且无软件边沿、有限模式正常等外部触发时，观察无误报，恢复触发后出现有效帧。记录等待时长、帧长、读取超时及状态时间 |
| 故障与恢复 | 仅用获准工况或测试夹具。记录命令号、状态时间、版本、旧值清除和恢复首帧。`restored` 保留旧配置版本且等待新恢复会话有效帧，恢复失败保留 error / requires_attention；不产生 fallback。静默故障和恢复应各自换代。无条件验证的项目标为未测 |
| 输出许可 | 在独立批准的反馈测试中，记录输出端时间线。重配、停摆、模拟、断流和退出时不能出现新的写入。恢复后须经人工确认并收到放行后的新有效帧。记录已发出、尚在途的调用 |
| 资源释放 | 完全退出后使用厂商工具核对 Task 已释放，或在获准条件下独立重开并关闭同设备。记录诊断和复查结果。仅观察 Python 线程结束不足以确认驱动已释放 |

### 现场记录模板

```text
日期、操作员、复核人、测试台、获准项目
代码基线、工作树摘要、Python、系统、驱动/DLL、固件
实物型号、序列号、系统设备名、AI 顺序、接线、端接、量程
参考源与仪器、触发、预期读数、容差、帧长、读取/静默时限
配置摘要、命令参数、run_id、原始 JSONL 位置和摘要、两次退出码
每段的模式、配置版本、代次、首帧号、有效帧数、实测读数与偏差
等待、故障、回滚、断流、恢复时刻和命令号、输出端记录
手动放行和放行后首帧、Task 释放或独立重开证据
逐项结果（通过 / 失败 / 未测 / 不适用及理由）、异常与重试关联
采集结论、独立反馈结论、复核签字
```

原始证据留在受控位置。项目内的日期记录按[文档治理](../governance/DOCUMENT_METADATA.md)放入 `doc/status/` 并建立索引，当前验证边界更新到 [NOW](../current/NOW.md)，未完成项只维护在[活跃待办](../status/ACTIVE_TODO.md)。
