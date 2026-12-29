---
kind: procedure
status: active
scope: integration.atompilot-power-monitor
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-26"
applies_to: PowerMonitor simulator for same-machine AtomPilot integration
source: project-maintained
source_commit: 078ee27d96823562631de64cbff4e8a67c17c223
---

# 给 AtomPilot 的 PowerMonitor 模拟服务对接说明

本工具用于无实机时验证 AtomPilot 的功率设定值读取、写入和错误处理。使用真实 RPyC 连接，底层只保存内存字典；不模拟采样、PID、功率稳定时间或物理输出。只支持同机联调，固定监听 `127.0.0.1`。

实现入口：[scripts/power_monitor_sim.py](../../scripts/power_monitor_sim.py)。详细行为参考：[RPyC 服务指南](RPYC_SERVICES.md#8-atompilot-联调用-powermonitor-模拟服务)。本说明对应实现提交 `078ee27`，分支 `codex/vue`。

## 1. 启动模拟服务

双击仓库根目录的 [start_power_monitor_sim.bat](../../start_power_monitor_sim.bat) 即可启动，默认监听 `127.0.0.1:20010`。脚本自动切换到仓库目录，使用本仓 `.venv`；环境缺失或启动失败会保留窗口显示错误。命令行也可运行 `start_power_monitor_sim.bat --mode write-timeout`，或追加 `--port` 覆盖默认端口。

在 ART_Oscilloscope- 仓库根目录，使用已有项目环境：

```powershell
Set-Location C:\ArrayController3\services\ART_Oscilloscope-
& .\.venv\Scripts\python.exe -X utf8 -m scripts.power_monitor_sim --port 20010
```

看到 `PowerMonitor simulator 127.0.0.1:20010 mode=normal` 后即可连接。保持终端开启，`Ctrl+C` 退出；不要启动 `start.bat` 或实机服务。端口占用时可另选端口，也可用 `--port 0` 自动分配，以启动输出为准。没有后台守护或额外配置文件。

每次启动的初值：

| worker | 测量标识 | 设定值 |
| --- | --- | --- |
| `w10` | `power_420` | `1.25` |
| `w11` | `power_1013` | `1.28` |

多连接共享状态，断开客户端不重置，重启服务会重置。两个 worker 的设定值都限制在 `[0.0, 5.0]`；这是模拟场景限制，不能据此推断实机通用接口的取值范围或单位。

## 2. AtomPilot 接入示例

在能导入 `atompilot.adapters` 且已安装 `rpyc` 的 AtomPilot Python 环境执行。当前 AtomPilot 使用固定逻辑地址 `192.168.1.20:18864`，通过已有连接器注入映射到本地模拟端口即可。下面的连接器拒绝其它地址，不会回退到实机。

```python
import rpyc
from atompilot.adapters import ControlAdapters, ControlBindings

SIM_PORT = 20010  # 与模拟服务启动输出一致

def connect_sim(host, port, *, config):
    if (host, port) != ("192.168.1.20", 18864):
        raise ValueError("此连接器仅供 PowerMonitor 联调")
    return rpyc.connect("127.0.0.1", SIM_PORT, config=config)

adapters = ControlAdapters(connect_sim)
print(adapters.read_feedback_setpoint("w10"))  # 全新服务为 1.25

bindings = ControlBindings(devices={
    "420_slow_feedback": ("127.0.0.1", SIM_PORT, 0, 0, "w10"),
    "1013_AOM": ("127.0.0.1", SIM_PORT, 0, 0, "w11"),
})
plan = bindings.prepare({
    "rf_switch": 1,
    "feedback_overrides": [
        {"device": "420_slow_feedback", "setpoint": 2.225},
        {"device": "1013_AOM", "setpoint": 1.5},
    ],
}, domains={"feedback"})  # 只准备反馈，不调用 DDS、WindFreak 或 RWG

steps = adapters.apply_rf(plan)
assert adapters.read_feedback_setpoint("w10") == 2.225
assert adapters.read_feedback_setpoint("w11") == 1.5
assert steps[1].reply["changed"] is True  # 全新服务上的首次写入
assert steps[1].reply["previous_value"] == 1.25

repeated = adapters.apply_rf(plan)
assert repeated[1].reply["changed"] is False
assert repeated[3].reply["changed"] is False
print("PowerMonitor 联调通过")
```

地址表中第三、四项的 `0` 仅为本示例构造反馈计划的占位值；反馈调用通过逻辑 PowerMonitor 地址和第五项 worker 标识完成。本示例不建立 DDS 连接。切勿使用会对其它地址直接回退 `rpyc.connect(host, port)` 的联调连接器。

## 3. 提供的两个方法

客户端以 `allow_pickle=False` 连接。回执是标准字典，经 RPyC 可能表现为远端代理；在连接内用下标复制字段，不依赖 `.get()`，不在连接关闭后保留代理。AtomPilot 现有适配器已处理这些事项。

`get_feedback_worker("w10")` 返回：

```python
{"ok": True, "worker": {
    "worker_id": "w10", "measurement_key": "power_420", "preset_value": 1.25,
}}
```

`set_feedback_setpoint("w10", 2.225)` 在全新服务上返回：

```python
{
    "ok": True,
    "request_id": "<本次请求的唯一编号>",
    "worker_id": "w10",
    "previous_value": 1.25,
    "preset_value": 2.225,
    "max_error_ratio": 0.002,
    "status": "paused",
    "changed": True,
}
```

`status` 固定为 `paused`，`max_error_ratio` 固定为 `0.002`；它们仅满足回执格式，不表示功率已稳定、执行了误差保护或存在实际输出。不存在的 worker 返回 `{"ok": False, "error": "worker_not_found"}`。空/非字符串 worker、非 int/float 值（含 bool）、NaN、无穷、溢出或范围外值返回 `invalid_value`，状态不变。没有列表、CRUD、恢复、人工 resume 或输出控制接口。

## 4. 故障联调

停止当前模拟服务后，用相同端口加 `--mode` 重启。每种模式持续作用于所有匹配请求，不需要配置调用次数。

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.power_monitor_sim --port 20010 --mode write-timeout
```

| mode | 触发方式 | 服务行为与 AtomPilot 预期 |
| --- | --- | --- |
| `normal` | 读取、写入 | 正常读写；同值写入 `changed=False` |
| `read-offline` | 读取已知 worker，或 `apply_rf` 的写前读取 | 返回 `device_offline`；适配器抛出 `ControlError`，不进入后续写入 |
| `write-timeout` | 合法写入 | 立即返回 `ok=False/error=timeout/outcome=unknown/request_id/worker_id`；适配器抛出含未知结果和请求编号的 `ControlError`，不继续下一个 worker |
| `mismatch-worker` | 合法写入 | 实际内存更新，但回执 worker 为错误编号；适配器拒绝回执并抛出 `ControlError` |
| `mismatch-value` | 合法写入 | 实际内存更新，但回执 preset_value 不匹配；适配器拒绝回执并抛出 `ControlError` |

错误可通过 `from atompilot.adapters import ControlError` 后用 `try/except ControlError` 捕获，`exc.steps` 保留已完成及失败步骤。异常后不自动重发或回滚已完成写入。`write-timeout` 在本工具内部不更新状态，也不等待；它验证的是服务端超时回执路径，不能代表真实网络超时或实机命令未执行。

最小验收顺序：全新 `normal` 服务运行上面的正常示例；分别重启四种故障模式，调用 `adapters.apply_rf(plan)`，确认都抛出 `ControlError`，超时诊断含 `outcome=unknown` 和请求编号；再用 `normal` 模式直接写入 `-1`、`6` 或 NaN，确认 `invalid_value` 且原值保留。范围外值可能在 AtomPilot 计划准备阶段被拒，检查服务拒绝路径时可直接调用 RPyC 方法。

## 5. 验证范围与排查

本工具已与本机 AtomPilot 真实适配器完成回环联调；具体版本、输入与验证结果统一见 [NOW](../current/NOW.md#2026-12-26-atompilot-联调用精简-powermonitor-替身工作树)。这不构成实机功率稳定性、现场服务版本或跨机器访问验收。

- 连接被拒绝：检查终端是否仍在运行、端口是否与启动输出一致。
- 连到了 `192.168.1.20`：实际执行入口没有使用注入的 `connect_sim`；停止该调用并检查装配。
- 重复运行示例时首次 `changed=True` 断言失败：服务还保留上次状态，重启为全新初值后重试。
- 无法导入 `atompilot`：在 AtomPilot 环境执行，按其项目方式安装或配置 `src` 搜索路径；不需要在示波器运行时引入 AtomPilot 依赖。
- 只需排查连接：用 `rpyc.connect("127.0.0.1", 20010, config={"allow_pickle": False})`，连接内读取 `conn.root.get_feedback_worker("w10")["worker"]["preset_value"]`。
