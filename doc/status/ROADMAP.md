---
kind: reference
status: active
scope: project.roadmap
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-21"
applies_to: ART Oscilloscope development direction
source: project-maintained
source_commit: 9f6e579467f81732e04765e9875fb8b0fc61c1e3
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

## Vue 替换 Qt 方向

将 Qt 替换为 Vue，Python 核心改为唯一独立服务。第一阶段直接服务化、移除 Qt 运行依赖并交付采集测量编辑与配置回读闭环，后续补齐现有能力并完成实机验收。Qt 由 Git 历史保留，不维护双界面或内部兼容层。具体范围与成本见 [迁移方案](../project/VUE_MIGRATION_PLAN.md)，执行项统一见 [ACTIVE_TODO](ACTIVE_TODO.md)。此方向不表示新架构已经实现，不替代既有实机验收。

## 后续推进顺序

开发分支先按迁移方案完成唯一 Python 服务与 Vue 核心闭环，再补齐既有功能。现场切换前仍须在获准隔离测试台采集 ART 实机证据，核对触发等待、配置回滚、断流恢复、真实目标服务和长跑表现。新的测量特征、存储和批量反馈扩展按实际需求另行安排，不借迁移新增。

完整旧阶段计划、原始版本表和历史文件树见 [旧 ROADMAP](../archive/baseline/2026-10-05_ROADMAP.md)。历史中的 FeedbackSlot、dispatch_raw 与旧测试数只解释当时状态。
