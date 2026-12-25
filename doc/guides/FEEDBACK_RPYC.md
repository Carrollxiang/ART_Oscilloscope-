---
kind: procedure
status: active
scope: operations.feedback-rpyc
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-25"
applies_to: "codex/vue 第二阶段服务；入站 RPyC 已移除 TLS 与写令牌（可信局域网明文开放写入）"
source: project-maintained
source_commit: b3597c93d86865ede75603a00a75864f1366421c
---

# 远程修改反馈测量设定值

完整出入站参考（入站协议面/错误码/审计日志、出站设备客户端与连接池、连通性诊断脚本）见 [RPyC 出入站服务参考](RPYC_SERVICES.md)；业务语义见 [反馈规范](../specs/FEEDBACK_SPEC.md)。

**2026-12-25 变更**：入站 RPyC 已移除双向 TLS、写令牌（`SCOPE_RPYC_WRITE_TOKEN`）与逐 worker 范围（`SCOPE_RPYC_SETPOINT_LIMITS`）。服务代码默认监听 `127.0.0.1:18864`；仓库根 `start.bat` 默认传 `--rpyc-host 0.0.0.0 --rpyc-port 18864`，即用它启动时会把**明文、无令牌**的服务开放到局域网（手工 `python -m scope.main` 需自行加 `--rpyc-host`）；任何能连到端口的客户端都能读写。写入仍经共享 `FeedbackControl`，仍受核心输出许可、误差保护、输出/积分限幅与无效测量暂停约束。只应在可信实验网络使用，**不要暴露到互联网**。

## 接口与调用顺序

`list_feedback_workers()`、`get_feedback_worker(worker_id)` 为只读查询；`set_feedback_setpoint(worker_id, value)` 修改设定值。服务不提供远程恢复、创建、删除任务或保存文件的接口；创建/恢复任务走 Web 反馈界面或配置恢复入口（均经 `FeedbackControl`）。

1. 用 `list_feedback_workers()` 核对 worker ID、测量项、当前状态和设定值。`scope.main` 启动默认会恢复配置中的测量与反馈任务，`ScopeApplication` 构造默认不恢复；恢复进行中列表可能为空或旧结果，以实际查询与 `state.restore` 终态为准，不依赖固定延时。只有确认目标任务存在且测量版本匹配后再操作。
2. 设定值单位随测量项，例如电压为 V，比值无量纲。写入不会放行真实输出：由启动/显式恢复或目标更新得到的真实任务保持暂停，需本地操作员核对后手动 `resume`。
3. 多客户端按命令实际执行顺序生效，后执行的目标覆盖先执行的目标。需要审计时按 `request_id`、`peer` 在服务日志中核对（见 [RPyC 出入站服务参考](RPYC_SERVICES.md)）。

## 服务端启动

以下示例均在仓库根目录执行。`--mock` 仍提供入站服务和测量显示，禁止真实反馈输出。`--no-rpyc` 可关闭入站服务（不会改变默认安装包含 rpyc 的事实）。仓库根的 `start.bat` 默认带 `--rpyc-host 0.0.0.0 --rpyc-port 18864`（明文、无令牌，仅限可信局域网）；需要只监听本机时传 `--rpyc-host 127.0.0.1` 覆盖。

```powershell
# 直接调用 scope.main（不加 --rpyc-host）只监听本机 127.0.0.1:18864；start.bat 默认改为 0.0.0.0
& .\.venv\Scripts\python.exe -m scope.main --mock

# 开放到局域网（明文、无令牌；仅限可信实验网络）
& .\.venv\Scripts\python.exe -m scope.main --mock --rpyc-host 0.0.0.0 --rpyc-port 18864
```

端口绑定失败会明确记录错误，Python 服务与本地采集继续运行。服务不再读取任何 `SCOPE_RPYC_*` 环境变量；只开放上述三个 exposed 方法，禁止公开/任意属性访问、远程 setattr/delattr 和 pickle，不启用网络自动发现。

## Python 客户端

```python
import rpyc

with rpyc.connect("192.168.1.20", 18864, config={"sync_request_timeout": 5}) as conn:
    reply = conn.root.list_feedback_workers()
    if reply["ok"]:
        for w in reply["workers"]:
            print(w["worker_id"], w["measurement_key"], w["status"], w["stop_reason"])
    reply = conn.root.set_feedback_setpoint("w0", 1.5)
    if reply["ok"]:
        print(reply["request_id"], reply["previous_value"], reply["preset_value"])
    else:
        print(reply["error"])
    current = conn.root.get_feedback_worker("w0")
    if current["ok"]:
        print(current["worker"]["preset_value"], current["worker"]["status"])
```

结果字典/列表是独立快照的 RPyC 代理，应在连接仍打开时使用索引读取并提取所需标量。服务禁止公开属性访问和 pickle；不使用 `obtain()` 或对代理调用 `.get()` / `.items()`。连接关闭后保留 Python 标量即可，不继续访问代理。

## 从反馈表批量写入

外部调用方脚本通常用解析函数产出待下发条目（例如返回 `[{"device", "worker", "setpoint"}, ...]` 的 `build_feedback_info(config=None, **overrides)`）。这类函数**本身不发起 RPyC 调用**，只做离线解析与全表校验（典型约束：全表校验通过才允许下发、空表不连接服务）；真正修改仍需调用方逐条写入本服务：

```python
import rpyc

def apply_feedback_table(host, port, info, timeout=5):
    """把解析结果逐条写入；空表不连接，也不代表清空任务。"""
    applied = []
    if not info:
        return applied
    with rpyc.connect(host, port, config={"sync_request_timeout": timeout}) as conn:
        for item in info:
            reply = conn.root.set_feedback_setpoint(item["worker"], item["setpoint"])
            record = {"device": item["device"], "worker": item["worker"]}
            for key in ("ok", "error", "request_id", "previous_value", "preset_value", "changed"):
                try:
                    record[key] = reply[key]
                except KeyError:
                    pass
            applied.append(record)
    return applied
```

对接本服务时的检查清单：

- `worker` 必须是服务端当前存在的 worker id（先 `list_feedback_workers()` 核对）。服务端不限定 `w0~w20` 之类命名，但表中携带的 worker 若未在本服务创建或已被移除，该条返回 `worker_not_found`，其余条目不受影响。
- `setpoint` 必须是有限实数。解析函数若已做 `float()` 转换与 `math.isfinite` 校验，其通过值与服务端校验一致；直接传 `bool`、字符串、NaN 或无穷仍会被服务端拒绝（`invalid_value`）。
- 空表（`info == []`）时直接跳过即可；服务**没有**清空或移除任务的 RPyC 接口，空表不等于清空。
- 逐条写入没有事务：每条独立生效，后写覆盖先写；某条失败时前面已生效的条目保持生效，按每条回执重试或停下。
- 写入保持 worker 当前运行/暂停状态与暂停原因，不放行真实输出；暂停中的真实目标写入后仍然暂停，需人工 `resume`。
- 单条等待超过 3 秒返回 `timeout`（`outcome=unknown`）：该条结果未知，不要自动重发，重连查询后再核对。
- `reply` 是 RPyC 代理，必须在连接关闭前按索引取出需要的标量；不要把代理带出 `with`。

## 执行规则和结果

- 修改立即切换测量目标，保留该 worker 的 `max_error_ratio`；设定值变化时清空 PID 历史和趋势窗口。
- 大幅改值可能触发相对误差跳帧保护。目标绝对值不超过 `1e-9` 时无法执行该相对保护，依赖它的任务应把零附近排除在常用目标之外。
- 保持运行/暂停/停止状态及暂停原因；同值重复设置不清空历史。
- 输出限幅、积分限幅、无效测量暂停、趋势保护仍生效。已发出的旧设备指令可能继续完成。
- 后台 `feedback.status` 由 `ScopeApplication` 锁存并可供 Web state/`GET /api/feedback`/RPyC 查询。运行中的设定值修改与 Web 反馈编辑都不自动保存文件，也不自动写回用户配置；持久化需通过显式操作（配置面板“另存为…”导出文件，或后端 `PUT /api/config`/`SettingsStore`）。

成功结果包含 `ok=true`、`request_id`、`worker_id`、`previous_value`、`preset_value`、`max_error_ratio`、`status`、`changed`。查询结果分别以 `workers` 或 `worker` 携带状态快照；包括目标、测量项、运行状态、保护参数、最近读数与暂停原因。

| error | 含义与处理 |
| --- | --- |
| invalid_value | worker_id 或目标值非法；修改调用拒绝 bool、字符串、NaN、无穷大等 |
| worker_not_found | 重新查询 worker 列表，不使用显示名称代替 ID |
| queue_full | 未能入队，控制消费者不可用时也返回此错误 |
| execution_failed | 运行端应用失败，按 request_id 查看日志 |
| stale_command | 进程内提交了过期编号；正常客户端不管理编号 |
| service_stopping | 服务退出中；也可能因连接关闭收到 RPyC/EOF 异常 |
| timeout | 服务等待超过 3 秒；修改结果含 outcome=unknown，命令仍可能执行 |

超时不表示取消，也不表示物理电压未变化；不要自动重发。重新连接查询当前目标，注意它也可能已被其他客户端修改。成功只确认配置应用，不确认执行器已经动作或测量电压已经稳定。RPyC 不提供切换真实输出许可的手动放行；放行仍由 Web 反馈编辑中的 `resume`（人工确认）与核心健康/时效/版本/输出许可共同决定；无任务时不要据此开始物理闭环实验。
