---
kind: reference
status: active
scope: ui.vue-migration
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue second-stage working tree (V1–V5 integration-verified; stage 2 implemented, pending lead final review) and stage 3 scope; Qt removed
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# Vue 替换 Qt 与 Python 服务化方案

本文是迁移范围、接口/安全约束与阶段验收依据：最终产品只使用 Vue 前端与独立 Python 后端，Qt 退出运行与依赖体系。**2026-12-23 状态**：第一阶段 V1–V5 已实现并通过集成复核（唯一 `ScopeApplication`、`SettingsStore`、Starlette HTTP/WS、`frontend/` Vue 构建、Qt/依赖/脚本/文档删除与测试迁移；证据见 [NOW](../current/NOW.md)）。第二阶段已按本文范围实现并通过 lead 最终集成复核：设备 test/retry 与故障提示、完整标量/Ratio/窗口/趋势/平台告警、完整反馈编辑与启动/显式配置恢复（离线/mock 浏览器证据；不含实机验收）；第三阶段实机验收、性能对照与发布收敛尚未全部完成，仍不是现场可替代版本。现状与本次证据只以 [NOW](../current/NOW.md) 为准，未完成/未关闭项统一在 [ACTIVE_TODO](../status/ACTIVE_TODO.md) 维护；下文“必须/不得”是迁移约束。

## 分支与基线

实施分支为 `codex/vue`，从本地 `master@c6eabe117fe05bfa8923c659c46b11bd5f5d20e7` 创建。2026-12-21 分支先保存迁移规划；2026-12-22 第一阶段（V1–V5）实现并通过集成复核；2026-12-23 第二阶段实现落地并通过 lead 集成复核（离线/mock 浏览器；未做现场实机验收）。证据为离线/TestClient/构建、真实 Edge 浏览器隔离 mock 闭环与全新无 Qt 临时 venv 闭环，没有刷新原有实机证据。原 Qt 实现由 Git 基线保留作为版本回退；原始日志与未决硬件事项按既有治理保留。

## 最终目标与迁移策略

本次是有明确范围的前端替换和后台服务化重构。一次性确立唯一 Python 后端，不建设 Qt/Vue 长期双界面，也不为旧内部 Python 接口保留兼容层。阶段按可交付用户流程划分，第一阶段就提供脱离 Qt 的操作闭环，而不是只读演示。

保留采集、测量、PID、反馈、设备恢复和证据记录的有效实现及安全契约。移除 Qt 只是移除交互与装配方式，不能丢失目前散落在 MainWindow、ScopeApp 和面板中的配置恢复、顺序依赖、版本约束与故障提醒行为。

迁移在独立分支完成；原 Qt 版本由 Git 基线保留，回退是退回整个版本，不是在新系统里维持第二套运行架构。第一阶段是可运行开发里程碑，不宣称完整生产替代；完成原有关键能力及实机验收后才切换现场使用。

范围为同一台 Windows 上的浏览器界面与 Python 硬件服务。远程访问、多人同时写入、通用配方引擎、插件架构、数据库和桌面壳不属于本次默认需求。

## 目标结构与职责

```text
Vue：设备 / 波形 / 测量 / 趋势 / 反馈 / 配置
             │ HTTP 业务操作 + WebSocket 显示数据
Python Web 接口：传输、序列化、显示数据节流
             │ 共享 Control API + EventBus
Python 应用运行时：唯一后台装配、启停、配置应用协调
             │
DeviceManager / ConfigWorker / MeasurementProcessor
FeedbackManager / FeedbackWorker / PidController / sender
```

HTTP 处理具体能力，如应用设备配置、提交测量定义、更新反馈任务；不开放任意 topic 发布或 Python 对象调用。WebSocket 推送状态、波形、测量和告警。已有 Control 的逐请求 completion 决定操作结果，不另建通用命令引擎。

后端拥有唯一设备会话与业务状态。Vue 只拥有草稿、选择、颜色、视野等交互状态；不能根据收到波形推断健康，也不能维护第二份输出许可。设备健康、代次和恢复仍由 DeviceManager 决定；测量版本与结果由 MeasurementProcessor 决定；PID 与反馈许可仍在原核心执行。

运行时隐藏 worker 装配与退出顺序，调用者不需要逐项启停内部线程。服务生命周期启动现有异步任务，设备操作继续在设备线程，测量继续在测量线程；不借迁移重写这些并发模型。后台 asyncio 的接入方式在实施时统一，不能各入口重复启动任务。单进程持有设备，不使用多进程 Web worker 或热重载重建采集服务。

## 三个实施阶段

阶段按可独立验证的能力划分，不按预设工期分摊文件或模块。工程约束统一遵循 [AGENTS](../../AGENTS.md)；这里仅定义本次迁移的实施边界。

| 阶段 | 交付内容 | 独立完成标准 |
| --- | --- | --- |
| 1 后端切换与核心闭环 | 独立 Python 服务；移除 Qt 运行依赖；Vue 完成设备配置/模拟采集、波形、Mean 编辑、配置保存回读（V1–V5 已实现并通过集成复核） | 不安装 Qt 也能启动并从浏览器完成配置→采集→测量→编辑→保存→重启回读；故障/未知状态明确；无真实输出 |
| 2 现有功能迁移完成 | ART 配置与通讯测试、完整测量与波形窗口、Ratio、趋势、平台告警、全部已有反馈编辑和操作（2026-12-23 已实现并通过 lead 离线集成复核；实机验收属第三阶段） | 对照能力清单完成用户流程；故障恢复、版本撤销、人工放行均有行为验证；替身测试走真实核心 |
| 3 实机验收与发布收敛 | 获准 ART/反馈实机验收、性能对照、启动交付、依赖/测试/文档最终清理 | 关键能力及输出保护验收通过；部署不含 Qt；未决实机事项保留，不以离线结果代替实机证据 |

### 工期校准方式

撤下此前未经开发实测的 26–43 人日固定预算，不将其作为必要成本或交付承诺。现有核心可复用，工作清单不能直接换算成人日；也不单凭 AI 辅助就承诺某个完成日期。

开始实施后，先完成“无 Qt 后端 → Vue 波形 → 测量编辑 → 生效回执”这一条真实流程，再根据已完成能力、实际耗时与剩余缺口估算。可将最初 1–2 个工作日作为进展检查点，不把它当作该闭环必定完成的承诺。配置保存回读、完整交互、反馈保护、打包和现场验收分别计入后续工作，不能在核心流程跑通后视为自动完成。

重估区分代码开发、定向/浏览器验证和现场验收/等待，列出阻塞的具体接口或行为，不为凑工期提前削减安全和结果要求。首条流程本身就是新架构的一部分，不另造一次性演示后端或缩回 Qt 只读挂件。

## 第一阶段：直接完成独立产品骨架

### 必须可用的流程

1. 启动 Python 服务并打开 Vue；界面显示未采集状态，不因启动而自动应用硬件配置或放行输出。
2. 在 Vue 查看和编辑设备参数，显式应用模拟配置，经 ConfigControl/ConfigWorker 启动采集。
3. 显示可选择通道的波形、设备状态与测量列表。原始数据继续由 Python 处理；显示降采样不进入测量或反馈。
4. 在 Vue 新增/修改 Mean 的通道与起止时间，提交完整测量快照；只有生效回执到达才显示已应用，当前读数对应生效版本。
5. 保存配置，重启后回读为可查看的草稿，并显式应用。读取配置不自动重建设备或恢复真实输出。
6. 刷新或断开浏览器后，Python 的采集与测量独立运行；重连读取实际状态，旧命令不自动重放。关闭服务走设备释放与 worker 退出流程。

第一阶段验收只使用模拟器和硬件替身；服务化能力不能暗中切模拟，真实硬件路径及其错误语义保持原核心约束。反馈核心保留，但第一阶段不提供真实输出放行或自动恢复真实反馈任务；该阶段不是现场可替代版本。

### 明确修改、迁出和删除的模块

以下路径为职责落点建议，不要求按文件数量实现设计。

| 模块 | 第一阶段动作 | 收敛要求 |
| --- | --- | --- |
| `scope/__init__.py` | 去掉对 `scope.ui` 的自动导入及导出；核心包导入不再加载 Qt | 不使用捕获 ImportError 的方式伪装可选 Qt |
| `scope/main.py` | 改为 Python 服务入口；参数、配置与服务生命周期接入新运行时 | 删除 QApplication、Qt 定时器和 MainWindow 装配；不保留 Qt 启动分支 |
| 新增 `scope/application.py` | 从 ScopeApp 迁出唯一后台装配、启停和必要的配置应用协调；持有原有 Control 与服务实例 | 删除旧装配；不新增与 DeviceManager 平行的设备状态机 |
| `scope/config/settings.py` | 改为直接读写明确配置数据；从 MainWindow 迁出配置加载/应用协调 | 不再接收 main_window，不通过控件反推业务参数；保留已有用户文件读取能力 |
| 新增 `scope/web.py` | 提供具体业务路由、状态投影、WebSocket、序列化和静态资源；初期一个完整模块即可 | 不先拆 gateway/schema/adapter/repository 层；不泄露私有 Worker 给浏览器 |
| 新增 `frontend/` | Vue 页面、设备表单、波形组件、测量编辑和配置操作；构建与锁文件 | 以实际页面拆组件，不建通用实验平台 |
| `scope/runtime/runtime_metrics.py` | 去掉必须提供 ui_bridge 指标的绑定，指标由后台生成 | 内部指标结构允许同步改调用者，不保留无用途兼容字段 |
| `scope/ui/` | 先完成行为去向清单，再删除 Qt 面板、MainWindow、UIBridge、waveform_view、mini_chart 及 .ui 文件 | UI 代码可删除，但其中的业务协调必须迁出或明确列为阶段二缺口 |
| `pyproject.toml`、安装清单和脚本 | 移除 PyQt6/pyqtgraph/qasync 安装依赖，增加实际采用的 Web 依赖和前端资源入口 | 第一阶段完成时运行和构建不要求 Qt；Qt 专用脚本不继续安装 |
| `scripts/mem_profiler.py` | 移除针对 Qt 的 monkey-patch；有用的性能观察迁到新服务/浏览器负载验证 | 不保留已不存在的 ScopeApp/控件路径 |
| 测试与离线运行器 | 替换 Qt 控件和 ScopeApp 流程测试，调整分组、线程检查及 Qt 环境设置 | 核心/接口/安全行为留下，废弃实现绑定删除；不是简单跳过失败测试 |

ConfigWorker、DeviceManager、MeasurementProcessor、PidController、反馈管理和发送器优先沿用。允许为新入口提供窄的查询能力、调整内部构造或状态数据，但不借迁移重写算法和驱动。

### Qt 删除前必须核对的业务去向

| 现有位置/行为 | 新归属 |
| --- | --- |
| ScopeApp 的后台装配与退出 | application 的唯一生命周期 |
| MainWindow 的加载、测量回执后恢复反馈、旧加载被新操作取消 | 后端配置应用协调；阶段一完成基础配置，阶段二完成反馈恢复；不依赖帧到达推进 |
| ConfigManager 读取面板保存、加载时回填面板 | 后端配置数据读写 + Vue 草稿回填，应用仍经 Control |
| UIBridge 的状态与回执转发 | Web 传输；无帧时仍可更新状态；结果优先于显示帧 |
| Qt 的旧代次/旧测量版本清理、帧与读数配对 | Vue 接收状态与显示逻辑；权威标识仍由后端生成 |
| Qt 的通道选择、窗口锁定/拖动/定位、趋势 | Vue 对应交互，阶段二补齐；提交时不读取控件驱动业务计算 |
| Qt 的故障和平台提醒去重 | Vue 展示同一事件/故障编号；后台日志继续保留，不用弹窗代替证据 |
| 反馈编辑直接查询 manager 目标 | 后端返回完整编辑数据，写操作走 FeedbackControl |

上述清单是迁移能力缺口的定位依据，实施待办仍只维护在 ACTIVE_TODO。阶段一可以暂缺后续界面，但不能把暂缺描述为原行为已经不需要。

### 接口以完整能力组织

第一阶段只需要当前状态查询、应用设备配置、提交完整测量快照、配置读取/保存及数据流。先直接映射到已有 Control，不建任意命令注册表。具体路由在实现时随第一条流程确定。

命令优先在 HTTP 请求中异步等待原 completion；入队不是成功，超时/断线不等于未执行。客户端显示未知并重读当前状态，不自动重试。没有明确独立查询需求时，不新增命令历史库。进程重启后使用新的服务实例标识区分旧编号。

配置保存区分客户端草稿与已生效快照：保存对象必须明确，不能把草稿伪装成实际执行参数。第一阶段保留旧 JSON 文件的可读性；确需变更格式时显式迁移并保留原文件，不要求永久运行两套 ConfigManager。反馈缺省段与显式空列表等已有加载语义应核对并测试，不能靠新前端默认值意外改变。

显示数据携带来源、设备代次、帧号、采样率与测量版本。只有同身份帧和测量可配对；换代清除旧显示。独立最新读数保留自身帧身份。浏览器不能直接与 Python monotonic 时钟比较，后端传递帧龄或可解释时间。

显示帧按可见通道抽取，队列有界、取最新值；对窄尖峰采用保留极值的抽取。先用易核对的数据格式跑实测，瓶颈明确后再决定是否二进制化。非有限显示值显式标记缺失，不替换为零。全精度计算和原始证据不受显示抽取影响。

## 第一阶段实施包与依赖顺序

下表规定执行顺序和每个改动包的可审查产物，不作为第二份进度清单；勾选状态仅维护在 ACTIVE_TODO。允许合并相邻提交，不要求每个内部小步骤独立发布。

| 实施包 | 前置 | 具体产物与修改 | 包内验收 |
| --- | --- | --- | --- |
| V1 业务迁出与后台启动 | 已固定分支基线 | 完成 Qt 业务去向核对；application 接管 bus、设备/测量/反馈服务、监控与退出；main 改为服务入口；解除 scope 包导入 UI | 无浏览器也能启动和关闭服务；通过实际模拟帧确认核心已运行；不自动开启真实输出 |
| V2 配置与状态能力 | V1 | settings 改为普通数据读写；草稿、已生效设备摘要和测量定义分清；提供一致状态读取；移出文件加载的 UI 依赖 | 旧配置可读；默认文件来源、缺省反馈段、显式空列表有明确结果；读取不触发硬件配置 |
| V3 业务 HTTP 与显示流 | V1、V2 | 接入现有 ConfigControl/MeasurementControl；同源页面与 WebSocket；真实 completion、显式 DTO、独立有界订阅 | 用真实回环请求完成模拟配置与测量变更；无帧也有状态；慢连接不阻塞核心 |
| V4 Vue 核心闭环 | V3 | 设备表单、波形、测量列表/Mean 时间窗、配置保存回读、请求结果与连接提示 | 从浏览器走完第一阶段六步；读数与独立输入算例一致；刷新后从后端恢复状态 |
| V5 Qt 删除与无 Qt 环境验证 | V1–V4 | 删除 scope/ui、Qt 入口、依赖和专用脚本；替换/迁移有效测试；调整离线运行器与相关文档 | 不安装 Qt 的环境实际启动、采集、编辑、保存回读和退出；没有跳过安全断言来获得通过 |

V1–V5 已在工作树落地并通过集成复核：V5 删除 `scope/ui/**`、Qt 入口/依赖/专用脚本与绑定实现的测试，迁移测试/依赖/文档并同步 `uv.lock`；真实 Edge 浏览器隔离 mock 闭环与全新无 Qt 临时 venv 闭环均通过。第二阶段功能已实现并通过 lead 最终集成复核（定向测试、最终构建、项目环境与无 Qt 临时 venv 的隔离 mock 浏览器流；[ACTIVE_TODO](../status/ACTIVE_TODO.md) 已勾选第二阶段），证据见 [NOW](../current/NOW.md)。第三阶段（实机验收、性能对照、发布收敛）与未关闭项仍保留在待办，不能把 mock/离线结果当成现场验收。

### 应用运行时的完整语义

application 负责装配和协调，不是通用服务容器。对外只暴露启动/关闭、当前运行状态、已有 Control 入口和明确的配置应用流程，内部 worker 不供 HTTP 直接调用。

启动顺序约束：构造服务及必要订阅 → 初始化当前状态投影 → 启动设备/测量线程与原有异步消费者/监控 → 接受业务请求。服务就绪不等于已应用配置、已收到首帧或已获准真实输出。ConfigWorker 的 start 初始化当前管理器，不应被 Web 页面连接次数驱动。

退出顺序约束：阻止新命令 → 请求设备停止并撤销许可 → 结束/明确中止在途命令与后台任务 → 完成设备线程清理 → 退出进程。具体 join、异步任务取消和 sender 清理按原依赖关系安排，不能先停止执行其清理所需的 loop。浏览器断连只释放自身传输资源，不触发全局退出。

保留现有日志路径、硬件 journal、平台诊断日志和 RPyC 服务的事实语义；去 Qt 后不得顺手移除。第二阶段启动/显式恢复按测量回执后再投递反馈；配置中的反馈段完整保留，恢复失败如实报告且保留原任务；恢复的真实目标保持暂停、不探测、不创建发送器，需本地操作员手动放行。不做模拟连接伪装成真实目标可用的探测。

### 第一阶段 HTTP 契约（已实现）

以下路由已在 `scope/web.py` 实现，是第一阶段现行具体业务 API；后续仍只按当前流程增加，不开放通用 action/topic 透传。

| 路由 | 输入与输出 | 权威执行路径 |
| --- | --- | --- |
| `GET /api/state` | 服务实例标识、mock 标识、设备状态/生效配置摘要、完整生效测量定义/revision、当前读数及已知/未知标记 | 从权威状态读取并归并；不从 Vue 草稿构造 |
| `POST /api/device/apply` | 明确的 art_params 与 DeviceConfig 字段；返回原请求编号、outcome、message、状态 | ConfigControl → ConfigWorker → DeviceManager；只有 applied 表示请求配置启动成功 |
| `PUT /api/measurements` | 完整 MeasurementSpec 列表，稳定 tag；返回完成结果与实际生效 revision | MeasurementControl → MeasurementConfigWorker → MeasurementProcessor；空列表有清空语义 |
| `GET /api/config` | 读取用户/默认配置数据，返回来源和草稿，不自动应用 | settings 数据读写 |
| `PUT /api/config` | 明确的完整配置文档；保存为用户配置，反馈段等暂不编辑字段必须保留 | settings 校验并安全写入；保存成功与配置生效分别返回/展示 |
| `WS /api/stream` | 初始状态及后续设备/测量/反馈只读状态、波形与测量结果；仅接受显示订阅参数 | 独立 bus 订阅与有界显示投影；不是业务命令通道 |

请求入口检查 JSON 结构/类型/长度，字段业务合法性继续由现有权威路径检查。第一版将已完成命令结果作为普通响应，包含 ok 和原 outcome，不能把 HTTP 收到请求当业务成功；输入格式错误、服务退出与等待超时明确区分。等待超时返回未知结果，不承诺撤销了设备操作。

HTTP 使用异步等待原 concurrent Future，不在事件循环调用阻塞 result 等待。网络超时/客户端取消只能终止等待，不能取消或提前完成核心 completion；后端继续按原 worker 语义处理。在完成回执到达前后，当前状态可能已被后续命令改变，响应应区分“该请求已完成”与“现在生效状态”。

单操作员使用；多个页面不建立控制权租约。测量完整快照按现有顺序生效，不宣称缓存 revision 提供原子防覆盖。若后续明确要求拒绝旧草稿，修改共享 Control/Worker 的应用边界统一实现，不能只在 HTTP 层比较缓存。

### 第二阶段 HTTP 契约（已实现于 2026-12-23 工作树）

以下路由在 `scope/web.py` 实现，沿用第一阶段的鉴权、严格 JSON/大小限制、异步等待原 completion 与未知结果语义；返回字段以代码与 [EventBus 规范](../specs/EVENTBUS_SPEC.md) / [反馈规范](../specs/FEEDBACK_SPEC.md) 为准。

| 路由 | 输入与输出 | 权威执行路径 |
| --- | --- | --- |
| `POST /api/device/test` | 与 apply 相同的 7+10 字段；返回同形设备结果 DTO | `ConfigControl` → `ConfigWorker` action=test；测试通过不提交配置、不改变代次/`config_revision`；mock 返回 `mock`、ok=false |
| `POST /api/device/retry` | body 精确 `{}`；返回同形设备结果 DTO | `ConfigControl` action=retry；核心仅在故障/可恢复上下文接收，使用最后已生效配置，不读草稿；mock 返回 `mock`、非故障上下文 `invalid` |
| `GET /api/feedback` | `{ok, workers:[{worker_id, measurement_key, status, pid_revision, pid_config, target}], running_count, total_count}` | `ScopeApplication.feedback_workers()` → Manager 当前 worker 对象；不靠旧状态或草稿 |
| `POST /api/feedback/workers` | 精确 `{worker_id, measurement_key, pid_config, target}` | `FeedbackControl` action=add；PID/目标/重复 ID 由 Manager 权威校验 |
| `PUT /api/feedback/workers/{id}/pid` | 精确 `{pid_config, expected_pid_revision}` | action=update_pid；旧版本/非法值拒绝且不改 worker |
| `PUT /api/feedback/workers/{id}/target` | 精确 `{target: null\|目标对象, expected_pid_revision}` | action=update_target；`null` 显式移除目标；成功后 worker 暂停等待人工恢复 |
| `POST /api/feedback/workers/{id}/pause`、`/resume` | body `{}` | action=pause/resume；resume 只是人工放行请求，回执不授予许可 |
| `DELETE /api/feedback/workers/{id}` | 无 body | action=remove |
| `POST /api/feedback/batch` | 精确 `{configs, expected_measurement_revision}` | action=load_batch；整批原子校验、保留旧 worker、执行时校验实际 revision |
| `POST /api/config/restore` | 精确 `{config, restore_feedback}`；返回恢复结果 DTO | `ScopeApplication.start_restore`：先完整测量快照，applied 且取得实际 revision 后才 `load_batch(expected_measurement_revision)`；不应用 device |

反馈命令响应为 `{ok, action, worker_id, request_id, change_id, error_code, message}`（7 字段；仅 504 另有 `outcome:"unknown"`、`error_code:"wait_timeout"`）；业务拒绝 HTTP 200 `ok:false`，`queue_full`/`service_stopping` 503。`POST /api/config/restore` 的 `applied` 为 HTTP 200 `ok:true`，`cancelled`/`measurement_*`/`feedback_failed` 等失败终态为 HTTP 200 `ok:false`，仅 `unknown`（含超时）为 HTTP 504 + `error_code:"wait_timeout"`。`ScopeApplication(..., settings=None, restore_config_on_start=False, restore_timeout_s=10.0)` 默认不读取真实用户配置（默认 `config/config.json`）；`scope.main` 默认 `restore_config_on_start=True` 并与 Web 共用 `SettingsStore`；每阶段 `restore_timeout_s` 与 Web `action_timeout_s` 为两层。`GET /api/state` 与 WS `state` 增加 `restore` 只读 DTO，`phase` 含 `applying_measurements`/`applying_feedback` 等；WS 不单独推送恢复阶段变化，前端在 `applying_*` 期间有限轮询。恢复编排不新增 EventBus topic、不写配置文件（启动恢复只读配置）。

### 第二阶段接口增加范围

现有 device 命令只接受 apply、test、retry。第二阶段已增加明确的通讯测试和人工 retry 路由；retry 使用最后生效配置，不读页面草稿。request_stop/ConfigWorker.stop 仍为单向退出，没有包装成可恢复的暂停/继续按钮。

反馈已增加任务列表/完整编辑数据读取以及 create、PID/target 更新、pause、resume、remove、整批恢复的具体接口，全部经 FeedbackControl。保留 expected_pid_revision 和 expected_measurement_revision 等约束；update_target 的 `target=null` 显式移除目标，更新后 worker 暂停等待人工恢复。不得把“resume 请求成功”解释为绕过健康与人工放行要求。

### 数据流与资源上限

- 初始读取先建立订阅，再归并权威状态，避免只查状态后订阅遗漏变更；未知项显式标记，不用默认 healthy/空闲值填充。
- 每条连接保留最新待发波形，状态只合并可替代的同类快照；测量的 invalid_reasons 锁存仍由现有核心语义负责，Web 不清除反馈暂停原因。
- 波形携带原始帧来源/代次/帧号及抽取后的时间坐标；测量携带 measurement_revision、原帧身份、invalid_reasons 和平台诊断字段，不能在浏览器重算代替核心结果。
- 第一阶段显示上限暂定 4 路、每路约 2,000 点、最高 10 Hz；这是原型负载预算，不限制后台采集/测量。可见通道和显示点数在请求边界限量；先测同负载资源再调参数。
- 无法保持有界发送或持续写超时则关闭该连接，重连取新状态；不回放全部历史帧。浏览器断流提示区分“连接断开”“等待触发”“设备故障”，故障判断以 device.status 为准。
- 只监听本机回环，同源服务静态资源；写请求和 WebSocket 使用本地会话凭据与来源检查。凭据不进入 URL 日志；远程访问不在当前契约内。

### 配置、启动恢复与证据处理

设备启动参数、测量定义、反馈任务与显示偏好分开表达；由调用者明确保存草稿还是运行配置，不能在保存时偷偷把两者拼成“实际执行参数”。第一阶段提供保存当前完整配置草稿；实际生效设备摘要与版本另外显示。已提交配置不等于硬件读回。

继续读取现有 channels/device/measurements/feedback_workers 格式。用户文件存在优先读取，用户文件缺失才使用项目默认；反馈缺省段与显式空列表按既有语义区别处理。浏览器不能上传任意本机路径读写，第一阶段保存固定用户配置位置。文件系统对话框改为页面操作，不做 Qt 对话框兼容。

文件读取先产生草稿；应用采集需要独立明确操作。第二阶段启动恢复（`scope.main` 默认开启，`ScopeApplication` 默认关闭）与显式 `POST /api/config/restore` 只恢复 `measurements` 与 `feedback_workers`，不应用 device、不等待帧：完整测量快照 applied 且取得实际 revision 后才按该 revision 投递 `load_batch(expected_measurement_revision)`；测量失败/超时/取消不投递旧批次，反馈失败保留原任务，新恢复或手动反馈操作取消未投递的旧恢复；恢复的真实目标保持暂停、不创建 sender，需人工放行。导入旧配置不得丢弃暂未编辑的字段，显式清空才删除。

配置写入应避免中断造成半文件，并保留可追溯的旧格式原文件；用写入失败/损坏回读的行为验证保障，不以数据库或通用事务层替代。既有 ART 验收工具及报告格式不随前端变更任意改写；硬件日志与原始验收证据不搬成浏览器 localStorage。

## 第二、三阶段的实施边界

第二阶段按可独立操作的能力交付：设备 test/retry 与故障提示 → 完整标量/Ratio 测量 → 窗口选择/锁定/拖动/定位与通道配色 → 趋势及平台告警 → 单任务反馈完整闭环 → 其余已有目标与批量恢复。后面的能力需要前面的生效状态，不要求先生成全套抽象表单。固定窗口松开/编辑结束提交一次完整快照；选中与定位缩放的现有区别保留。

第三阶段使用固定工况记录采样配置、显示通道、测量项、反馈任务、机器和浏览器版本，对照迁移前基线。比较完整有效结果数、端到端帧龄、CPU/内存、设备打开/配置/启动次数及队列合并数；不能通过降低有效结果数声称性能改善。记录 p50/p95 和完整持续时长，物理时延须由实机测量。

开发使用前端构建工具提供热更新；硬件后端不随前端热更新重启。发布构建的静态资源由单一 Python 服务提供，不要求用户同时运行开发服务器。缺构建资源应明确报错，不启动空白界面；端口占用/服务已启动应退出并保留已有服务，不启动另一设备实例。浏览器关闭继续后台运行的产品行为应在启动提示中明确，进程退出才执行全局清理。

文档提到的回退是显式切换已知 Git 版本与对应环境，先确认设备资源已释放。没有发布双版本运行或自动降级机制；不能在故障时自动启动旧 Qt 进程。

## 本次模块边界与校验责任

工程原则以 [AGENTS](../../AGENTS.md) 为唯一入口；下表仅记录它们在本次重构中的具体落点。

运行时模块有必要，因为删除后两端启动/退出顺序会散落到 HTTP、CLI 和配置流程；Web 模块有必要，因为删除后传输、背压与编码会污染核心。通用适配器注册、第二套命令引擎、数据库仓库在当前目标下删除后需求仍完整，因此不建设。

| 校验边界 | 所保护不变量及独有故障 | 失败处理 |
| --- | --- | --- |
| 浏览器请求入口 | 外部 JSON 结构/长度可接受；本机页面身份与来源正确 | 握手/请求时拒绝畸形或越界访问；回环监听、明确来源和本地会话凭据；不在每帧重验 |
| 共享 Control / Worker | 参数业务约束、完整规格与配置实际生效 | 延续原权威检查和回执，不在前端/Web 再复制业务规则 |
| 等待和异步传输之后 | 当前代次、测量版本及命令结果没有被新状态取代 | 拒收旧显示、未知结果显式呈现；不根据缓存放行输出 |
| 真实写入及设备状态改变 | 当前硬件健康、来源/时效/测量版本和人工许可仍成立 | 保留反馈执行前检查及恢复后重新人工放行；旧会话完成不得释放新会话资源 |
| 文件持久化 | 配置完整可读取、原始证据与执行来源可追溯 | 文件格式与现有报告规则分别验证；内存完成不证明外部证据已完整写入 |

设备连接、配置、采集启停和恢复仍分层由原核心管理；修改测量窗或单次触发不重建设备。进程退出、升级或浏览器断连不能证明设备资源已释放。未知/关闭失败/未决实机占用不得自动解释为空闲；当前没有跨重启占用账本，不能声称已有自动恢复保证。若需要持久化占用恢复，应单独定义其事实来源和确认流程。

## 测试迁移与验收

先列有效用户行为和安全契约，再决定测试保留/替换/删除，不以测试数量对齐为目标。

| 类型 | 判据和范围 |
| --- | --- |
| 核心逻辑 | 保留 Mean、Ratio、PID、触发等独立算例；显示抽取用手工可判定的尖峰序列，不用生产函数生成期望 |
| 接口契约 | 对真实 HTTP/WebSocket 和 Control 的输入、回执、错误语义验证；不固定私有方法调用顺序 |
| 代表性端到端 | 浏览器配置→模拟采集→测量→编辑→保存→重启回读；后续加一条完整反馈流程，使用实际核心而非前端专用假后端 |
| 风险恢复 | 无帧故障、旧代次/旧版本、请求超时、断连、慢消费、旧恢复消息、资源关闭失败；故障注入必须实际到达目标阶段 |
| 性能回归 | 固定采样配置、可见通道数、测量数和反馈负载；比较有效结果数、端到端耗时、CPU/内存及设备生命周期操作次数 |
| 抽象能力 | 本次不新增配方框架，不虚构扩展性测试；有实际新抽象时再用新配方验证 |

阶段一必须在不安装 Qt 的环境实际启动、采集并完成保存回读；仅静态搜索不到 PyQt 不足以证明解耦。前端运行类型检查、构建和代表性浏览器流程。后端用项目离线入口选择新增测试与相邻 hardware、measurement、config、feedback-safety 或具体节点；不自动跑所有分类。完整回归按照 AGENTS 说明剩余风险、范围和成本并取得当次授权。

Qt 控件交互测试随控件删除；其中承载的测量删除、配置恢复、反馈暂停、版本清理和窗口提交行为由新端到端/契约测试接替。ART 验收工具与报告复核继续验证真实核心，必要时同步调整装配，不复制一套验收运行时。

## 契约、交付与最终删除清单

必须保留：原始验收证据、实际执行参数、数据来源、故障记录与未决硬件事项。既有用户配置和真实下游使用的 RPyC 是外部契约，破坏性变化需迁移；去 Qt 不构成删除这些契约的理由。内部 ScopeApp、ConfigManager 的窗口参数、Qt signals 和私有接口允许直接替换并同步改调用者。

最终验收要求：安装与运行无 Qt；唯一服务入口和唯一后台装配；没有 Qt UI、UIBridge、Qt 专用脚本与运行依赖；原有效能力在 Vue/后端有明确去向；文档只描述新架构，历史实现由 Git 和归档追溯。现场切换前确认资源已安全释放；回退到旧版本也不得跳过未决占用确认。

V1–V5 实施已同步更新 ARCHITECTURE、EVENTBUS/反馈规范中的现行描述、回归职责、环境/验收指南、AGENTS 与 NOW；历史 Qt 记录由 Git/归档保留。第二阶段实现已同步更新 ARCHITECTURE、EVENTBUS/反馈规范、回归职责、环境/验收指南、AGENTS、NOW 与前端 README，并通过 lead 最终复核、勾选第二阶段待办；第三阶段继续按本文更新对应规范与验收证据，未完成项不写成现状。
