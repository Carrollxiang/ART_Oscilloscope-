---
kind: index
status: active
scope: repository.entry
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-11-17"
applies_to: repository documentation
source: project-maintained
source_commit: a3c2e33ee3640c5d23b2782756c68735ad8ee824
---

# ART 数字示波器

基于 PyQt6、pyqtgraph 和进程内 EventBus 的多通道数字示波器，支持 ART USB 采集、测量时间窗与 PID 反馈。

- [改动总记录与使用说明](doc/README.md)：相对最初 GitHub 版本的全部本地改动、环境、操作、接口和验证结果。
- [原版本基线](doc/current/NOW.md)：此前提交的代码基线与历史证据。
- [Agent 规则](AGENTS.md)：修改代码前必须遵守的架构约束。

## 原生桌面窗口反馈仿真

双击 [start_simulation.cmd](start_simulation.cmd)，打开原 ART 示波器、DDSControl 原生面板、总时序三个独立 PyQt 窗口，无浏览器、无 LabVIEW。
ART 保留波形、Measurements、Feedback、MiniChart，并新增「实验反馈」页。
DDS 面板复用相邻 DDSControl 仓库的 ControlHub、RPyC 服务和 8 个 Profile 参数。

主控每组只发送目标 Rabi；ART 的本地检索 agent 查历史 PD 目标，使用 ART 自己的 PID 配置常开稳光后返回 READY，主控才开始扫描。
READY 确认 PD 已稳定，不代表本次原子 Rabi 已验证。实验中继续在指定亮光窗口做离散 PID，窗口之间保持 DDS 设置。
默认示例为名义 Rabi 3/4/5 MHz、每组 25 点。当前已配置，可直接启动；重建运行 [setup_native.cmd](setup_native.cmd)。
完整操作与接口统一见 [doc/README.md](doc/README.md)。

## 从现有项目环境启动

在仓库根目录的 PowerShell 中运行：

```powershell
& .\.venv\Scripts\python.exe -m scope.main --mock
```

`--mock` 使用模拟采集；反馈目标若配置真实 IP，仍可产生网络发送。离线试用时保持反馈目标为空。实际设备运行、环境安装与验证步骤见 [运行指南](doc/guides/ENVIRONMENT.md)。

当前本机使用 uv 标准 venv 布局 `.venv\Scripts\python.exe`；历史 conda 环境路径见运行指南。`pyproject.toml` 的包版本与文档功能里程碑独立。
