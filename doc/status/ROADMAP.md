---
kind: reference
status: active
scope: project.roadmap
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-22"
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

## Vue 替换 Qt 方向

将 Qt 替换为 Vue，Python 核心改为唯一独立服务。第一阶段直接服务化、移除 Qt 运行依赖并交付采集测量编辑与配置回读闭环，后续补齐现有能力并完成实机验收。Qt 由 Git 历史保留，不维护双界面或内部兼容层。2026-12-22 第一阶段 V1–V5 已实现并通过集成复核（真实 Edge 浏览器隔离 mock 闭环、全新无 Qt venv 闭环与后端定向测试；第二阶段待办见 ACTIVE_TODO），具体范围与阶段标准见 [迁移方案](../project/VUE_MIGRATION_PLAN.md)。第一阶段 mock/离线/浏览器证据不替代实机验收。

## 后续推进顺序

开发分支已按迁移方案完成唯一 Python 服务与 Vue 核心闭环（V1–V5 已实现并集成复核），接下来补齐既有功能（第二阶段：ART 通讯测试/retry、完整测量/趋势/平台提醒、反馈编辑与恢复）。现场切换前仍须在获准隔离测试台采集 ART 实机证据，核对触发等待、配置回滚、断流恢复、真实目标服务和长跑表现。新的测量特征、存储和批量反馈扩展按实际需求另行安排，不借迁移新增。

完整旧阶段计划、原始版本表和历史文件树见 [旧 ROADMAP](../archive/baseline/2026-10-05_ROADMAP.md)。历史中的 FeedbackSlot、dispatch_raw 与旧测试数只解释当时状态。
