---
kind: procedure
status: active
scope: operations.feedback-rpyc
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-03"
applies_to: feedback setpoint RPyC service introduced 2026-12-03
source: project-maintained
---

# 远程修改反馈测量设定值

示波器进程默认监听 `0.0.0.0:18864`。其他主机连接示波器主机的局域网 IP，不能把 `0.0.0.0` 当作客户端目标地址。该服务没有配置身份认证或 TLS，监听网络范围由启动地址决定。业务语义见 [反馈规范](../specs/FEEDBACK_SPEC.md)，本轮验证范围见 [NOW](../current/NOW.md)。

## 启动

```powershell
# 正常运行：ART 采集，RPyC 默认开启
& .\.venv\Scripts\python.exe -m scope.main

# 指定监听地址和端口
& .\.venv\Scripts\python.exe -m scope.main --rpyc-host 192.168.1.100 --rpyc-port 18864

# 显式关闭入站 RPyC 服务
& .\.venv\Scripts\python.exe -m scope.main --no-rpyc
```

`--mock` 同样默认开启 RPyC；它只替换采集设备，不屏蔽已保存反馈配置的外发网络调用。离线验证使用无目标 worker 和 loopback 地址，具体环境说明见 [运行指南](ENVIRONMENT.md)。

端口绑定失败会在日志输出“反馈 RPyC 服务启动失败”，本地采集仍可运行。监听建立后，启动恢复 worker 仍可能尚未完成；先查询实际列表再按 worker_id 操作。

## Python 客户端

客户端需要安装 `rpyc`。下例中的 IP 和 worker ID 按现场查询结果填写；设定值单位跟随测量项，电压测量为 V。

```python
import rpyc

HOST = "192.168.1.100"  # 示波器主机
PORT = 18864
WORKER_ID = "w1"
SETPOINT = 1.5

with rpyc.connect(HOST, PORT, config={"sync_request_timeout": 5}) as conn:
    reply = conn.root.list_feedback_workers()
    if reply["ok"]:
        for worker in reply["workers"]:
            print(worker["worker_id"], worker["measurement_key"],
                  worker["preset_value"], worker["status"])

    reply = conn.root.set_feedback_setpoint(WORKER_ID, SETPOINT)
    if reply["ok"]:
        print("已应用", reply["previous_value"], "->", reply["preset_value"],
              "状态", reply["status"], "相对误差阈值", reply["max_error_ratio"])
    else:
        print("未确认成功", reply["error"])

    reply = conn.root.get_feedback_worker(WORKER_ID)
    if reply["ok"]:
        worker = reply["worker"]
        print("当前目标", worker["preset_value"], "最近测量", worker["last_value"])
```

结果字典/列表是独立快照的 RPyC 代理，应在连接仍打开时使用索引读取并提取所需标量。服务禁止公开属性访问和 pickle；不使用 `obtain()` 或对代理调用 `.get()` / `.items()`。连接关闭后保留 Python 标量即可，不继续访问代理。

## 执行规则和结果

- 修改立即切换测量目标，并将该 worker 的 `max_error_ratio` 设为 0；设定值变化时清空 PID 历史和趋势窗口。
- 保持运行/暂停/停止状态及暂停原因；同值重复设置不清空历史。
- 输出限幅、积分限幅、无效测量暂停、趋势保护仍生效。已发出的旧设备指令可能继续完成。
- UI 在收到反馈状态后自动刷新；运行中的修改不自动保存文件，使用原有保存配置操作持久化。
- 多客户端修改按命令实际执行顺序生效，后执行的目标覆盖先执行的目标。

成功结果包含 `ok=true`、`request_id`、`worker_id`、`previous_value`、`preset_value`、`max_error_ratio=0`、`status`、`changed`。查询结果分别以 `workers` 或 `worker` 携带状态快照；包括目标、测量项、运行状态、保护参数、最近读数与暂停原因。

| error | 含义与处理 |
| --- | --- |
| invalid_value | worker_id 或目标值非法；修改调用拒绝 bool、字符串、NaN、无穷大等 |
| worker_not_found | 重新查询 worker 列表，不使用显示名称代替 ID |
| queue_full | 未能入队，控制消费者不可用时也返回此错误 |
| execution_failed | 运行端应用失败，按 request_id 查看日志 |
| stale_command | 进程内提交了过期编号；正常客户端不管理编号 |
| service_stopping | 服务退出中；也可能因连接关闭收到 RPyC/EOF 异常 |
| timeout | 服务等待超过 3 秒；修改结果含 outcome=unknown，命令仍可能执行 |

超时不表示取消，也不表示物理电压未变化；不要自动重发。重新连接查询当前目标，注意它也可能已被其他客户端修改。成功只确认配置应用，不确认执行器已经动作或测量电压已经稳定。
