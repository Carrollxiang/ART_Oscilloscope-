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

运行 [start_simulation.cmd](start_simulation.cmd) 打开 ART 示波器、DDSControl 原生面板和总时序窗口。首次运行需先准备相邻的 DDSControl 环境，再运行 [setup_native.cmd](setup_native.cmd)。

在总时序窗口点「开始 Rabi 扫描」。总程序向 ART 下发每组目标。ART 从 PD 波形计算窗口测量值，反馈给 DDS，并在达标后回报 READY。空循环、实验触发和采集都由总时序执行。

ART 使用原有的波形、Measurements、Feedback 和 MiniChart 界面。默认仿真示例为目标 Rabi 3、4、5 MHz，每组 25 个点。操作方法见 [使用说明](doc/README.md)。

## 从现有项目环境启动

在仓库根目录的 PowerShell 中运行：

```powershell
& .\.venv\Scripts\python.exe -m scope.main --mock
```

`--mock` 使用模拟采集；反馈目标若配置真实 IP，仍可产生网络发送。离线试用时保持反馈目标为空。实际设备运行、环境安装与验证步骤见 [运行指南](doc/guides/ENVIRONMENT.md)。

当前本机使用 uv 标准 venv 布局 `.venv\Scripts\python.exe`；历史 conda 环境路径见运行指南。`pyproject.toml` 的包版本与文档功能里程碑独立。
