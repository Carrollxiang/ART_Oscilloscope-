---
kind: index
status: active
scope: repository.entry
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue Vue service, Qt removed, first-version local measurement history/read-only replay added, offline/browser-mock verification only
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# ART 数字示波器

基于 ART USB 采集卡的多通道数字示波器。当前 `codex/vue` 使用**独立 Python 服务**（EventBus 核心 + Starlette HTTP/WebSocket）和 **Vue 3 前端**；Qt 运行依赖、`scope/ui/` 与 Qt 专用入口/测试已删除。它提供设备通讯测试/人工 retry 与故障提示、完整标量/Ratio/窗口/趋势/平台告警、反馈完整编辑与人工放行确认、启动/显式配置恢复（仅测量+反馈，不应用设备），以及首版本地测量历史记录与独立只读回放（独立进程/端口与 `history.html`）；实机验收、性能对照与发布收敛仍未完成，见 [活跃待办](doc/status/ACTIVE_TODO.md)。

- [文档导航](doc/README.md)：按任务找到架构、接口、操作指南和历史材料。
- [当前状态](doc/current/NOW.md)：代码基线、本次定向/离线证据与待验证边界。
- [Agent 规则](AGENTS.md)：修改代码前必须遵守的架构约束。

## 安装与启动

在仓库根目录的 PowerShell 中运行。默认安装不含 Qt；前端构建产物位于 `frontend/dist`，缺资源时服务会在启动采集前明确失败：

```powershell
& .\.venv\Scripts\python.exe -m pip install -e .
cd frontend; npm ci; npm run build; cd ..
# 直接查看 30 路演示可双击 start_mock.bat，或运行下面任一模式
.\start_mock.bat                              # 临时演示，自动模拟采集
& .\.venv\Scripts\python.exe -m scope.main --mock  # 普通模拟，使用已有配置，手动应用
```

默认在浏览器打开 [http://127.0.0.1:8000/](http://127.0.0.1:8000/)。可用 `--host`（仅回环地址）、`--port` 指定监听地址和端口。

**30 路演示**使用 `start_mock.bat`（等同于 `--mock --demo-30`）。服务先恢复 28 项电压测量、2 项比值和 30 个无输出目标的反馈任务，再启动模拟采集。打开“反馈监控”即可看到“运行 30 / 30”。演示使用独立临时配置，保存的草稿在正常退出时清除，重启演示回到初始状态。演示关闭反馈 RPyC，不连接 ART，不写历史库。

**普通模拟**使用单独的 `--mock`，**硬件模式**使用 `start.bat`。这两个入口默认只恢复原配置中的 `measurements` 与 `feedback_workers`，设备保持停止。请先核对采集设置，再按需显式应用。带真实目标的任务保持暂停，不创建发送器。

普通模拟的操作顺序为编辑设备草稿 → 应用 → 查看波形 → 提交完整测量（Vpp/Vmax/Vmin/Mean/Ratio，可含平台检查）→ 选择/定位/解锁拖动窗口 → 查看趋势与平台告警 → 在反馈面板新增/编辑/暂停/人工恢复任务 → 保存配置草稿 → 显式“应用当前草稿的测量与反馈”或重启服务由启动恢复只恢复测量与反馈 → 仍需显式应用设备配置。保存草稿和配置回读不改变正在运行的设备/测量；失效、超时或断线显示结果未知并重读状态，不自动重试写请求。`resume` 回执只是人工放行请求，不表示运行或已许可；由启动/显式恢复或目标更新得到的带真实目标任务保持暂停，需人工放行；健康 ART 上直接新增的真实目标按核心既有规则运行，模拟/无输出许可/故障时保持暂停。

ART 模式只在显式应用后走原 ART 配置路径；设备页提供“测试硬件通讯”（当前草稿，不应用、不改代次/配置版本）与“重试连接”（最后生效配置，不读草稿），故障按 `incident_id` 非模态提示与去重。硬件恢复仍由 `DeviceManager`/`ConfigWorker` 在设备线程执行，失败不自动切换模拟器。实机验收、性能对照、发布交付与未关闭事项详见 [迁移计划](doc/project/VUE_MIGRATION_PLAN.md) 与 [待办](doc/status/ACTIVE_TODO.md)；本页的离线/浏览器 mock 结果不替代实机验收。

普通启动默认保留反馈 RPyC 服务（已移除 TLS、写令牌与 worker 范围限制）；`start.bat` 默认以 `--rpyc-host 0.0.0.0 --rpyc-port 18864` 开放到可信局域网，直接 `python -m scope.main` 时默认只监听 `127.0.0.1:18864`（`--rpyc-host` 可改，`--no-rpyc` 可关闭）。Web 反馈面板、启动/显式恢复与 RPyC 共用 `FeedbackControl`；RPyC 不提供创建/删除/恢复任务或输出放行。用法见 [RPyC 指南](doc/guides/FEEDBACK_RPYC.md)。

## 长期测量记录与独立回放

正式入口（`python -m scope.main`，非 `--mock`）默认在后台记录：每路生效标量/Ratio 每 5 秒（可配）汇总区间统计，每 600 秒（可配）批量写入按 UTC 自然月分库的本地 SQLite（默认目录 `~/.digital_scope/history`，可在配置顶层 `history` 中修改 `enabled/directory/interval_seconds/flush_interval_seconds`）。记录不启动采集、不应用配置、不放行输出；`--mock` 不创建、不更新任何历史库。`GET /api/state.history` 报告记录器的提交、错误、未保存与丢失范围。浏览器内存趋势继续独立工作，不等于后台历史。

回放是独立只读入口，不启动设备、反馈或实时服务，也不请求强制提交：

```powershell
cd frontend; npm run build; cd ..   # 同时产出 index.html 与 history.html
& .\.venv\Scripts\python.exe -m scope.history_viewer --directory D:\OscilloscopeHistory --port 8001
# 浏览器打开 http://127.0.0.1:8001/
```

配置、容量提示（按真实最终 schema 5s 点校准约 319 字节/点：30 路约 60.3 GB/年、50 路约 100.8 GB/年，首版不自动清理）、故障排查与离线边界见 [环境指南](doc/guides/ENVIRONMENT.md#长期测量记录与独立回放)；行为契约见 [历史记录规范](doc/specs/HISTORY_SPEC.md)，需求见[方案](doc/project/MEASUREMENT_HISTORY_PLAN.md)；前端的回放页面说明见[前端说明](frontend/README.md#独立回放测量历史)。

项目环境为仓库内 Windows venv 布局，解释器是 `.venv\Scripts\python.exe`；`pyproject.toml` 的包版本与文档功能里程碑独立，详见 [技术栈](doc/project/TECH_STACK.md)。

## 离线回归与 ART 验收

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group application
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group phase2
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group history
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group e2e-web
& .\.venv\Scripts\python.exe -X utf8 -m scripts.art_acceptance --config .\config\default_config.json
```

前五类分别覆盖无 Qt 运行时、Web 契约、第二阶段设备/反馈/恢复契约与恢复安全、长期测量记录与独立回放、真实 HTTP/WS 端到端闭环；最后一条只做配置预检，不访问 ART。实机须使用已核对的专用配置，明确指定 `--hardware` 和新的证据文件；操作步骤、报告复核与人工记录模板见 [ART 采集验收](doc/guides/ART_ACCEPTANCE.md)。浏览器闭环见 [前端说明](frontend/README.md) 的 `npm run smoke`（实时服务）与 `history.mjs`（历史回放）。

回归按[功能分类](doc/guides/REGRESSION_TESTS.md)优先定向执行；全量回归须先说明理由与范围，并取得用户明确授权。离线/模拟/TestClient 通过不等于实机或浏览器验收。
