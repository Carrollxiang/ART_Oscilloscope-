---
kind: index
status: active
scope: documentation.navigation
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: repository documentation
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 文档导航

本页是文档导航唯一入口。当前状态只在 [current/NOW.md](current/NOW.md) 维护，待办只在 [status/ACTIVE_TODO.md](status/ACTIVE_TODO.md) 维护；本页不重复测试数或功能进度。

## 按任务阅读

| 任务 | 阅读顺序 |
| --- | --- |
| 首次了解项目 | [根 README](../README.md) → [NOW](current/NOW.md) → [架构](project/ARCHITECTURE.md) |
| 核对工程原则、变更边界和兼容性 | [AGENTS](../AGENTS.md) → [架构职责与校验](project/ARCHITECTURE.md) → [回归职责](guides/REGRESSION_TESTS.md) |
| 修改实现 | [AGENTS](../AGENTS.md) → NOW → 对应规范 → 代码与测试 |
| 配置环境、启动或测试 | [环境与运行指南](guides/ENVIRONMENT.md) |
| 启动 Vue/Python 服务，编辑设备/完整测量、趋势、反馈与恢复 | [环境与运行指南](guides/ENVIRONMENT.md#启动与停止) → [第二阶段可用操作](guides/ENVIRONMENT.md#第二阶段可用操作) → [前端说明](../frontend/README.md) |
| 维护回归、合并重复测试、核对保留理由 | [回归测试职责](guides/REGRESSION_TESTS.md) → [当前验证结果](current/NOW.md) |
| 运行离线端到端测试、准备 ART 实机验收和复核证据 | [ART 采集验收](guides/ART_ACCEPTANCE.md) → [当前验证边界](current/NOW.md) |
| 通过 RPyC 查询或修改反馈测量设定值 | [远程反馈控制指南](guides/FEEDBACK_RPYC.md) → [反馈规范](specs/FEEDBACK_SPEC.md) |
| 了解 RPyC 入站服务端、出站设备连接与连通性诊断 | [RPyC 出入站服务参考](guides/RPYC_SERVICES.md) → [远程反馈控制指南](guides/FEEDBACK_RPYC.md) |
| 启动 PowerMonitor 替身与 AtomPilot 离线联调 | [给 AtomPilot 的对接说明](guides/ATOMPILOT_POWER_MONITOR_HANDOFF.md) → [模拟服务启动与连接](guides/RPYC_SERVICES.md#8-atompilot-联调用-powermonitor-模拟服务) |
| 硬件恢复失败、查看日志与手动重试 | [环境指南](guides/ENVIRONMENT.md#硬件错误与人工处理) → [架构](project/ARCHITECTURE.md#硬件错误与一次恢复) |
| 修改事件与线程路由 | [EventBus 规范](specs/EVENTBUS_SPEC.md) → 架构 |
| 编辑完整测量窗口、Ratio、趋势与平台告警 | [环境与运行指南](guides/ENVIRONMENT.md#完整测量窗口与趋势) → [反馈规范](specs/FEEDBACK_SPEC.md#平台平均值诊断首版仅告警) |
| 编辑反馈任务、人工放行或执行启动/显式配置恢复 | [环境与运行指南](guides/ENVIRONMENT.md#反馈编辑与人工放行) → [反馈规范](specs/FEEDBACK_SPEC.md#配置恢复与拒绝) → [前端说明](../frontend/README.md) |
| 修改 PID、反馈命令或发送器 | [反馈规范](specs/FEEDBACK_SPEC.md) → [待办](status/ACTIVE_TODO.md) |
| 核对 Vue 替换 Qt 的范围、阶段验收与未关闭项 | [分阶段迁移方案](project/VUE_MIGRATION_PLAN.md) → [待办](status/ACTIVE_TODO.md) → [当前状态](current/NOW.md) |
| 了解长期测量记录、反馈历史与独立回放的规划 | [长期测量记录方案](project/MEASUREMENT_HISTORY_PLAN.md) → [首版实现约定](project/MEASUREMENT_HISTORY_IMPLEMENTATION.md) → [待办](status/ACTIVE_TODO.md) |
| 使用或修改长期测量记录与独立只读回放 | [历史记录规范](specs/HISTORY_SPEC.md) → [环境指南](guides/ENVIRONMENT.md#长期测量记录与独立回放) → [回归职责](guides/REGRESSION_TESTS.md#功能分类与定向入口) → [前端说明](../frontend/README.md#独立回放测量历史) |
| 查看演进与后续方向 | [路线图](status/ROADMAP.md) → 待办 |
| 整理或新增文档 | [元数据规则](governance/DOCUMENT_METADATA.md) → [ADR 0001](adr/0001-document-governance.md) |
| 查历史方案与记录 | [归档索引](archive/INDEX.md)，不作为当前实现依据 |

## 权威来源

| 问题 | 唯一现行来源 |
| --- | --- |
| Agent 架构边界 | [AGENTS.md](../AGENTS.md) |
| 项目当前状态与测试基线 | [NOW.md](current/NOW.md) |
| 系统组件、数据模型和线程分工 | [ARCHITECTURE.md](project/ARCHITECTURE.md) |
| topic、载荷和队列语义 | [EVENTBUS_SPEC.md](specs/EVENTBUS_SPEC.md) |
| 反馈生命周期、PID 与目标设备接口 | [FEEDBACK_SPEC.md](specs/FEEDBACK_SPEC.md) |
| 长期测量记录、SQLite 历史与只读回放契约 | [HISTORY_SPEC.md](specs/HISTORY_SPEC.md) |
| 文档分类、生命周期和权威 | [DOCUMENT_METADATA.md](governance/DOCUMENT_METADATA.md) |
| 活跃待办 | [ACTIVE_TODO.md](status/ACTIVE_TODO.md) |

技术栈与操作指南是 supporting 材料；实际行为由代码与可执行测试核对。规范与代码不一致时记录冲突，不按日期猜测哪个正确。

## 目录角色

```text
doc/
  README.md       文档导航
  current/        当前工作树/基线与验证边界（NOW 唯一权威）
  project/        架构与技术栈
  specs/          接口和行为规范
  guides/         可复用操作流程
  adr/            持久决策及理由
  governance/     文档维护规则
  status/         活跃待办、路线图、带日期的记录
  archive/        历史材料及索引
```

## 迁移与资源

- [2026-10-05 迁移记录](status/2026-10-05_DOCUMENT_MIGRATION.md)：迁移前旧文档的去向、核对依据与差异（历史）。
- 根目录 [requirements.txt](../requirements.txt)、[requirements-dev.txt](../requirements-dev.txt) 是安装输入，保留原位；依赖声明以 [pyproject.toml](../pyproject.toml) 为准。
- 前端构建产物位于 `frontend/dist/`（由单一 Python 服务同源托管），依赖声明以 [frontend/package.json](../frontend/package.json) 与锁文件为准；源码/构建说明见 [环境指南](guides/ENVIRONMENT.md#启动与停止)。
- 文档树当前没有非 Markdown 资源。新增 PDF、HTML 或 JSON 证据时，必须在本页登记路径、用途和解释它的文档。

维护后运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1`。归档、废弃和被替代材料不进入正常任务阅读集。
