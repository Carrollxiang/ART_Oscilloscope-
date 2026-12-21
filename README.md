---
kind: index
status: active
scope: repository.entry
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-21"
applies_to: repository documentation
source: project-maintained
source_commit: 9f6e579467f81732e04765e9875fb8b0fc61c1e3
---

# ART 数字示波器

基于 PyQt6、pyqtgraph 和进程内 EventBus 的多通道数字示波器，支持 ART USB 采集、测量时间窗与 PID 反馈。

- [文档导航](doc/README.md)：按任务找到架构、接口、操作指南和历史材料。
- [当前状态](doc/current/NOW.md)：代码基线、测试证据和待验证边界。
- [Agent 规则](AGENTS.md)：修改代码前必须遵守的架构约束。

## 从现有项目环境启动

在仓库根目录的 PowerShell 中运行：

```powershell
& .\.venv\Scripts\python.exe -m scope.main --mock
```

`--mock` 和硬件故障回退的模拟帧可用于显示和测量，禁止向真实反馈设备发送调整。启动或文件恢复的真实目标、换目标、重建或故障恢复后的反馈任务先暂停。核对采集来源、读数、设定值和目标设备后，在对应反馈卡片点「恢复」。显式 `--mock` 还会拒绝硬件配置和通讯测试。

ART 采集进度超时时，状态栏提示「静默断流」，真实反馈暂停。当前会话恢复出帧后可继续查看数据，真实输出仍需手动恢复。测量面板会显示编辑、删除和加载的应用回执，趋势图按已生效的规格更新。

设备页区分编辑草稿、命令回执和运行配置。硬件失败先记录日志并自动重连一次，再次失败后停止恢复并提示人工处理，不回退模拟器或自动重启。配置应用失败后的一次恢复使用原生效配置，新配置未应用。恢复采集后真实反馈仍需手动放行；设备页可使用最近生效配置重试连接。已连接 ART 时，通讯测试等待当前设备的新帧。详见 [运行指南](doc/guides/ENVIRONMENT.md#硬件错误与人工处理)。

反馈 RPyC 默认在 `127.0.0.1:18864` 只读。写入需令牌和各 worker 的允许范围，跨主机需双向 TLS。远程改值保留误差保护。`--no-rpyc` 可关闭入站服务。迁移步骤见 [RPyC 指南](doc/guides/FEEDBACK_RPYC.md)。

项目环境为仓库内 Windows venv 布局，解释器是 `.venv\Scripts\python.exe`（生产机实测 Python 3.10.0）；`pyproject.toml` 的包版本与文档功能里程碑独立，详见 [技术栈](doc/project/TECH_STACK.md)。

## 离线回归与 ART 验收

```powershell
& .\.venv\Scripts\python.exe -X utf8 -m scripts.run_offline_tests --group foundation
& .\.venv\Scripts\python.exe -X utf8 -m scripts.art_acceptance --config .\config\default_config.json
```

上面分别运行基础模块的定向离线回归和配置预检，均不访问 ART。第二条命令使用项目配置演示计划输出。实机须使用已核对的专用配置，明确指定 `--hardware` 和新的证据文件。操作步骤、报告复核与人工记录模板见 [ART 采集验收](doc/guides/ART_ACCEPTANCE.md)。

回归按[功能分类](doc/guides/REGRESSION_TESTS.md)优先定向执行；全量回归须先说明理由与范围，并取得用户明确授权。
