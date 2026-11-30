---
kind: index
status: active
scope: documentation.navigation
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-11-29"
applies_to: local changes since ART 46d3370 and DDSControl 5858b62
source: project-maintained
source_commit: 46d33708d5c8267488481cdc1233925c18a3a5e3
---


# ART 示波器、DDS 与总时序

这份文档记录从 GitHub 下载原项目以后，在本机做过的修改、使用方法和验证结果。ART 的本次更新集中在 `art-window-feedback` 分支，DDSControl 的环境配置另在本页记录。

**目前可运行的是软件仿真。** 真实 USB3136A-D0、远端 DDSdef 和实验 TTL 时序尚未完成联调。下面先介绍怎么使用，再说明相对原版的变化；完整技术记录在文末展开查看。

2026-11-27：用户选择 DDS 原版网页，已以模拟设备启动原服务：[DDS 控制台](http://127.0.0.1:18867/)（RPyC 端口 18868）。当前 ART“网页联动仿真”通过 ART 侧适配器连接同一个模拟服务；发送 0.8 V 目标后，ART 实测约 0.806 V，网页设备 0443 / Profile 0 的幅度随 PID 更新，验证后已保持。没有修改 DDS 代码，网页关闭不会停止其后台服务。

本机已打开 ART 仿真和虚拟时序，它们连着 DDS 原版网页的模拟服务。单独启动时，[start_art_simulation.cmd](../start_art_simulation.cmd) 使用内置模拟 DDS。要连上运行于 18867 / 18868 的原版模拟服务，请在 ART 仓库运行 `& .\.venv\Scripts\python.exe -m scope.simulation.art_only --web-dds`。网页选设备 0443、Profile 0 可查看反馈幅度。

## 用不同功率扫描 Rabi

先打开 ART 仿真，再双击 [start_virtual_sequence.cmd](../start_virtual_sequence.cmd)。保留默认的 **0.432、0.768、1.200 V** 和 **80 MHz**，点击“开始 Rabi 扫描”。每档功率各扫 25 个点，脉冲时长为 0～0.8 μs。三条曲线的横轴是脉冲时长，纵轴是模拟原子存活率。表格保留每档的空循环次数、达标时的 PD 读数和已完成的扫描点数。

**每换一档功率，先跑空循环。** 主控发给 ART 一个 PD 目标，然后重复触发实验循环中用于稳光的亮光阶段。空循环不执行扫描用的 Rabi 脉冲，也不生成原子数据。ART 每次只在 `m18`（CH5、96–103 ms、平均电压）读取一次 PD，按需更新 DDS 幅度。两次触发之间关模拟光门，保留幅度。

**至少三次连续有效空循环落在容差内，ART 才允许该组开始扫描。** 默认示例容差为 ±0.010 V，最短达标时长为 0.2 s，最后一帧须在 0.3 s 内，准备总时限为 10 s。偏出容差会把连续达标计数清零。扫描点仍在同一个亮光窗反馈，窗外维持 DDS 幅度。完成或停止时关光门、暂停更新并保留幅度设定。

这个示例直接给 PD 目标，用固定 DDS 频率比较不同光功率。按目标 Rabi 查历史 PD 的入口也使用空循环准备。两种入口都在准备、切换到扫描以及每次触发前核对测量配置。准备超时、失去采样或发送失败时，ART 停止反馈，并报告模拟光门是否确认关闭。示例中的 1 V 对应 1 mW 是仿真假设；原子存活率来自本地模型。

### 2026-11-29 桌面验证

使用 ART 原界面、独立虚拟时序和 DDS 原版模拟服务，按默认设置完成三组扫描。

| PD 目标 | 达标时的 PD | 空循环 | 扫描点 |
| --- | --- | ---: | ---: |
| 0.432 V | 0.439 V | 35 | 25 |
| 0.768 V | 0.761 V | 29 | 25 |
| 1.200 V | 1.197 V | 22 | 25 |

三组共 75 点。空循环次数取决于起始幅度和测量结果，第一轮从零幅度起步时，第一组跑了 48 次。结束时 ART 确认模拟光门关闭，幅度保持。ART 的“扫描窗反馈”显示当前启动以来的累计次数，每组单次运行的数字看时序表格。

ART 全量测试 347 项通过。覆盖空循环与 0 μs 扫描点分别计数、失稳后重计、过期样本拒绝放行、窗口错误和断采样故障。

<details>
<summary>历史验证：改用空循环之前的单档仿真</summary>

| 我怎么模拟 | ART 怎么处理 |
| --- | --- |
| 把 `m18` 起点从 96 ms 改成 95 ms，再发目标 | 提示恢复 CH5 的 96–103 ms 电压平均值；DDS 写入 0 次。 |
| 恢复正确窗口，发送 0.800 V、80 MHz | 等到 PD 连续达标 0.25 s 后给出 READY，当时读数 0.808 V。随后跑完 0、0.2、0.4 μs 三点，PD 分别为 0.807、0.806、0.804 V。结束后光门关闭，DDS 保持幅度设定。 |
| 停止采样，再发目标 | 约 1.1 s 后暂停反馈，撤销扫描许可，报告“采集数据超过 1 秒未更新。光门已确认关闭”。 |
| 再模拟一次断采样，并让模拟光门拒绝关闭 | 暂停反馈，撤销扫描许可，报告“光门状态未知”。 |
| 在桌面打开 ART 和虚拟时序，在自己的 Chrome 打开 DDS 原版网页，再按“发送并开始” | 以 0.800 V、80 MHz 跑完 8 个点。时序窗口显示“已完成，DDS 保持输出”。ART 确认模拟光门关闭，最后一个点的 PD 约为 0.798 V。 |

</details>

## 快速开始

下面是按历史 Rabi 记录查表的入口，使用三个独立的 Qt 窗口。使用 DDS 原版网页时，保留原服务运行，选择上面的独立时序示例。

1. 打开 `D:\示波器+DDS\ART_Oscilloscope-`，双击 [start_simulation.cmd](../start_simulation.cmd)。
2. 程序会打开三个独立窗口：**ART 示波器**、**DDS 模拟控制**和**总时序**。
3. 在总时序窗口输入 `3,4,5`（目标 Rabi 频率，单位 MHz），点击“开始 Rabi 扫描”。
4. 观察每组稳光、扫描进度和曲线；完成后可在总时序窗口导出 CSV。关闭总时序窗口会结束整个仿真。

这三个目标是当前单路仿真自带的示例。若出现缺少环境或 DDS 模块的提示，运行同目录的 [setup_native.cmd](../setup_native.cmd) 后再启动。已有程序运行时需要重启才能加载新修改；请先保存你正在编辑的内容。

## 三个窗口分别做什么

| 窗口 | 用途 |
| --- | --- |
| ART 示波器 | 保留原来的波形、多个测量窗口、Feedback 和 MiniChart；“实验反馈”页显示稳光状态和操作。 |
| DDS 模拟控制 | 使用 DDSControl 的模拟设备，可查看和编辑 Profile；ART 管理输出时不能同时手动应用。 |
| 总时序 | 发送目标 Rabi，等待 ART 稳定后扫描脉冲时长，显示结果并导出 CSV。 |

反馈 Worker 的添加和编辑窗口支持**鼠标悬停说明**：鼠标停在参数名或输入框上片刻，会出现参数解释。该功能在 2026-11-18 加入，旧的运行进程需要重启。

## 实验流程是怎样的

```text
主控发送目标 Rabi
        ↓
ART 查询对应的 PD 目标和测量窗口
        ↓
主控重复触发空循环，ART 在亮光窗稳光
        ↓
PD 稳定后返回 READY，主控开始扫描
        ↓
实验亮光窗口进行离散反馈；窗口之间保持 DDS 输出
        ↓
切换 Rabi 条件，重新跑空循环至达标
```

READY 只表示 PD 达到历史设定，**不代表这次的实际 Rabi 已经通过原子实验验证**。PID 有死区：误差落入死区时跳过本次调整；之后再次偏离，反馈仍会继续。

## 相比原版本改了什么

| 部分 | 原版本已有 | 本次本地改动 |
| --- | --- | --- |
| ART | 测量窗口、离散 PID、反馈界面 | 增加实验反馈页、窗口授权、组前稳定和悬停说明。 |
| DDS | 设备控制逻辑和 RPyC 服务 | 复用原代码，增加无需 LabVIEW 的独立模拟控制面板。 |
| 主控 | 无本次 Rabi 扫描仿真 | 增加独立总时序窗口和“发送目标 → 等待稳定 → 扫描”流程。 |
| 历史记录 | 参考项目已有目标 Rabi 对应的记录 | 增加本机单路记录查找，以及对参考项目双路记录的只读查询。 |
| 环境 | 原有启动脚本和依赖配置 | 用 uv 配置环境，增加仿真安装与启动脚本。 |

历史记录按目标频率**精确匹配**；没有记录时不会自动猜测或插值。现在运行的演示使用单路记录。参考项目保存了 420 nm 和 1013 nm 两路 PD 电压，但还缺少它们对应的 ART 通道、时间窗和标定，因此尚未接入双路闭环。

比较基线是最初检出的 ART `46d3370` 和 DDSControl `5858b62`，不是 GitHub 当前最新版本。原版本已有的多窗口监控、比值测量、PID 死区及 RPyC 服务不算作本次新增。

## 已验证到什么程度

- **本机仿真：**此前完成 3 组、共 75 点扫描，记录了 3 次组前稳光和 75 次窗口反馈。
- **程序测试：**ART 此前完整回归 343 项通过；之后的参数提示改动又运行了相关测试，58 项通过。
- **历史查询：**参考项目已有的 7 个目标记录与原查询结果比对一致；仅验证读取，没有运行双路控制。
- **硬件：**ADI 软件和 DLL 曾完成安装及加载检查，当时没有识别到 AD9910 板卡。ART 系列软件和手册已下载，记录显示当时尚未安装 ArtDAQ；这些不是近期重新检查的状态。

## 接下来还需要做什么

1. 为参考项目的两路 PD 绑定 ART 通道和测量时间窗，校准电压与实际光功率的关系。
2. 安装和配置 ART 采集驱动，确认 USB3136A-D0 的设备名、接线和采集。
3. 核对另一台电脑上的 DDSdef 接口、频率与幅度单位，再接入真实设备。
4. 连接实验主控与 TTL，验证稳光、扫描窗口、故障和延迟；扫描后拟合实际 Rabi，再决定是否更新标定记录。

## 详细记录

下面按主题折叠保存完整的操作、代码差异和证据。点击标题可以展开；所有本次说明继续维护在本文件中。

<details>
<summary>版本对比</summary>

## 版本对比

| 仓库 | 本地目录 | 最初 GitHub 基线 |
| --- | --- | --- |
| ART_Oscilloscope- | `D:\示波器+DDS\ART_Oscilloscope-` | `46d33708d5c8267488481cdc1233925c18a3a5e3` |
| DDSControl | `D:\示波器+DDS\DDSControl` | `5858b6266d4f34affd45e9e958a1a40541702217` |

本页以表中的初始提交为对比基线。本次 ART 更新涵盖仿真、空循环稳光、窗口反馈、Rabi 扫描和使用说明。`D:\基态里德堡虚拟机Agent` 仅作为模型与历史查询参考，没有修改其预设文件。

| 范围 | 最初版本 | 当前本地版本 |
| --- | --- | --- |
| ART 环境 | 启动脚本混用旧 conda 路径和 venv 路径 | uv、Python 3.11 x64，脚本以自身目录定位环境 |
| DDS 环境 | 独立仓库保留原实验工程的包导入路径，缺少独立打包配置 | 增加 uv 打包、Python 3.11 x86 环境和 DLL 查找适配 |
| ART 界面 | 已有波形、Measurements、Feedback、MiniChart | 保留原界面，新增精简的“实验反馈”页 |
| DDS 界面 | 已有 Web/RPyC 服务与设备管理代码 | 复用原服务逻辑，新增 PyQt 的 8 Profile 面板，无 LabVIEW |
| 总时序 | 没有本轮跨 ART/DDS 的 Rabi 扫描仿真 | 独立窗口发目标 Rabi、等 READY、扫脉冲时长、画曲线、导出 CSV |
| 反馈调度 | 测量项驱动 PID，已有死区、错误保护、暂停等机制 | 增加组前空循环稳光、窗口授权、组内离散反馈和窗口之间保持 |
| 标定检索 | 没有主控目标 Rabi → ART 历史 PD 的准备接口 | 增加精确查表、测量窗核对、PD 稳定握手和来源记录 |
| 离线验证 | 原示波器测试与独立 DDS 服务测试 | 增加跨组件仿真、窗口反馈、Rabi 模型及历史查询回归 |

比值测量、DAC 读取回退、原始 RPyC 服务、原 ART 多窗口测量都已存在于初始代码，不记作本次新增。早期本地曾做过 Web 仿真和整点冻结方案，按用户反馈已退出默认入口；旧文件仍保留作回归参考。

</details>

<details>
<summary>环境与启动</summary>

## 环境与启动

### 日常启动

双击 [start_simulation.cmd](../start_simulation.cmd)。它打开 ART、DDS、总时序三个独立顶层窗口，不启动浏览器或 LabVIEW。三个窗口共用一个 Qt 进程，采集、控制和时序在后台线程运行，进程内外接口仍通过 EventBus/RPyC 分层。

仿真 RPyC 服务只绑定 `127.0.0.1`，端口动态分配，保存到 `.venv/native-session.json`。原 ART 的真实反馈目标不会自动载入；仿真入口禁用真实设备诊断和配置加载。

### 重建原生仿真环境

保持两个仓库相邻，运行 [setup_native.cmd](../setup_native.cmd)，等价命令如下：

```powershell
Set-Location -LiteralPath 'D:\示波器+DDS\ART_Oscilloscope-'
uv sync --python 3.11 --all-extras
uv pip install --python .venv/Scripts/python.exe --no-deps -e ../DDSControl
& .\.venv\Scripts\python.exe -m scope.simulation
```

本机已配置 ART Python **3.11.18 x64**。DDS 包以 editable 方式安装到 ART 环境，保留 `devices.generators.adiclockevals` 导入路径。再次执行 `uv sync` 后，需要重做上面第二条安装命令；直接执行 `setup_native.cmd` 可一起完成。

原生仿真不加载 AD9910 的 32 位 USB DLL。相邻 DDS 仓库另有 Python **3.11.18 x86** 环境，供独立服务及官方 DLL 使用，两套环境不能混用。

### DDS 独立环境

```powershell
Set-Location -LiteralPath 'D:\示波器+DDS\DDSControl'
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_env.ps1
```

已安装 NumPy、Tornado、RPyC、PyUSB、pytest，并新增 `pyproject.toml`、`.python-version`、`uv.lock`。本机当时缺少系统级 x86 VC++ 运行库，从已有的 `D:\Daheng Imaging\GalaxySDK\APIDll\Win32` 复制 Microsoft 签名有效的 `msvcp140.dll`、`vcruntime140.dll` 到 DDS `.venv/runtime`，通过 `dds_runtime.pth` 仅为该环境注册 DLL 目录。

重建后仍缺运行库时，可对 `setup_env.ps1` 添加 `-RuntimeDir 'D:\Daheng Imaging\GalaxySDK\APIDll\Win32'`。脚本检查 Microsoft 签名与 x86 架构，不替换系统 DLL。

### 原入口与旧入口

| 入口 | 用途 |
| --- | --- |
| `ART_Oscilloscope-/start_simulation.cmd` | 当前三个原生窗口的完整本机仿真 |
| `ART_Oscilloscope-/start_mock.bat` | 原示波器的模拟采集，未接本轮总时序；若手动配置真实反馈目标，仍可能发送网络命令 |
| `ART_Oscilloscope-/start.bat` | 原示波器设备入口，不作为本轮仿真入口 |
| `DDSControl/control_service/start_mock.cmd` | 保留的旧 Web 模拟服务：HTTP 18867、RPyC 18868，仅本机监听 |
| `DDSControl/control_service/start_web.cmd` | 原 DDS 真机 Web 服务；先检查缺失模块，不是当前原生仿真入口 |

旧 Web 服务的模拟设备为 `0443`、`0422`，配置放在 DDS `.venv/mock-config`。关闭网页不会停止服务，需要在其启动终端停止。本轮日常使用 `start_simulation.cmd` 即可。

</details>

<details>
<summary>操作说明</summary>

## 操作说明

### 总时序

1. 输入目标 Rabi，例如 `3,4,5` MHz，设置每组点数和脉冲终点。默认每组 25 点、0～0.8 μs。
2. 点击“开始 Rabi 扫描”。主控只向 ART 发送目标 Rabi，不计算 PD 目标或直接写 DDS 幅度。
3. ART 查兼容历史记录并确认测量窗。每组先由主控触发空循环，ART 在亮光窗执行 PID。连续达标且数据新鲜后返回 READY。
4. 主控获得该组许可，扫描脉冲时长。每点指定的亮光窗口采集完成后，ART 做一次离散反馈并确认 DDS 写入完成，再处理后续实验点。
5. 同组各点之间保持 DDS 设定；换到新的 Rabi 条件时，重新跑空循环。
6. 完成或停止后关门控、暂停反馈、保留幅度；退出整个仿真会尝试置零。关闭总时序窗口结束仿真，单独关闭 ART/DDS 只隐藏对应窗口。
7. 完成后可导出 CSV；自动结果文件为 ART `.venv/native-results.json`。记录和 CSV 写盘都在后台线程。

### ART“实验反馈”页

默认只显示四行：状态/Rabi、频率与 PD 目标、三个操作按钮、当前 PD 读数、空循环次数和扫描窗反馈次数。电压保留三位小数。历史记录编号、测量项和解释文字放在默认折叠的“详情”内；故障和命令错误直接显示。

| 操作 | 行为 |
| --- | --- |
| 空循环稳光 | 使用面板的频率与 PD 目标，重复触发虚拟空循环；达标后可点“窗口反馈”接收主控实验触发 |
| 窗口反馈 | 稳定后切到指定窗口反馈，等待主控实验触发 |
| 保持输出 | 暂停调节并关闭模拟光门，保留 DDS 幅度设定 |
| 详情 / 收起 | 展开或折叠测量窗口、历史记录及状态原因 |

总时序运行时统一管理相关操作。参数框是手动准备输入；下方“目标”表示 ART 当前已接受的目标，修改输入框尚未执行时，两者可以不同。

现有示例反馈项为 **m18 / CH5 / 96–103 ms / Mean**，代码中通道编号为 4。其他原测量窗口继续用于监控。`1 V = 1 mW` 仅是当前单路仿真的标定；它不代表真机 PD 的换算关系。

### DDS 窗口

复用原 DDSControl 的 `ControlHub`、`FakeDeviceManager` 和 `AD9910RPyCService`，增加原生 PyQt 面板查看/编辑两个模拟设备的 8 个 Profile。频率单位 MHz，相位单位 π，幅度为 0～1。ART 管理输出时禁用手动应用，避免主控和面板同时修改同一输出。

### 死区与保持

原 PID 的死区并不等于永久停机。当前窗口模式在死区内跳过本次调节，后续有效窗口偏离时继续反馈。暗窗和未授权阶段不会推进 PID 历史或补偿光强，暗窗造成的无效比值也不会误暂停反馈。真正的发送失败、无效反馈或稳定超时仍报告故障。

**空循环和扫描共用同一个亮光窗。** 每个有效窗口采一次、按需调一次；在两次有效窗口之间保持幅度。

</details>

<details>
<summary>主控接口</summary>

## 主控接口

RPyC 让 Python 程序通过网络调用远端 Python 服务的方法，底层仍使用 socket；socket 提供字节连接，RPyC 负责方法调用、参数和结果传输。本机仿真也走真实的 loopback RPyC，后续真机需核对远端 DDSdef 的实际契约。

| ART 动作 | 参数 | 返回或用途 |
| --- | --- | --- |
| `prepare_rabi` | `target_rabi_mhz` | 返回接收确认、generation、选中的 preparation；此时不保证已稳定 |
| `blank_cycle` | `generation` | 触发一轮空循环，返回 PD 读数、累计次数、连续达标次数和 `ready` |
| 状态查询 | `ArtClient.status()` | 读取 `ready`、实测 PD、`pd_span_v`（峰峰波动）、`stable_for_s`、`sample_age_s`、`gate_state`、`gate_error` 及故障原因 |
| `window_mode` | `generation` | 再次核验本组稳定与数据新鲜度，进入窗口反馈 |
| `cycle` | `generation, pulse_us` | 触发虚拟实验点，等待采集及对应帧 DDS 反馈完成 |
| `hold` / `off` | 可选 `generation` | 保持或置零，并关闭模拟光门 |
| `set` | `PowerIntent` 字段 | 直接设置频率和 PD 目标，等待主控触发空循环 |

从 ART 仓库及其环境中调用：

```python
import json
from pathlib import Path
from scope.simulation.lab import ArtClient

port = json.loads(Path('.venv/art-only-session.json').read_text())['art_port']
with ArtClient(port) as art:
    accepted = art.command('prepare_rabi', target_rabi_mhz=5.0)
    generation = accepted['generation']
    try:
        status = accepted
        while True:
            if status['generation'] != generation or status['state'] == 'fault':
                raise RuntimeError(status['reason'])
            if status['ready']:
                break
            status = art.command('blank_cycle', generation=generation)
        art.command('window_mode', generation=generation)
        for pulse_us in [0, .1, .2, .3]:
            result = art.command('cycle', generation=generation, pulse_us=pulse_us)
    finally:
        # generation 防止旧主控覆盖之后接管输出的新请求。
        art.command('hold', generation=generation)
```

同一时刻只由一个主控调度。直接发 PD 目标或按 Rabi 查历史时，READY 都表示 PD 已稳定到本组目标。实际原子 Rabi 仍需扫描验证。状态过期、目标更换、暂停或进入扫描阶段后，准备许可失效。网络超时后，应重新查询 ART 的状态再决定下一步。

内部 `power.command` 使用结果 Future，队列容量 16，未执行命令约 2 秒过期，RPyC handler 最多等待 6 秒；`power.status` 发布阶段、目标、实测、来源和计数。阶段配置仍走 `config.change` / `ConfigWorker`。UI 只发命令和显示结果，测量属于 `MeasurementProcessor`，PID 属于 `PidController`，反馈调度属于 Manager/Worker。

</details>

<details>
<summary>历史记录查询</summary>

## 历史记录查询

### 当前可执行的单路历史库

[RabiPreparationAgent](../scope/runtime/rabi_preparation.py) 在 ART 后台按目标和光路 context 精确匹配，不调用大模型，不参与每帧 PID。历史库是 [native_rabi_history.json](../scope/simulation/data/native_rabi_history.json)，源证据为 [native_rabi_history_scan.json](../scope/simulation/data/native_rabi_history_scan.json)，每组带来源 SHA256 与 record_id。

| 目标标签 | PD 目标 | 测量窗口 |
| --- | --- | --- |
| 3 MHz | 0.432 V | m18 / CH5 / 96–103 ms / Mean |
| 4 MHz | 0.768 V | 同上 |
| 5 MHz | 1.200 V | 同上 |

这些是本机已完成扫描的历史准备条件，尚未通过拟合认证实际 Rabi，所以 `rabi_verified=false`。查询结果包含 PD 目标、窗口、RF 频率、稳定条件与证据；**不包含 PID 的 Kp/Ki/Kd**，增益由 ART 管理。4.5 MHz 等缺失目标、未完成记录、光路/测量窗不匹配或无效数值都会拒绝本次准备，不自动插值或猜测。

### 基态里德堡虚拟机的真实查询规则

已阅读 `D:\基态里德堡虚拟机Agent\atomvm\presets.py`、相关校准代码及 `outputs/presets.json`。原 `PresetStore.get(target)` 将目标转成 `f"{float(target):g}"`，精确读取 `presets[key]`，要求模型 `atomic_setup_id` 一致、记录 `status=validated`，并校验保存的执行器参数。成功验证后只更新对应目标，失败或中止不会覆盖旧的成功配置。`latest_calibration.json` 只是最近报告指针。

本仓库新增的 `ReferencePresetReader` 只读提取两路 PD 电压、RF 和历史拟合值，不修改源文件，也不直接恢复历史执行器输出：

```python
from scope.runtime.rabi_preparation import ReferencePresetReader

reader = ReferencePresetReader(
    r'D:\基态里德堡虚拟机Agent\outputs\presets.json',
    'rb87-clock-420-1013-10G-IRground-v2',
)
record = reader.get(2.5)
blue_target_v = record['pd_targets']['blue_420']['target_v']
ir_target_v = record['pd_targets']['ir_1013']['target_v']
```

2026-11-17 核对的 2.5 MHz 记录：420 nm PD **0.5888851868 V**、1013 nm PD **0.5468931460 V**、RF **78.5202386357 MHz**、历史拟合 Rabi **2.5198042255 MHz**；记录标明软件仿真。现有 1/2/2.2/2.5/3/5/6 MHz 共 7 个目标均与原查询结果比对一致。

该项目的 PD 电压是当次成功标定时保存的读数，可供 ART 作为稳光参考；文件没有 ART 通道/时间窗，也没有 PID 增益。适配器因此返回 `measurement=None`、`requires_art_window_mapping=true`、`ready=false`。

参考项目调节两束光，当前桌面演示固定 1013 nm、只调 420 nm，PD 标定也不同。因此两路参考记录尚未用于当前单路控制；需要先补齐两路 MeasurementSpec 与光路标定，不能只按相同 Rabi 数字直接套用。

</details>

<details>
<summary>代码改动</summary>

## 代码改动

下列路径相对 ART 仓库，DDS 例外单列。文件状态完整清单在本页末尾；新增的未跟踪文件也计入本次改动。

| 文件或模块 | 改动与目的 |
| --- | --- |
| `.python-version`、`uv.lock`、`pyproject.toml` | 固定 uv 环境，纳入模拟静态资源和模型/历史 JSON |
| `activate_env.bat`、`start.bat`、`start_mock.bat` | 改为当前目录及标准 venv 解释器路径 |
| `setup_native.cmd`、`start_simulation.cmd` | 安装相邻 DDS 包并启动三个原生窗口 |
| `scope/main.py` | 增加 `simulation_dds_port` 注入原 ScopeApp；保留原 UI，接入窗口设备、反馈和后台状态桥接 |
| `scope/model/__init__.py`、`scope/runtime/fitted_snapshot.py` | 增加帧中的反馈窗口和允许反馈测量项元数据；None 兼容原采集，空授权仅监控 |
| `scope/runtime/measurement_processor.py` | 线程安全获取测量规格；只有完全落在亮光窗内的测量可反馈，比值要求两个源均获授权 |
| `scope/runtime/pid_controller.py` | 增加目标更新/重置入口，新目标可清理旧积分历史 |
| `scope/io/feedback_manager.py`、`feedback_worker.py` | 支持受控 Worker 注入、更新设定值、只刷新监控而不调节；先检查窗口授权，避免暗窗误暂停 |
| `scope/io/ad9910_sender.py` | 远端显式返回 False 时作为失败，兼容原接口 None 返回 |
| `scope/io/power_control.py` | 目标渐变、连续稳定判定、数据新鲜度、超时、取消、输出限幅与串行控制 |
| `scope/io/window_power.py` | 空循环准备和扫描共用窗口反馈，按连续达标次数和样本新鲜度放行 |
| `scope/io/window_runtime.py` | RPyC 请求经 EventBus 执行；配置确认、历史查询、空循环和扫描点触发确认；Hz→MHz 适配 |
| `scope/runtime/rabi_preparation.py` | 主控目标请求校验、本机历史查表和参考项目只读查询 |
| `scope/ui/main_window.py`、`ui_bridge.py`、`panels/feedback_panel.py` | 仿真窗口关闭策略、状态桥接、展示暂停原因/跳帧计数 |
| `scope/ui/panels/power_stage_panel.py` | 实验反馈操作面板；四行主视图、折叠详情、三位小数、故障直显 |
| `scope/simulation/native.py`、`__main__.py` | 默认原生入口、独立主控、Rabi 曲线、结果与 CSV 后台写盘；表格列宽随窗口伸展 |
| `scope/simulation/vendor_dds.py`、`window_device.py`、`window_sequence.py` | 原 DDS 服务适配、多通道触发帧、每组稳光/每点窗口反馈的时序 |
| `scope/simulation/pd_sequence.py`、`pd_master.py` | 独立多功率 Rabi 时序、空循环计数、组间比较曲线 |
| `scope/simulation/plant.py`、`rydberg.py`、`data/*.json` | 虚拟光路、七能级模型参数、历史记录及来源证据 |
| `scope/simulation/art.py`、`dds.py`、`lab.py`、`sequence.py` | 早期仿真服务及共享命令/客户端/时序基础；部分仍被原生入口复用 |
| `scope/simulation/dashboard.py`、`static/*` | 早期 Web UI 保留作旧实现参考，不是当前默认入口 |
| `tests/test_power_control.py`、`test_power_simulation.py`、`test_window_feedback.py` | 准备/稳定/保持/错误路径与原 ART、DDS 的窗口反馈闭环回归 |
| `tests/test_rydberg_simulation.py`、`test_rabi_preparation.py`、`test_ad9910_sender.py` | 原子模型、精确查询/READY/非法记录，以及显式拒绝发送回归 |
| `AGENTS.md`、根 `README.md` 与 `doc/` | 说明本地增量和验证边界；按用户要求把操作与变更集中到本页 |

DDSControl 的本地改动：

| 文件 | 改动 |
| --- | --- |
| `.python-version`、`pyproject.toml`、`uv.lock` | 32 位依赖环境和原包名的独立安装配置 |
| `setup_env.ps1` | uv 安装、可选 x86 运行库签名检查、仅环境内 DLL 路径注册、导入验证 |
| `adi_dlls.py`、`adiclockeval.py` | 配套加载两个 ADI x86 DLL，支持 `AD9910_DLL_DIR` 覆盖与官方目录回退 |
| `control_service/start_web.ps1`、`start_mock.cmd` | 修正独立仓库根目录，优先本地解释器，增加 fake 模式与本机绑定 |
| `control_service/native.py` | 新增 PyQt 设备/Profile 面板，读写通过原 ControlHub 队列，后台执行并显示结果 |
| `LOCAL_SETUP.md` | 原环境记录已汇入本页，原路径保留导航 |

### 数据与控制路径

```text
总时序 → RPyC prepare_rabi → ART 后台查历史 PD/窗口
                              ↓
               主控触发空循环 → 亮光窗 PID 稳光 → READY
                              ↓
总时序实验触发 → RawFrame → MeasurementProcessor → FittedSnapshot
                                ├─ 原 ART 波形/测量/MiniChart
                                └─ 获授权窗口 → FeedbackWorker/PID → RPyC → DDS
未授权阶段、两次触发之间：保持 DDS 设定
```

原子模型沿用参考项目的七能级参数，固定 1013 nm 80 mW。Rabi 脉冲以虚拟微秒时间传播，统计为聚合二项计数，没有相机像素模型；示波器波形中的毫秒亮光段是实验阶段示例，不代表 Windows 具有微秒实时输出能力。

</details>

<details>
<summary>驱动与真机</summary>

## 驱动与真机

### AD9910：已安装，尚未验证板卡输出

本地安装包在 `D:\示波器+DDS\installers`：`AD9910_Official_Setup_direct.exe`、`USB_Eval_Board_Programmer_Setup.exe`。用户完成管理员授权后，已确认安装记录为 AD9910 Evaluation Software **2.1.0.0**、USB Eval Board Programmer **2.1.0.7**。

当时驱动库记录为 `adi_cyusb_lrf_x64.inf` / `oem53.inf`，ADI 3.4.5.0，签名者 Analog Devices B.V.。配套 DLL 位于：

```text
C:\Program Files (x86)\Analog Devices\AD9910 Evaluation Software\ADI_CYUSB_USB4.dll
C:\Program Files (x86)\Analog Devices\AD9910 Evaluation Software\adiclockeval.dll
```

两个 DLL 都是 x86，已在 DDS 32 位 Python 中加载成功；当时 VID 0456 / PID EE25 的只读枚举结果为 0，没有识别到板卡，未做物理输出或 EEPROM 重刷。

DDS 真机后端仍缺原实验工程的 `devices/generators/generator.py`（Generator/GeneratorChannel）和 `experiment/signal.py`（Signal/LoopedSignal）。这些源码不属于 PyPI 依赖，也不会由 ADI 安装包补齐。已有可用远端 DDSdef 时，本机 ART 不必为了访问远端而先补齐本地 DDS 硬件后端。

### USB3136A-D0：已下载、解压，未在本轮安装 ArtDAQ

下载记录位于 `D:\示波器+DDS\installers\ART_USB3136A_下载说明.txt`。按 USB3136A / USB313xA 系列取得：

| 文件 | 本地检查与状态 |
| --- | --- |
| `ART-DAQ_1_10_30.zip` | ZIP CRC 检查通过，已解压 |
| `ART-DAQ_1_10_30/ART-DAQ_1_10_30.exe` | 版本 1.10.30，Art Beijing 签名 Valid；未安装 |
| `USB313xAH(V6.00.10).pdf` | 62 页系列硬件手册，涵盖 USB3136A |

当时产品资料没有单列 `-D0` 安装包。安装包含驱动、DMC 设备管理配置工具、库和例程。安装后需要通过 DMC 核对设备名、接线、量程和采集；不能直接沿用仓库默认 `Dev42`。

上述安装/下载状态来自本机操作记录，并非本次文档整理重新安装或重新连接了硬件。

</details>

<details>
<summary>验证记录</summary>

## 验证记录

| 范围 | 已获得的证据 | 边界 |
| --- | --- | --- |
| ART 当前功能回归 | uv Python 3.11.18 x64，Qt offscreen，**343 passed in 54.59s** | 在本次面板文案精简前执行；日志 `.venv/rabi-pd-final-tests.log` |
| 三窗口完整扫描 | **3 组 × 25 点、3 次 CW 准备、75 次有效窗口反馈** | 仅软件仿真 |
| READY 顺序 | 3 份准备记录有 record_id/ready_confirmed；75 点均在对应 READY 后采样 | `rabi_verified` 均为 false |
| 原项目预设查询 | 7 个目标的两路 PD/RF 与 `PresetStore.get()` 一致，源文件字节未改动 | 只读查询，未执行双路控制 |
| 七能级模型 | 3 条件 × 101 时长点与参考 `AtomicModel` 比较，最大绝对误差为 0 | 没有完整自动标定及相机模型 |
| CSV 保存 | 通过桌面保存对话框得到 75 行 CSV | 该次导出早于新增目标查询字段；新字段以结果 JSON 证据为准 |
| DDS 独立服务 | 初期 **160 passed、2 skipped、13 failed**；前端 26 项通过 | 13 项失败来自缺失原工程 generator 模块，未隐藏或改测试 |
| 本次面板精简 | Python 编译和 F/I 静态检查通过；重启三窗口，检查默认折叠、详情展开/收起 | 本次只改显示，不重复整套扫描回归 |
| 文档归并 | 文档治理、Markdown 本地链接/可达性及 `git diff --check` 通过 | 两仓库原有源码和历史基线保留，本轮说明集中在本页 |

关键产物：

- ART `.venv/native-results.json`：最近完成的完整扫描，含目标/实测、频率、幅度、generation、帧号、record_id、ready_confirmed、原子计数与存活率。
- ART `.venv/reference-pd-query.json`：参考项目 2.5 MHz 查询示例。
- ART `.venv/native-window-results.csv`：早期窗口模式导出证据。
- ART `.venv/native-art.jpg`、`native-art-feedback.jpg`、`native-dds.jpg`、`native-master.jpg`：先前桌面检查截图，面板精简后的实际界面以当前程序为准。
- DDS `.venv/pytest-result.log`：独立服务的初期测试记录。

`.venv` 下的日志、截图、会话端口和结果不属于 Git 文件，重建环境可能丢失；需要长期保留的实验数据应通过导出另存。

复查命令（在 ART 仓库中）：

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONUTF8 = '1'
& .\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:QT_QPA_PLATFORM
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\validate_doc_governance.ps1
git diff --check
```

关闭 offscreen 环境变量后再从同一终端启动桌面。DDS 独立测试为 `.venv\Scripts\python.exe -m pytest control_service\tests -q --tb=short`；缺失原工程模块的问题仍可能使其失败。

</details>

<details>
<summary>剩余工作</summary>

## 剩余工作

| 项目 | 当前缺口 |
| --- | --- |
| 参考项目双路预设进入 ART | 绑定 420/1013 nm PD 的通道和时间窗，校准电压换算，建立两路闭环；当前是单路示例 |
| 扫描结果写回标定库 | 拟合并验证实际 Rabi 后按目标保存；失败/中止不能覆盖旧的已验证记录 |
| 记录选择更智能 | 当前只精确查询；尚无插值、有效期/拟合质量筛选或大模型 agent |
| ART 真机 | 安装 ArtDAQ、DMC 识别 USB3136A-D0、确认采集与窗口、接入真实触发阶段 |
| 远端 DDSdef | 核对 IP/端口、方法、设备 ID/Profile、幅度/频率单位、极性及限幅；现有发送器用 `get_ad9910_service().adjust_amplitude(...)` |
| 本地 DDS 真机 | 补原工程缺失模块，识别板卡并验证输出；DLL 成功加载不等于板卡可用 |
| 时序与反馈验收 | 接入 TTL/外部主控，测延迟与抖动，验证失锁、取消、暗窗、断流和通信故障 |
| 原仓库既有架构待办 | UI 设备诊断线程、device.status、通用配置确认、EventBus 控制投递可靠性等，见文末原索引 |

</details>

<details>
<summary>本轮操作顺序</summary>

## 本轮操作顺序

以下为 2026-11-17 会话内的操作顺序摘要，不编造每一步的分钟时间：

1. 两个 GitHub 仓库落在 `D:\示波器+DDS`，配置 uv 环境，修正独立启动/导入路径。
2. 下载并安装 ADI 官方软件，验证 x86 DLL；下载并解压 ART 对应系列软件和手册。
3. 检查原 ART 的离散窗口测量/PID 与 DDS RPyC，建立本机虚拟光路和初期仿真。
4. 按用户要求改为原 ART、DDS 原生面板、独立总时序三个桌面窗口；Web 退出默认入口。
5. 明确组前 CW 稳定、实验指定阶段反馈、窗口外保持，增加暗窗授权、完成确认、死区恢复等回归。
6. 主控改发目标 Rabi；明确 PD 指电压/测量窗，PID 增益仍归 ART；核对基态里德堡项目的精确查询。
7. 完成 343 项 ART 回归和三组 75 点桌面扫描，记录来源、READY 和反馈帧顺序。
8. 按界面反馈折叠长说明，缩短按钮和电压读数，实际重启并检查。
9. 按用户指定，将上述变化、操作和说明集中在本 `doc/README.md`，原指南保留跳转入口。

</details>

<details>
<summary>原仓库文档索引</summary>

## 原仓库文档索引

以下保留原仓库的技术规范与历史材料入口。它们描述原有基线或具体内部契约；本轮新增功能、操作、证据与未完成项统一在本页维护。

</details>

<details>
<summary>按任务阅读</summary>

## 按任务阅读

| 任务 | 阅读顺序 |
| --- | --- |
| 首次了解项目 | [根 README](../README.md) → [NOW](current/NOW.md) → [架构](project/ARCHITECTURE.md) |
| 修改实现 | [AGENTS](../AGENTS.md) → NOW → 对应规范 → 代码与测试 |
| 配置环境、启动或测试 | [环境与运行指南](guides/ENVIRONMENT.md) |
| 验证光功率扫描与总时序接口 | 本页“操作说明 / 主控接口”；[原指南入口](guides/POWER_SIMULATION.md)已汇入本页 |
| 修改事件与线程路由 | [EventBus 规范](specs/EVENTBUS_SPEC.md) → 架构 |
| 修改 PID、反馈命令或发送器 | [反馈规范](specs/FEEDBACK_SPEC.md) → [待办](status/ACTIVE_TODO.md) |
| 查看演进与后续方向 | [路线图](status/ROADMAP.md) → 待办 |
| 整理或新增文档 | [元数据规则](governance/DOCUMENT_METADATA.md) → [ADR 0001](adr/0001-document-governance.md) |
| 查历史方案与记录 | [归档索引](archive/INDEX.md)，不作为当前实现依据 |

</details>

<details>
<summary>原技术规范来源</summary>

## 原技术规范来源

| 问题 | 唯一现行来源 |
| --- | --- |
| Agent 架构边界 | [AGENTS.md](../AGENTS.md) |
| GitHub 基线状态与此前测试记录 | [NOW.md](current/NOW.md)；本轮工作树状态见本页 |
| 系统组件、数据模型和线程分工 | [ARCHITECTURE.md](project/ARCHITECTURE.md) |
| topic、载荷和队列语义 | [EVENTBUS_SPEC.md](specs/EVENTBUS_SPEC.md) |
| 反馈生命周期、PID 与目标设备接口 | [FEEDBACK_SPEC.md](specs/FEEDBACK_SPEC.md) |
| 文档分类、生命周期和权威 | [DOCUMENT_METADATA.md](governance/DOCUMENT_METADATA.md) |
| 活跃待办 | [ACTIVE_TODO.md](status/ACTIVE_TODO.md) |

技术栈与操作指南是 supporting 材料；实际行为由代码与可执行测试核对。规范与代码不一致时记录冲突，不按日期猜测哪个正确。

</details>

<details>
<summary>目录角色</summary>

## 目录角色

```text
doc/
  README.md       本地改动总记录、操作说明和原文档导航
  current/        当前已提交代码基线和验证边界
  project/        架构与技术栈
  specs/          接口和行为规范
  guides/         可复用操作流程
  adr/            持久决策及理由
  governance/     文档维护规则
  status/         活跃待办、路线图、带日期的记录
  archive/        历史材料及索引
```

</details>

<details>
<summary>迁移与资源</summary>

## 迁移与资源

- [2026-10-05 迁移记录](status/2026-10-05_DOCUMENT_MIGRATION.md)：每份旧文档的去向、核对依据和已发现的差异。
- 根目录 [requirements.txt](../requirements.txt)、[requirements-dev.txt](../requirements-dev.txt) 是安装输入，保留原位；依赖声明以 [pyproject.toml](../pyproject.toml) 为准。
- 文档树当前没有非 Markdown 资源。新增 PDF、HTML 或 JSON 证据时，必须在本页登记路径、用途和解释它的文档。

维护后运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1`。归档、废弃和被替代材料不进入正常任务阅读集。

</details>

<details>
<summary>文件级对照清单</summary>

## 文件级对照清单

截至 2026-11-17，相对上文固定基线的工作树文件清单。M 表示已有文件修改，A 表示本地新增且尚未跟踪；不包含忽略的 `.venv`、安装包或临时文件。

### ART_Oscilloscope-：25 个修改，36 个新增

| 状态 | 文件 |
| --- | --- |
| M | [AGENTS.md](../AGENTS.md) |
| M | [README.md](../README.md) |
| M | [activate_env.bat](../activate_env.bat) |
| M | [doc/README.md](../doc/README.md) |
| M | [doc/current/NOW.md](../doc/current/NOW.md) |
| M | [doc/project/ARCHITECTURE.md](../doc/project/ARCHITECTURE.md) |
| M | [doc/specs/EVENTBUS_SPEC.md](../doc/specs/EVENTBUS_SPEC.md) |
| M | [doc/specs/FEEDBACK_SPEC.md](../doc/specs/FEEDBACK_SPEC.md) |
| M | [doc/status/ACTIVE_TODO.md](../doc/status/ACTIVE_TODO.md) |
| M | [doc/status/ROADMAP.md](../doc/status/ROADMAP.md) |
| M | [pyproject.toml](../pyproject.toml) |
| M | [scope/io/ad9910_sender.py](../scope/io/ad9910_sender.py) |
| M | [scope/io/feedback_manager.py](../scope/io/feedback_manager.py) |
| M | [scope/io/feedback_worker.py](../scope/io/feedback_worker.py) |
| M | [scope/main.py](../scope/main.py) |
| M | [scope/model/__init__.py](../scope/model/__init__.py) |
| M | [scope/runtime/fitted_snapshot.py](../scope/runtime/fitted_snapshot.py) |
| M | [scope/runtime/measurement_processor.py](../scope/runtime/measurement_processor.py) |
| M | [scope/runtime/pid_controller.py](../scope/runtime/pid_controller.py) |
| M | [scope/ui/main_window.py](../scope/ui/main_window.py) |
| M | [scope/ui/panels/feedback_panel.py](../scope/ui/panels/feedback_panel.py) |
| M | [scope/ui/ui_bridge.py](../scope/ui/ui_bridge.py) |
| M | [start.bat](../start.bat) |
| M | [start_mock.bat](../start_mock.bat) |
| M | [tests/test_ad9910_sender.py](../tests/test_ad9910_sender.py) |
| A | [.python-version](../.python-version) |
| A | [doc/guides/POWER_SIMULATION.md](../doc/guides/POWER_SIMULATION.md) |
| A | [scope/io/power_control.py](../scope/io/power_control.py) |
| A | [scope/io/window_power.py](../scope/io/window_power.py) |
| A | [scope/io/window_runtime.py](../scope/io/window_runtime.py) |
| A | [scope/runtime/rabi_preparation.py](../scope/runtime/rabi_preparation.py) |
| A | [scope/simulation/__init__.py](../scope/simulation/__init__.py) |
| A | [scope/simulation/__main__.py](../scope/simulation/__main__.py) |
| A | [scope/simulation/art.py](../scope/simulation/art.py) |
| A | [scope/simulation/dashboard.py](../scope/simulation/dashboard.py) |
| A | [scope/simulation/data/native_rabi_history.json](../scope/simulation/data/native_rabi_history.json) |
| A | [scope/simulation/data/native_rabi_history_scan.json](../scope/simulation/data/native_rabi_history_scan.json) |
| A | [scope/simulation/data/rb87_420_1013_10G_IRground_v2.json](../scope/simulation/data/rb87_420_1013_10G_IRground_v2.json) |
| A | [scope/simulation/dds.py](../scope/simulation/dds.py) |
| A | [scope/simulation/lab.py](../scope/simulation/lab.py) |
| A | [scope/simulation/native.py](../scope/simulation/native.py) |
| A | [scope/simulation/plant.py](../scope/simulation/plant.py) |
| A | [scope/simulation/rydberg.py](../scope/simulation/rydberg.py) |
| A | [scope/simulation/sequence.py](../scope/simulation/sequence.py) |
| A | [scope/simulation/static/app.js](../scope/simulation/static/app.js) |
| A | [scope/simulation/static/art.html](../scope/simulation/static/art.html) |
| A | [scope/simulation/static/dds.html](../scope/simulation/static/dds.html) |
| A | [scope/simulation/static/master.html](../scope/simulation/static/master.html) |
| A | [scope/simulation/static/style.css](../scope/simulation/static/style.css) |
| A | [scope/simulation/vendor_dds.py](../scope/simulation/vendor_dds.py) |
| A | [scope/simulation/window_device.py](../scope/simulation/window_device.py) |
| A | [scope/simulation/window_sequence.py](../scope/simulation/window_sequence.py) |
| A | [scope/ui/panels/power_stage_panel.py](../scope/ui/panels/power_stage_panel.py) |
| A | [setup_native.cmd](../setup_native.cmd) |
| A | [start_simulation.cmd](../start_simulation.cmd) |
| A | [tests/test_power_control.py](../tests/test_power_control.py) |
| A | [tests/test_power_simulation.py](../tests/test_power_simulation.py) |
| A | [tests/test_rabi_preparation.py](../tests/test_rabi_preparation.py) |
| A | [tests/test_rydberg_simulation.py](../tests/test_rydberg_simulation.py) |
| A | [tests/test_window_feedback.py](../tests/test_window_feedback.py) |
| A | [uv.lock](../uv.lock) |

### DDSControl：2 个修改，8 个新增

| 状态 | 文件 |
| --- | --- |
| M | [adiclockeval.py](../../DDSControl/adiclockeval.py) |
| M | [control_service/start_web.ps1](../../DDSControl/control_service/start_web.ps1) |
| A | [.python-version](../../DDSControl/.python-version) |
| A | [LOCAL_SETUP.md](../../DDSControl/LOCAL_SETUP.md) |
| A | [adi_dlls.py](../../DDSControl/adi_dlls.py) |
| A | [control_service/native.py](../../DDSControl/control_service/native.py) |
| A | [control_service/start_mock.cmd](../../DDSControl/control_service/start_mock.cmd) |
| A | [pyproject.toml](../../DDSControl/pyproject.toml) |
| A | [setup_env.ps1](../../DDSControl/setup_env.ps1) |
| A | [uv.lock](../../DDSControl/uv.lock) |

复查已有文件内容差异及新增文件：

```powershell
# 在各自仓库执行；普通 git diff 不包含未跟踪文件。
git diff --stat HEAD
git diff HEAD
git ls-files --others --exclude-standard
```

</details>
