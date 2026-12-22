---
kind: index
status: active
scope: repository.entry
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-22"
applies_to: codex/vue first-stage Vue service, Qt removed, offline verification only
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# ART 数字示波器

基于 ART USB 采集卡的多通道数字示波器。当前 `codex/vue` 第一阶段使用**独立 Python 服务**（EventBus 核心 + Starlette HTTP/WebSocket）和 **Vue 3 前端**；Qt 运行依赖、`scope/ui/` 与 Qt 专用入口/测试已删除。它支持模拟采集、设备配置草稿、波形、Mean 测量编辑与配置保存回读；完整现有功能迁移和现场验收见 [活跃待办](doc/status/ACTIVE_TODO.md)。

- [文档导航](doc/README.md)：按任务找到架构、接口、操作指南和历史材料。
- [当前状态](doc/current/NOW.md)：代码基线、本次定向/离线证据与待验证边界。
- [Agent 规则](AGENTS.md)：修改代码前必须遵守的架构约束。

## 安装与启动

在仓库根目录的 PowerShell 中运行。默认安装不含 Qt；前端构建产物位于 `frontend/dist`，缺资源时服务会在启动采集前明确失败：

```powershell
& .\.venv\Scripts\python.exe -m pip install -e .
cd frontend; npm ci; npm run build; cd ..
# 模拟模式（推荐先验证；不会连接 ART 或放行真实反馈输出）
& .\.venv\Scripts\python.exe -m scope.main --mock
# 或直接运行 start_mock.bat / start.bat（使用 .venv\Scripts\python.exe）
```

服务默认只监听回环 `http://127.0.0.1:8000/`，可用 `--host`（仅回环地址）、`--port` 调整；非回环地址会被拒绝。浏览器打开页面后，先查看设备草稿，再显式点击应用；**启动不会自动应用配置或采集**。默认不输出真实反馈，第一阶段也不自动恢复 `feedback_workers`。

只写模拟闭环时：编辑设备草稿 → 应用 → 查看波形 → 提交 Mean 全量规格 → 编辑 Mean 时间窗并再次提交 → 保存配置草稿 → 重启服务后读取草稿（不自动应用）→ 再次显式应用。保存草稿和配置回读不改变正在运行的设备/测量；失效、超时或断线显示结果未知并重读状态，不自动重试写请求。

ART 模式只在显式应用后走原 ART 配置路径；硬件恢复仍由 `DeviceManager`/`ConfigWorker` 在设备线程执行，失败不自动切换模拟器。第一阶段 Web 尚不提供 ART 通讯测试/retry、完整测量/Ratio/趋势、窗口交互、平台告警弹窗和反馈编辑/真实输出操作，详见 [迁移计划](doc/project/VUE_MIGRATION_PLAN.md) 与 [待办](doc/status/ACTIVE_TODO.md)。

反馈 RPyC 服务默认保留：监听 `127.0.0.1:18864`，默认只读，写入需令牌和 worker 范围，跨主机需双向 TLS；`--no-rpyc` 可关闭。第一阶段没有通过 Web/启动配置创建反馈任务的界面，因此 RPyC 查询/写入的是控制面已有任务；完整反馈迁移属第二阶段。用法见 [RPyC 指南](doc/guides/FEEDBACK_RPYC.md)。

项目环境为仓库内 Windows venv 布局，解释器是 `.venv\Scripts\python.exe`；`pyproject.toml` 的包版本与文档功能里程碑独立，详见 [技术栈](doc/project/TECH_STACK.md)。

## 离线回归与 ART 验收

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group application
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group e2e-web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.art_acceptance --config .\config\default_config.json
```

前三类分别覆盖无 Qt 运行时、Web 契约与真实 HTTP/WS 端到端闭环；最后一条只做配置预检，不访问 ART。实机须使用已核对的专用配置，明确指定 `--hardware` 和新的证据文件；操作步骤、报告复核与人工记录模板见 [ART 采集验收](doc/guides/ART_ACCEPTANCE.md)。

回归按[功能分类](doc/guides/REGRESSION_TESTS.md)优先定向执行；全量回归须先说明理由与范围，并取得用户明确授权。离线/模拟/TestClient 通过不等于实机或浏览器验收。
