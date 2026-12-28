---
kind: reference
status: active
scope: io.rpyc-services
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-25"
applies_to: "codex/vue 第二阶段服务：入站反馈 RPyC 服务端（明文、无令牌）、出站设备 RPyC 客户端与连通性诊断脚本"
source: project-maintained
source_commit: b3597c93d86865ede75603a00a75864f1366421c
---

# RPyC 出入站服务

本文是本仓库内 RPyC 相关实现的参考：**入站**（本仓监听、被外部读取/写入）+ **出站**（本仓作为客户端连接设备 RPyC 服务）+ 连通性诊断脚本。三者是三条独立链路，不要相互推断。

- 入站操作步骤与 Python 客户端示例：[远程反馈控制指南](FEEDBACK_RPYC.md)。
- 反馈行为、许可、PID 与持久化的规范：[反馈规范](../specs/FEEDBACK_SPEC.md)（§RPyC 测量设定值控制、§连接池与持久化）。
- 组件与线程分工：[架构](../project/ARCHITECTURE.md)；启动参数与依赖：[环境与运行指南](ENVIRONMENT.md)。
- 规范与代码冲突时，以代码和可执行测试核对实际行为，不按日期猜测。

**2026-12-25 变更**：入站服务的双向 TLS、写令牌（`SCOPE_RPYC_WRITE_TOKEN`）与逐 worker 范围（`SCOPE_RPYC_SETPOINT_LIMITS`）已全部移除。服务默认仍监听回环地址，`--rpyc-host` 可把**明文、无认证**的服务开放到局域网；任何能连上端口的客户端都能读写。只应在可信实验网络使用，不要暴露到互联网。

## 1. 角色与默认端口

| 方向 | 角色 | 实现 | 默认地址 | 谁发起 |
| --- | --- | --- | --- | --- |
| 入站 | 反馈设定值服务端 | `FeedbackRpycServer`（[feedback_rpyc_server.py](../../scope/io/feedback_rpyc_server.py)） | 代码默认 `127.0.0.1:18864`；`start.bat` 默认 `0.0.0.0:18864` | 外部客户端连本仓 |
| 出站 | 设备发送器客户端 | `Ad9910Sender` / `DACSender` / `RtmqSender` + `RpycConnectionPool`（[rpyc_pool.py](../../scope/io/rpyc_pool.py)） | 对端 `3251` / `18863` / `18861` | 本仓反馈 worker 连设备 |
| 诊断 | 独立脚本 | [scripts/rpyc_test.py](../../scripts/rpyc_test.py) | 命令行指定 | 人工执行 |

`--no-rpyc` 只关闭**入站**监听，不影响出站发送器；出站发送器只在带真实目标的 `FeedbackWorker` 启动时由 worker 创建（保持暂停等待人工放行的恢复任务不创建 sender），与入站完全无关（[反馈规范](../specs/FEEDBACK_SPEC.md)）。

## 2. 入站服务端

### 2.1 装配与线程模型

- `ScopeApplication` 创建 `FeedbackRpycServer(control, manager, loop, host, port, timeout=3.0)`，`rpyc_enabled=False`（`--no-rpyc`）时不创建；地址与端口来自 `--rpyc-host` / `--rpyc-port`。
- 服务使用 `rpyc.ThreadedServer`，`auto_register=False`（不启用网络发现）；accept 循环在 daemon 线程 `feedback-rpyc` 上，逐连接处理线程由 `ThreadedServer` 负责。
- 先完成监听（`_listen()`）再启动 accept 线程，避免启动/停止竞争把已关闭的服务重新打开；端口绑定失败只记录错误并返回失败，本地采集与 Web 继续运行。
- **查询**：`manager.feedback_worker_snapshot()` 必须只在运行线程调用，因此查询通过 `run_coroutine_threadsafe` 切到 asyncio loop 生成**独立数据快照**（不返回运行对象），网络线程阻塞等待不超过 3 秒。只读查询超时会 `future.cancel()`。
- **写入**：`FeedbackControl.submit("set_setpoint", worker_id, setpoint=value)` → EventBus `feedback.worker.command` → `FeedbackCommandWorker` → `FeedbackManager`。网络线程只等待 command completion（3 秒）；超时**不取消**命令、不自动重试，已入队命令仍可能执行。
- 线程不参与采集/测量/Web 请求循环；`RUNTIME_THREADS` 审计包含 `feedback-rpyc`，退出时 `stop()` 置停止标记、`_control.close()`、关闭监听并 `join(timeout=1.0)`。停止期间与 loop 未运行时返回 `service_stopping`。

### 2.2 exposed 方法（全部）

只开放以下三个方法（`rpyc.Service` 的 `exposed_*`），没有远程创建/删除/恢复任务、修改保护参数、保存文件或切换输出许可的接口。

| 调用 | 参数 | 成功返回 | 失败返回 |
| --- | --- | --- | --- |
| `list_feedback_workers()` | 无 | `{"ok": True, "workers": [...]}` | `{"ok": False, "error": "service_stopping"}` / `timeout` |
| `get_feedback_worker(worker_id)` | 非空 `str` | `{"ok": True, "worker": {...}}` | `invalid_value`（非 `str`、空串、显式 `None`）/ `worker_not_found` / `service_stopping` / `timeout` |
| `set_feedback_setpoint(worker_id, value)` | 见 §2.3 | `{"ok": True, "request_id", "worker_id", "previous_value", "preset_value", "max_error_ratio", "status", "changed"}` | `{"ok": False, "error": <code>}`；超时另含 `outcome="unknown"`、`request_id`、`worker_id` |

`workers` / `worker` 是 `feedback.status` 同一投影（`FeedbackWorkerStatus`，见 [feedback_status.py](../../scope/runtime/feedback_status.py)），包含 `worker_id`、`status`、`measurement_key`、`preset_value`、`deadband`、`kp/ki/kd`、`output_limit`、`i_limit`、`window_size`、`max_error_ratio`、`trend_window`、`last_value`、`last_error`、`errors_std`、`errors_count`、`frames_processed`、`frames_skipped`、`frames_coalesced`、`chain_type`、`target_info`、`sender_error`、`stop_reason`、`pid_revision`。这是只读投影；权威状态仍在 `ScopeApplication`，权威字段名以该 dataclass 为准。

外部客户端常把反馈表解析/校验（例如返回 `{device, worker, setpoint}` 的 `build_feedback_info`）与写入分开：解析函数本身不发起 RPyC 调用，还需调用方逐条 `set_feedback_setpoint(worker, setpoint)`；空表不等于清空，服务端也没有清空接口。示例与检查清单见 [远程反馈控制指南](FEEDBACK_RPYC.md)。

### 2.3 写入校验顺序

`set_feedback_setpoint` 按下列顺序逐项短路，**前一项失败即返回**。已无令牌与范围校验：

1. 服务停止中或 asyncio loop 未运行 → `service_stopping`
2. `worker_id` 不是非空 `str`，或 `value` 的 `type` 不是 `int`/`float`（`bool` 被拒）→ `invalid_value`
3. `normalize_setpoint` 拒绝 NaN、无穷或溢出值 → `invalid_value`
4. 通过后提交控制面，结果可能为 `queue_full`、`stale_command`、`execution_failed`、`worker_not_found`；等待超过 3 秒 → `timeout` + `outcome="unknown"`

### 2.4 暴露范围与监听

- 已无 TLS、写令牌与 worker 范围。代码默认监听 `127.0.0.1:18864`；仓库根 `start.bat` 默认传 `--rpyc-host 0.0.0.0 --rpyc-port 18864`，即用它启动时对局域网以**明文**监听；手工 `python -m scope.main` 仍只监听本机，需要时自行加 `--rpyc-host 0.0.0.0`（或任意非回环地址）、`--rpyc-port` 换端口。`start.bat` 后再传同名参数可覆盖默认。`localhost` 归一化为 `127.0.0.1`。
- 任何能连到端口的客户端都能读写。只应绑定受信任的实验网络，不要暴露到互联网；需要限制来源时在主机防火墙/交换机上做，而不是依赖服务自身。
- 写入仍只切换运行态目标（保留 `max_error_ratio`，清空 PID 历史与趋势窗口），保持运行/暂停状态与暂停原因；不授予输出许可、不写配置文件。输出放行仍由 Web 反馈编辑的人工 `resume` 与核心健康/时效/版本/许可共同决定。
- 核心保护仍生效：`output_limit`、`i_limit`、`max_error_ratio` 误差保护、无效测量暂停、趋势保护。外部写入不能改写这些阈值。

### 2.5 命令行参数

| 参数 | 作用 | 说明 |
| --- | --- | --- |
| `--rpyc-host` | 入站监听地址，代码默认 `127.0.0.1`（`start.bat` 默认传 `0.0.0.0`） | 非回环地址为明文开放，无需证书；同名参数后出现者生效 |
| `--rpyc-port` | 入站监听端口，默认 `18864` | 绑定失败 → ERROR 日志，服务继续运行 |
| `--no-rpyc` | 关闭入站监听 | `rpyc` 仍是核心依赖（装配时导入反馈模块），不能据此认为无需安装 |

服务不再读取任何 `SCOPE_RPYC_*` 环境变量；修改监听参数后需重启进程才生效。

### 2.6 协议面限制

服务端 `protocol_config` 固定为：`allow_public_attrs=False`、`allow_all_attrs=False`、`allow_pickle=False`、`allow_setattr=False`、`allow_delattr=False`、`include_local_traceback=False`、`import_custom_exceptions=False`。

客户端因此只能调用 `exposed_*` 方法；返回的字典/列表是独立快照的 RPyC 代理，应在连接打开时按索引取值并提取标量，不要 `obtain()`、不要对代理调用 `.get()` / `.items()`；连接关闭后不要再访问代理（详见 [远程反馈控制指南](FEEDBACK_RPYC.md)）。

### 2.7 并发、超时与退出

- 多个写客户端按命令**实际执行顺序**生效，后执行的目标覆盖先执行的目标；需要审计时按 `peer` 与 `request_id` 查日志。
- 写超时（> 3 秒）返回 `outcome="unknown"`：**不表示取消，也不表示物理输出未变**；不要自动重发，应重连查询当前目标（也可能已被其他客户端修改）。
- 成功只确认配置应用，不确认执行器已动作或物理量已稳定。
- 服务退出中返回 `service_stopping`；连接被关闭时客户端也可能直接收到 RPyC/EOF 异常。`ScopeApplication.stop()` 先关闭设备/测量/反馈命令入口并完成排队回执，第 3 步停止 RPyC 服务（`FeedbackRpycServer.stop()` 内部 `feedback_control.close()`），之后才停止异步消费者与事件循环（见 [架构](../project/ARCHITECTURE.md)）。

### 2.8 错误码速查

产生位置：`server` = 入站校验/等待；`control` / `worker` = 共享 `FeedbackControl` 与 `FeedbackCommandWorker`（Web 反馈编辑走同一控制面，因此这些码在两个入口语义相同）。

| error | 产生位置 | 含义 | 处理 |
| --- | --- | --- | --- |
| `invalid_value` | server | `worker_id` 或目标值非法（含 `bool`、字符串、NaN、无穷） | 改用合法 `worker_id` 与数值 |
| `worker_not_found` | server / worker | 指定 worker 不存在 | 重新查询列表，不用显示名代替 ID |
| `service_stopping` | server / control | 服务退出中或控制入口已关闭 | 重启服务，待就绪后重连 |
| `timeout` | server | 等待超过 3 秒；写操作含 `outcome=unknown` | 重连查询当前状态，不自动重发 |
| `queue_full` | control | 命令未入队（控制消费者不可用时同样返回） | 稍后重试并检查服务日志 |
| `stale_command` | worker | 进程内提交了过期编号（正常客户端不管理编号） | 由控制面重试；客户端重新提交请求 |
| `execution_failed` | worker | 运行端应用失败 | 按 `request_id` 查日志 |

### 2.9 审计日志

全部经 Python `logging`（`scope.main._configure_logging()` 统一输出到进程标准输出），logger 为 `scope.io.feedback_rpyc_server`，**不单独落盘**：

| 级别 | 内容 | 触发点 |
| --- | --- | --- |
| INFO | `反馈 RPyC 服务已开启: host:port (明文，写入不校验令牌)` | 监听成功 |
| ERROR | `反馈 RPyC 服务启动失败: host:port`（含异常栈） | 端口绑定失败 |
| WARNING | `RPyC 拒绝写入 peer=<peer> error=<code>` | `service_stopping` 或 `invalid_value` |
| INFO | `RPyC 设定值 peer=<peer> worker=<id> request=<id> previous=<...> requested=<...> result=<ok\|error>` | 通过校验的每次写入结果（completion 回调） |
| ERROR（含堆栈） | `反馈 RPyC 监听异常结束` | accept 循环非正常退出 |

`peer` 来自连接端点（`conn._config["endpoints"][1]`）。审计与拒绝记录不影响核心健康或输出许可；不要以日志缺项推断写入未发生。

## 3. 出站客户端（本仓连接设备 RPyC 服务）

### 3.1 链路

`FeedbackWorker`（带真实目标且核心许可成立）→ `Ad9910Sender` / `DACSender` / `RtmqSender` → `RpycConnectionPool`（按 `(ip, port)` 共享、引用计数）→ 对端设备 RPyC 服务（**本仓不实现**，属外部系统）。

### 3.2 目标配置与对端接口

目标类型在 [feedback_worker.py](../../scope/io/feedback_worker.py) 定义，持久化 JSON 用类型标记 `Ad9910Target` / `RtmqTarget` / `DACTarget`（`target_to_dict` / `target_from_dict`）。

| Sender | 目标字段 | 默认端口 | 对端调用（`conn.root`） |
| --- | --- | --- | --- |
| `Ad9910Sender` | `device_id`、`profile`、`Ad9910Mapping` | 3251 | `get_ad9910_service()` 取 service 代理，再 `set_frequency(device_id, profile, hz)` / `set_amplitude(device_id, profile, amp)` / `adjust_amplitude(device_id, profile, delta)`；返回 `bool`，`False` 视为服务端业务拒绝并记 WARNING |
| `DACSender` | `scale`（`DACMapping` 0~5 V 限幅）、`use_set_ab` | 18863 | `read()` → `{status, b_voltage, device_response}`；`set_ab(0, volt)`（默认，A 通道固定 0 V）或 `set_b(volt)`（`use_set_ab=False`） |
| `RtmqSender` | `card_index`、`sbg_channel` | 18861 | `set_sideband(card_index, sbg_channel, value)` |

`DACSender.read()` 的 `b_voltage` 为 `None` 时回退解析 `device_response` 串口回显中的 `B=540mV` / `B=1.200V`（支持 mV/V，排除 `ZEROB=-32`）；`status != "success"`、非法电压或无法解析时返回 `None` 且不发送，由 worker 失败冷却接管。AD9910 频率模式在本地算绝对值后再 `set_frequency`，幅度模式把 delta 原样交服务端 `adjust_amplitude`（服务端维护限幅）。

### 3.3 连接与池契约

- 建连：`SocketStream.connect(ip, port, timeout=PoolConfig.connect_timeout)`，`rpyc.connect_stream` 的 config 为 `sync_request_timeout=connect_timeout` + `allow_public_attrs/allow_pickle/allow_all_attrs=True`（与入站相反：需要读取对端返回的属性/代理），可由 `PoolConfig.rpyc_config` 覆盖。连接级超时不修改进程共享的 socket 默认值。
- `PoolConfig`：`min_size=1`、`max_size=4`、`acquire_timeout=5.0`、`idle_timeout=60.0`、`connect_timeout=3.0`、`rpyc_config=None`。**`min_size` 与 `idle_timeout` 尚未实现**（无保底连接、无空闲回收）。
- `acquire()`：锁内只预留容量（`in_use + creating < max_size`），锁外建连与 `ping()` 探活；复用连接 `ping` 失败即丢弃并重试；池满超过 `acquire_timeout` 抛 `TimeoutError("连接池已满: ip:port")`；池已关闭抛 `RuntimeError("连接池已关闭")`。
- 取消安全：`acquire()` 用 executor + `asyncio.shield`，调用方协程被取消时会等待建连完成并将连接归还池，避免泄漏。
- `release()`：归还未知连接只记 WARNING 不抛出；池已关闭时关闭该连接；`close()` 只关闭空闲连接，在用连接在其持有者归还时关闭。
- `ConnectionPoolManager`：单例，`acquire_pool(ip, port, config)` 引用计数 +1、`release_pool(ip, port)` 归零时关闭并移除池、`close_all()` 关闭全部；`RpycConnectionPool.metrics` 提供 `available` / `in_use` / `total_created` / `total_acquired` / `total_released` / `total_discarded`。
- sender 在构造时 `acquire_pool`，`close()` 时 `release_pool`。

### 3.4 输出许可与失败语义

- 三个 sender 接受 `write_allowed` 回调，由 `FeedbackWorker` 在持有设备状态（`device.status`）时注入。许可撤销时 `DACSender` / `RtmqSender` 在建连后、调用前抛 `PermissionError("反馈输出许可已撤销")`；`Ad9910Sender` 在同一位置返回 `False`。
- 建连/调用/解析都在 executor 内同步完成，不阻塞 asyncio、设备与测量线程；sender 捕获异常记 ERROR 并返回 `False`（或 `None`），由 worker 的失败冷却与暂停接管。
- 出站调用都作用于真实设备：写入类调用（`set_frequency` / `set_amplitude` / `adjust_amplitude` / `set_ab` / `set_b` / `set_sideband`）改变物理输出，仅 `DACSender.read()` 是读取；调用路径成功不等价于物理闭环验收（见 [NOW](../current/NOW.md)）。

## 4. 连通性诊断脚本

[scripts/rpyc_test.py](../../scripts/rpyc_test.py) 是独立脚本，不导入 `scope` 包、不接触 EventBus/Qt，用于确认对端 RPyC 设备是否可达、可握手、暴露预期方法。

```powershell
# 只读连通性（TCP + rpyc 握手 + 列出 service 公开方法）
& .\.venv\Scripts\python.exe -X utf8 scripts\rpyc_test.py --ip 192.168.1.100 --port 3251

# 含真实写入：会向设备写 100 MHz 频率与 0.500 幅度
& .\.venv\Scripts\python.exe -X utf8 scripts\rpyc_test.py --ip 192.168.1.100 --port 3251 --device-id 0x0D11 --profile 0 --full
```

| 参数 | 含义 |
| --- | --- |
| `--ip`（可重复） | 目标地址，缺省 `192.168.1.100` |
| `--port`（可重复，与 `--ip` 一一对应） | 缺省 `3251` × IP 数量；数量不一致时退出码 1 |
| `--full` | 追加 `set_frequency(device_id, profile, 100e6)` 与 `set_amplitude(device_id, profile, 0.5)` |
| `--device-id` | AD9910 设备 ID，支持十六进制（如 `0x0D11`），缺省 `0` |
| `--profile` | AD9910 profile，缺省 `0` |
| `--timeout` | 单步超时秒数，缺省 `5.0` |

执行步骤：`TCP 连接` → `rpyc 握手`（`conn.ping()`）→ `获取 service`（`conn.root.get_ad9910_service()`）→ `--full` 时的 `set_frequency` / `set_amplitude`。TCP 或握手失败会停止该目标的后续步骤；最后两步失败不阻止汇总。全部目标通过时退出码 0，否则 1。

**警告**：`--full` 会向对端设备写入真实频率与幅度，且脚本**不检查**本仓的输出许可与反馈 worker 状态。只能对现场授权、确认未参与闭环实验的对象使用；不要在承载实验输出或正在反馈运行的目标上执行 `--full`。默认（不带 `--full`）只做 TCP、`ping` 与 `dir()` 读取。

注意 `获取 service` 一步只探测 AD9910 的 `get_ad9910_service()` 接口：对端若不是 AD9910 服务，该步会失败，但 `TCP 连接` 与 `rpyc 握手` 的结论仍有效；RTMQ / DAC 对端的接口核对见 §3.2。

## 5. 故障定位对照

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 脚本 `TCP 连接被拒绝` | 对端 RPyC 服务未运行或端口错（AD9910 3251 / RTMQ 18861 / DAC 18863） | 先在对端启动对应服务；脚本失败时会提示 AD9910 服务的启动方式 |
| 脚本 `TCP 连接超时` / `OSError` | 地址、网段、防火墙或链路问题 | 先确认网络与路由，再重跑只读模式 |
| 脚本 `rpyc 握手` 失败 | 对端不是 RPyC 服务、版本不兼容或被拒绝 | 核对该端口服务的协议与版本 |
| 脚本 `获取 service` 失败 | 对端未提供 `get_ad9910_service()`（非 AD9910 对端属预期）或服务端异常 | 核对 §3.2 中该设备类型的实际接口 |
| 外部客户端连不上 `192.168.1.x:18864` | 手工 `python -m scope.main` 或旧参数启动时仍只监听 `127.0.0.1`（`start.bat` 已默认 `0.0.0.0`）；也可能主机防火墙拦截 | `Get-NetTCPConnection -LocalPort 18864` 看 LocalAddress；必要时加 `--rpyc-host 0.0.0.0`，并放行防火墙入站 18864 |
| 服务日志 `反馈 RPyC 服务启动失败: 127.0.0.1:18864`（含异常栈） | 端口被占用或绑定失败 | 换 `--rpyc-port` 或释放端口；本地采集不受影响 |
| 客户端返回 `invalid_value` | `worker_id` 空/非字符串，或值不是有限实数（含 `bool`、NaN、无穷） | 改用合法 `worker_id` 与有限数值 |
| 客户端返回 `worker_not_found` | 指定 worker 不存在（未创建或已被移除） | 重新查询 `list_feedback_workers()`，确认 worker 存在 |
| 客户端 `timeout`（写） | 控制面等待超过 3 秒 | 不要重发；重连查询当前目标与 `feedback.status` |
| 客户端 `service_stopping` 或 RPyC/EOF 异常 | 服务正在退出或连接被关闭 | 重启服务，就绪后重连 |
| 出站日志 `连接超时 ip:port (3.0s)` / `连接被拒绝 ip:port` | 对端设备 RPyC 服务未运行、地址端口错或网络不通 | 用 §4 脚本先确认可达性 |
| 出站 `连接池已满: ip:port` `TimeoutError` | 并发 worker 超过 `max_size`（默认 4）且无人归还 | 检查是否有卡住的调用或按需调整 `PoolConfig.max_size` |
| 出站 WARNING `... 被服务端拒绝 device=... profile=...` | AD9910 服务端返回 `False`（业务拒绝） | 核对 `device_id`/`profile` 与对端取值范围 |
| 出站 `PermissionError: 反馈输出许可已撤销` | 核心撤回输出许可（设备故障/换代/暂停） | 属设计行为；恢复后需人工放行，不绕过 sender 重试 |

## 6. 验证与边界

- 入站协议、非法值与拒绝审计、生命周期、超时、队列满、绑定失败与明文非回环监听：[test_feedback_rpyc_server.py](../../tests/test_feedback_rpyc_server.py)。
- 连接池借还、探活、关闭与取消安全：[test_rpyc_pool.py](../../tests/test_rpyc_pool.py)。
- 发送器与对端接口（含 DAC 读取回退解析）：[test_ad9910_sender.py](../../tests/test_ad9910_sender.py)、[test_dac_sender.py](../../tests/test_dac_sender.py)、[test_rtmq_sender.py](../../tests/test_rtmq_sender.py)；输出隔离见 [test_feedback_safety.py](../../tests/test_feedback_safety.py)。
- 离线测试只绑定 `127.0.0.1` 临时端口，不连接真实 AD9910 / RTMQ / DAC / ART；**不构成**局域网跨主机访问、防火墙或物理闭环验收。实机证据与当前基线只在 [NOW](../current/NOW.md) 维护，实机流程见 [ART 采集验收](ART_ACCEPTANCE.md)。
- 本文核对依据：`b3597c93d86865ede75603a00a75864f1366421c` 工作树（含 2026-12-25 移除 TLS/令牌/范围的改动）的代码静态阅读，未运行任何设备连接。

## 7. 相关文档

- [远程反馈控制指南](FEEDBACK_RPYC.md)：入站启动示例、Python 客户端示例代码与错误处理建议。
- [反馈规范](../specs/FEEDBACK_SPEC.md)：反馈生命周期、输出许可、连接池与目标持久化契约。
- [架构](../project/ARCHITECTURE.md)：组件职责表与线程清单。
- [环境与运行指南](ENVIRONMENT.md)：启动参数、依赖安装、日志位置与现场排查步骤。
- [回归测试职责](REGRESSION_TESTS.md)：定向测试入口与导入/网络隔离。

## 8. AtomPilot 联调用 PowerMonitor 模拟服务

可直接交付给调用方的步骤见 [给 AtomPilot 的对接说明](ATOMPILOT_POWER_MONITOR_HANDOFF.md)。

[scripts/power_monitor_sim.py](../../scripts/power_monitor_sim.py) 是独立的协议替身，仅供同机 AtomPilot 联调。不启动 `ScopeApplication`、采集、PID 或输出，不读取配置、不写状态文件；退出后内存状态丢弃。不要使用 `start.bat` 启动这个替身。

直接双击根目录 [start_power_monitor_sim.bat](../../start_power_monitor_sim.bat)，默认使用 `18865`。脚本使用本仓 `.venv`，支持追加 `--port` 和 `--mode`，失败时暂停显示错误。

也可在本仓库根目录运行以下命令（终端保持开启，`Ctrl+C` 退出）：

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.power_monitor_sim --port 18865
```

固定监听 `127.0.0.1`；默认端口为 `18864`，示例使用 `18865` 避免与实机服务冲突。`--port 0` 自动分配空闲端口，启动输出会打印实际地址。端口占用时启动明确报错，不停止或替换已有服务。

仅提供 `get_feedback_worker(worker_id)` 和 `set_feedback_setpoint(worker_id, value)`，两个位置参数与实机一致。所有连接共享以下初值：

| worker | measurement_key | preset_value |
| --- | --- | --- |
| `w10` | `power_420` | `1.25` |
| `w11` | `power_1013` | `1.28` |

查询返回 `{"ok": True, "worker": {"worker_id": ..., "measurement_key": ..., "preset_value": ...}}`。写入回执含 `ok/request_id/worker_id/previous_value/preset_value/max_error_ratio/status/changed`；`request_id` 每次唯一，`max_error_ratio` 固定 `0.002`，`status` 固定 `paused`，不表示物理稳定或反馈正在运行。相同值重复写入时 `changed=False`。未知 worker 返回 `worker_not_found`；非法 worker、布尔值、字符串、NaN、无穷或超出 `[0, 5]` 返回 `invalid_value`，不改状态。**`[0, 5]` 是本联调场景限制，实机通用设定值接口没有这个统一范围。**

固定故障通过 `--mode` 选择，切换模式需重启，初值也会重置：

| mode | 行为 |
| --- | --- |
| `normal`（默认） | 正常读取、写入 |
| `read-offline` | 已知 worker 查询返回 `device_offline`；写入不受此开关影响 |
| `write-timeout` | 合法写入立即返回 `timeout`、`outcome=unknown`、请求编号和 worker；本替身不更新状态，不模拟网络等待 |
| `mismatch-worker` | 写入实际更新，成功回执的 worker 改为错误编号 |
| `mismatch-value` | 写入实际更新，成功回执的设定值改为不匹配值 |

例如 `... -m scripts.power_monitor_sim --port 18865 --mode write-timeout`。这些是固定协议故障，不模拟物理过程、真实网络超时或超时后延迟执行。

AtomPilot 当前逻辑地址固定为 `192.168.1.20:18864`。在 **AtomPilot 的 Python 环境**中注入下列连接器，把这一逻辑地址映射到替身；不修改生产地址表，也不回退连接真实服务：

```python
import rpyc
from atompilot.adapters import ControlAdapters, ControlBindings

def connect_sim(host, port, *, config):
    if (host, port) != ("192.168.1.20", 18864):
        raise ValueError("本示例只允许连接 PowerMonitor 替身")
    return rpyc.connect("127.0.0.1", 18865, config=config)

adapters = ControlAdapters(connect_sim)  # 适配器传入 allow_pickle=False
print(adapters.read_feedback_setpoint("w10"))  # 初始 1.25

bindings = ControlBindings(devices={
    "420_slow_feedback": ("127.0.0.1", 18865, 0, 0, "w10"),
    "1013_AOM": ("127.0.0.1", 18865, 0, 0, "w11"),
})
plan = bindings.prepare({
    "rf_switch": 1,
    "feedback_overrides": [
        {"device": "420_slow_feedback", "setpoint": 2.225},
        {"device": "1013_AOM", "setpoint": 1.5},
    ],
}, domains={"feedback"})
print(adapters.apply_rf(plan))
assert adapters.read_feedback_setpoint("w10") == 2.225
assert adapters.read_feedback_setpoint("w11") == 1.5
```

只需直接检查 RPyC 时，也可用 `rpyc.connect("127.0.0.1", 18865, config={"allow_pickle": False})`，在连接内通过 `conn.root.get_feedback_worker("w10")["worker"]["preset_value"]` 等下标读取。不要在连接关闭后保留远端代理。故障模式下 AtomPilot 会抛出 `ControlError`；超时表示客户端未确认结果，不应自动重发。

本服务不提供实机的 worker 列表、CRUD、输出许可或配置接口。定向测试为 `tests/test_power_monitor_sim.py`；实际验证结果与跨仓版本见 [NOW](../current/NOW.md)。
