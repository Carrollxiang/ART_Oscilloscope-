---
kind: reference
status: active
scope: project.roadmap
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: ART Oscilloscope development direction
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 路线图

本文提供演进导航与后续方向，不重复当前状态、测试总数或详细待办。当前基线见 [NOW](../current/NOW.md)，未完成项见 [ACTIVE_TODO](ACTIVE_TODO.md)。

## 已发生的功能里程碑

下表按迁移前文档与提交历史归纳；不把当时的性能或硬件验证陈述提升为新的验收。

| 阶段 | 演进 |
| --- | --- |
| v0.3–v0.5 | 从 ProcessingPipeline/Slot 设计转向 RawFrame、MeasurementProcessor 和 EventBus；原始设计只保留在归档 |
| v0.6 | FeedbackManager 共享订阅、独立 FeedbackWorker 与 PidController；命令与状态桥接 |
| v0.7–v0.7.6 | AD9910/RTMQ 发送与连接池、连接池死锁修复、反馈误差保护/趋势暂停、rearm 与 fatal 重启 |
| v0.8–v0.8.2 | 默认 CONTINUOUS、软件触发帧化、连续采集稳定性与内存/UI 修复 |
| v0.9–v0.9.1 | DAC B 通道电压反馈、负增益和负 scale 输入范围 |
| v0.9.2–v0.9.3 | 同帧比值测量与反馈、无效输入自动暂停、DAC 串口回显读取回退 |
| 2026-10-05 文档整理 | 单一导航/状态/待办，分类目录、生命周期元数据与治理校验 |
| 2026-12-03 功能增量 | 默认开启入站 RPyC 测量设定值控制，反馈命令执行回执及无采集帧状态同步；证据见 NOW |
| 2026-12-18 工作树 | 反馈输出许可、远程权限、独立消费与无效输入锁存，随后提取 DeviceManager、设备状态机、通讯测试和配置回执，增加静默断流保护、测量规格版本与投递回执 |
| 2026-12-21 工作树 | 固定测量窗口双向定位与平台同窗 Vpp 告警；硬件故障记录、统一一次自动重连、人工接管，移除模拟回退和自动重启 |
| 2026-12-19 工作树 | Qt 与 ART Task 替身端到端回归、基于测量回执的配置恢复、[实机采集与证据复核流程](../guides/ART_ACCEPTANCE.md) |
| 2026-12-22 工作树 | 第一阶段 Vue 服务化：`ScopeApplication` 独立运行时、`SettingsStore`、Starlette HTTP/WS、Vue 3 前端；删除 Qt UI/依赖/专用测试，迁出无 Qt 行为测试与 Web 端到端；证据见 NOW（离线/构建/真实 Edge 浏览器隔离 mock/干净无 Qt venv，不含实机验收） |
| 2026-12-23 工作树 | 第二阶段功能补齐：设备 test/retry 与故障提示、完整标量/Ratio 与窗口交互、趋势与平台告警、反馈完整编辑/CRUD/人工确认恢复、启动/显式配置恢复（仅测量+反馈，不应用设备、不自动放行输出）；证据见 NOW（离线/构建/项目环境与无 Qt 临时 venv 的真实 Edge 浏览器 mock；不含实机验收） |
| 2026-12-23 工作树（历史记录） | 首版长期测量记录与独立只读回放：后台记录器按 UTC 自然月分库 SQLite、定义/会话/分段/缺口与反馈/设备事件、`MeasurementStatus.specs` 与 `EventBus.subscribe(maxsize)`、独立只读查看器 `/api/history/*` 与 `history.html`、`history` 离线分类；证据见 NOW（离线/临时目录/合成数据，不含长期实机、真实磁盘故障与容量/性能验收） |

## Vue 替换 Qt 方向

将 Qt 替换为 Vue，Python 核心改为唯一独立服务。第一阶段直接服务化、移除 Qt 运行依赖并交付采集测量编辑与配置回读闭环；第二阶段补齐现有功能（设备 test/retry、完整测量/Ratio/窗口/趋势/平台告警、反馈编辑与配置恢复）；第三阶段完成实机验收、性能对照与发布收敛。Qt 由 Git 历史保留，不维护双界面或内部兼容层。2026-12-22 第一阶段 V1–V5 已实现并通过集成复核，2026-12-23 第二阶段实现落地并通过 lead 集成复核（未做现场实机验收），具体范围与阶段标准见 [迁移方案](../project/VUE_MIGRATION_PLAN.md)。离线/浏览器 mock 证据不替代实机验收。

## 后续推进顺序

开发分支已按迁移方案完成唯一 Python 服务与 Vue 核心闭环（V1–V5 已实现并集成复核），并完成第二阶段既有功能实现及 lead 离线集成复核（设备 test/retry 与故障提示、完整测量/Ratio/窗口/趋势/平台提醒、反馈编辑与启动/显式恢复）。现场切换前仍须在获准隔离测试台采集 ART 实机证据，核对触发等待、配置回滚、断流恢复、真实目标服务与人工放行、平台告警噪声与长跑表现。新的测量特征、存储和批量反馈扩展按实际需求另行安排，不借迁移新增。

## 长期测量记录与独立回放方向

首版已按[长期测量记录方案](../project/MEASUREMENT_HISTORY_PLAN.md)与[首版实现约定](../project/MEASUREMENT_HISTORY_IMPLEMENTATION.md)落地，行为契约见 [HISTORY_SPEC](../specs/HISTORY_SPEC.md)，验证边界见 [NOW](../current/NOW.md)：打通全部生效测量与反馈变化的后台记录，并交付只读取已提交数据的独立回放入口。后续重点是获准的实机长期运行、30/50 路真实负载与磁盘/容量验收、保留策略与发布交付；原始波形录制另行规划。未完成事项与验收跟踪只在[活跃待办](ACTIVE_TODO.md)维护。

完整旧阶段计划、原始版本表和历史文件树见 [旧 ROADMAP](../archive/baseline/2026-10-05_ROADMAP.md)。历史中的 FeedbackSlot、dispatch_raw 与旧测试数只解释当时状态。
