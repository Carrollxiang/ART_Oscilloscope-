---
kind: procedure
status: active
scope: operations.feedback-rpyc
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue second-stage service; RPyC listener retained alongside Web feedback editing and startup/configured restore
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 远程修改反馈测量设定值

**第二阶段说明（2026-12-23）**：RPyC 服务仍默认开启并保留下列协议/安全/回执语义；Web 反馈编辑与启动/显式配置恢复已通过同一共享 `FeedbackControl` 提供，`list_feedback_workers()` 可看到经 Web/恢复创建的 worker。`scope.main` 启动默认只恢复配置中的测量与 `feedback_workers`（不应用设备、不等待帧）；由启动/显式恢复或目标更新得到的带真实目标 worker 保持暂停，无目标任务可在模拟采集下运行；健康 ART 上经控制面直接新增的真实目标按核心既有 `add_worker` 规则可运行。真实输出仍需核心许可，恢复/目标更新后的真实任务需本地操作员人工放行，RPyC 设定值写入不会解锁。`--no-rpyc` 只关闭监听，`rpyc` 已是核心依赖（服务装配导入反馈模块，不能据此认为无需安装）。

## 从旧客户端迁移

默认在 `127.0.0.1:18864` 提供本机只读查询。旧版两参数写入请求会收到失败回执。跨主机客户端还须迁移到双向 TLS。服务不会远程恢复、创建或删除任务，也不会保存文件；创建/恢复任务走 Web 反馈界面或配置恢复入口（均经 `FeedbackControl`）。业务语义见 [反馈规范](../specs/FEEDBACK_SPEC.md)，验证边界见 [NOW](../current/NOW.md)。

1. 用 `list_feedback_workers()` 核对 worker ID、测量项、当前状态和设定值。`scope.main` 启动默认会恢复配置中的测量与反馈任务，`ScopeApplication` 构造默认不恢复；恢复进行中列表可能为空或旧结果，以实际查询与 `state.restore` 终态为准，不依赖固定延时。只有确认目标任务存在且测量版本匹配后再操作。需要创建/恢复任务时使用 Web 反馈界面、配置恢复或受控测试入口，不要用 RPyC 直接写入内部状态。
2. 按实验实际范围配置允许写入的 worker。授权按 **worker ID** 匹配，复用编号、换目标或更换测量项前要重新核对授权。设定值单位随测量项，例如电压为 V，比值无量纲。上下限均包含在内。
3. 服务端和写入客户端分别通过受控环境注入相同的 `SCOPE_RPYC_WRITE_TOKEN`。使用密码管理器生成的随机令牌，至少 32 个无空格的可打印 ASCII 字符。令牌不放在命令参数、配置 JSON、仓库或日志中。轮换时重启服务并同步更新写入客户端。
4. 将客户端调用改成 `set_feedback_setpoint(worker_id, value, token)`。读取回执和当前状态。恢复的真实任务需本地操作员核对后手动恢复，写入不会启用输出。

## 服务端启动

以下示例均在仓库根目录执行。`--mock` 仍提供入站服务和测量显示，禁止真实反馈输出。`--no-rpyc` 可关闭入站服务（不会改变默认安装包含 rpyc 的事实）。

```powershell
# 缺省本机只读。示例使用模拟采集。
& .\.venv\Scripts\python.exe -m scope.main --mock
```

以下范围仅演示格式，不能直接当作实验限值。令牌或范围未配置、格式错误时写入关闭。修改环境变量后需重启进程。

```powershell
# 使用已注入的 SCOPE_RPYC_WRITE_TOKEN
$env:SCOPE_RPYC_SETPOINT_LIMITS = '{"w0":[1.45,1.65],"w2":[0.8,1.1]}'
& .\.venv\Scripts\python.exe -m scope.main --mock
```

## 跨主机连接

非回环监听要求服务端证书、私钥和用于验证客户端的 CA 文件全部可用。本机提供这些参数时也启用双向 TLS。使用受信任的实验网络，为读客户端分发独立客户端证书，仅向写客户端额外提供令牌。不要将服务公开到互联网。服务端私钥需可由运行账户非交互加载，限制文件访问权限。证书 SAN 应包含客户端连接时使用的 IP 或主机名。

```powershell
$env:SCOPE_RPYC_CERT = 'C:\certs\scope-server.pem'
$env:SCOPE_RPYC_KEY = 'C:\certs\scope-server.key'
$env:SCOPE_RPYC_CLIENT_CA = 'C:\certs\client-ca.pem'
& .\.venv\Scripts\python.exe -m scope.main --mock --rpyc-host 192.168.1.100 --rpyc-port 18864
```

缺少证书、证书无法加载或端口绑定失败时，入站服务拒绝启动，日志报告原因，本地采集仍可运行。客户端证书不受信任时连接失败。不得回退到明文。安全部署建议可参考 [RPyC 安全指南](https://rpyc.readthedocs.io/en/latest/docs/security.html)。以上配置只影响入站服务，设备 sender 仍使用各自的协议。

## Python 客户端

本机未启用 TLS 时用 `rpyc.connect("127.0.0.1", 18864, config={"sync_request_timeout": 5})`。以下跨主机示例使用标准库验证服务端证书与主机名，按现场替换地址和证书路径。示例中的写入只应在核对授权范围和实际测量后执行。

```python
import os
import socket
import ssl
import rpyc

host = "192.168.1.100"
ctx = ssl.create_default_context(cafile=r"C:\certs\server-ca.pem")
ctx.load_cert_chain(r"C:\certs\client.pem", r"C:\certs\client.key")
with socket.create_connection((host, 18864), timeout=5) as sock:
    with ctx.wrap_socket(sock, server_hostname=host) as tls:
        with rpyc.connect_stream(rpyc.SocketStream(tls), config={"sync_request_timeout": 5}) as conn:
            reply = conn.root.list_feedback_workers()
            if reply["ok"]:
                for w in reply["workers"]:
                    print(w["worker_id"], w["measurement_key"], w["status"], w["stop_reason"])
            token = os.environ.get("SCOPE_RPYC_WRITE_TOKEN")
            if token:
                reply = conn.root.set_feedback_setpoint("w0", 1.5, token)
                if reply["ok"]:
                    print(reply["request_id"], reply["previous_value"], reply["preset_value"])
                else:
                    print(reply["error"])
                current = conn.root.get_feedback_worker("w0")
                if current["ok"]:
                    print(current["worker"]["preset_value"], current["worker"]["status"])
```

结果字典/列表是独立快照的 RPyC 代理，应在连接仍打开时使用索引读取并提取所需标量。服务禁止公开属性访问和 pickle；不使用 `obtain()` 或对代理调用 `.get()` / `.items()`。连接关闭后保留 Python 标量即可，不继续访问代理。

## 执行规则和结果

- 修改立即切换测量目标，保留该 worker 的 `max_error_ratio`；设定值变化时清空 PID 历史和趋势窗口。
- 大幅改值可能触发相对误差跳帧保护。目标绝对值不超过 `1e-9` 时无法执行该相对保护，依赖它的任务应将零附近排除在允许范围外。
- 保持运行/暂停/停止状态及暂停原因；同值重复设置不清空历史。
- 输出限幅、积分限幅、无效测量暂停、趋势保护仍生效。已发出的旧设备指令可能继续完成。
- 后台 `feedback.status` 由 `ScopeApplication` 锁存并可供 Web state/`GET /api/feedback`/RPyC 查询。运行中的设定值修改与 Web 反馈编辑都不自动保存文件，也不自动写回用户配置；持久化需通过显式操作（配置面板“另存为…”导出文件，或后端 `PUT /api/config`/`SettingsStore`）。
- 多客户端修改按命令实际执行顺序生效，后执行的目标覆盖先执行的目标。

成功结果包含 `ok=true`、`request_id`、`worker_id`、`previous_value`、`preset_value`、`max_error_ratio`、`status`、`changed`。查询结果分别以 `workers` 或 `worker` 携带状态快照；包括目标、测量项、运行状态、保护参数、最近读数与暂停原因。

| error | 含义与处理 |
| --- | --- |
| read_only | 未启用写入，检查服务端令牌和范围配置 |
| unauthorized | 缺少令牌或令牌校验失败 |
| forbidden | 该 worker 未授权 |
| out_of_range | 设定值超出该 worker 允许范围，服务不会自动截断 |
| invalid_value | worker_id 或目标值非法；修改调用拒绝 bool、字符串、NaN、无穷大等 |
| worker_not_found | 重新查询 worker 列表，不使用显示名称代替 ID |
| queue_full | 未能入队，控制消费者不可用时也返回此错误 |
| execution_failed | 运行端应用失败，按 request_id 查看日志 |
| stale_command | 进程内提交了过期编号；正常客户端不管理编号 |
| service_stopping | 服务退出中；也可能因连接关闭收到 RPyC/EOF 异常 |
| timeout | 服务等待超过 3 秒；修改结果含 outcome=unknown，命令仍可能执行 |

超时不表示取消，也不表示物理电压未变化；不要自动重发。重新连接查询当前目标，注意它也可能已被其他客户端修改。成功只确认配置应用，不确认执行器已经动作或测量电压已经稳定。RPyC 不提供切换真实输出许可的手动放行；放行仍由 Web 反馈编辑中的 `resume`（人工确认）与核心健康/时效/版本/输出许可共同决定；无任务时不要据此开始物理闭环实验。
