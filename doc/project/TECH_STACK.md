---
kind: reference
status: active
scope: project.technology
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-23"
applies_to: codex/vue Vue 3 + Python service stack; Qt removed; SQLite measurement history and independent read-only replay added
source: project-maintained
source_commit: aae8e5fa8c53e45dad429e1846c42fefccb965c1
---

# 技术栈与代码目录

依赖声明以 [pyproject.toml](../../pyproject.toml)、[requirements.txt](../../requirements.txt)、[requirements-dev.txt](../../requirements-dev.txt) 与锁文件 [uv.lock](../../uv.lock) 为准；前端依赖声明以 [frontend/package.json](../../frontend/package.json) 和 [frontend/package-lock.json](../../frontend/package-lock.json) 为准。以下描述当前用途；可选包不表示所有能力都已实现。

| 范围 | 当前使用 | 声明或边界 |
| --- | --- | --- |
| Python | 项目虚拟环境 `.venv\Scripts\python.exe`；本机实测 CPython 3.11.13 | 项目要求 >=3.10；解释器见 [运行指南](../guides/ENVIRONMENT.md) |
| 数值计算 | NumPy | 核心依赖 `numpy>=1.24` |
| 后端运行时 | `ScopeApplication`、threading、asyncio、executor | 设备控制和测量各用专用线程；反馈/监控/指标/恢复编排由 `async-worker` 线程的 asyncio loop 调度；Web 主线程运行 Starlette/Uvicorn；启动配置读取用 `asyncio.to_thread` |
| 前端 | Vue 3（`vue` 3.5）+ Vite 7 + TypeScript 5.9 + vue-tsc | `frontend/` 源码与 `frontend/package-lock.json`；`npm run typecheck`、`npm run build` 生成 `frontend/dist/`，由 Python 服务同源静态托管；第二阶段含完整测量/Ratio/窗口、趋势 Canvas、平台告警、反馈编辑/恢复与配置恢复 |
| Web 传输 | Starlette + Uvicorn + websockets | 核心依赖 `starlette>=0.37`、`uvicorn>=0.27`、`websockets>=12`；同源 HTTP 业务路由（设备 apply/test/retry、测量、配置读写/恢复、反馈查询与编辑）与 `/api/stream` WS，显示抽取保极值/有界每连接队列；`httpx` 仅在测试中驱动 TestClient/ASGI transport |
| 异步运行（反馈） | RPyC + asyncio | RPyC 用于 sender 外发与默认开启的本机入站设定值服务。因为 `ScopeApplication` 装配时会导入反馈/RPyC 模块（`--no-rpyc` 只关闭监听、不延迟导入），`rpyc>=5.3` 是**核心依赖**，默认无 Qt 服务安装即可启动；`feedback` extra 继续提供串口/Modbus/httpx 等可选组语义 |
| ART 采集 | 仓库 `artdaq` 包 + 厂商驱动/DLL | hardware 模式需实际安装与设备；离线测试以导入拦截和受控替身隔离 |
| 配置 | JSON + dataclasses + `SettingsStore` | 旧 `channels/device/measurements/feedback_workers` 文档可读写；显式序列化，原子保存与 `.bak`，读取不应用、不写文件；启动/显式恢复只投递 measurements+feedback_workers，不应用 device |
| 长期历史与回放 | 标准库 `sqlite3`（按 UTC 自然月分库、WAL、`synchronous=FULL`、只读 `mode=ro`）+ 独立 Starlette 只读应用 `scope/history_viewer.py` | 不新增 Python 依赖；记录器在独立 `history-recorder`/`history-writer` 线程，回放为独立进程/回环端口与 `frontend/history.html` 入口；契约见 [HISTORY_SPEC](../specs/HISTORY_SPEC.md) |
| 测试 | pytest、pytest-asyncio、trustme、httpx | 使用项目环境与离线运行器；trustme 提供本机回环测试证书；Starlette TestClient 需要 httpx；第二阶段新增 `phase2` 分类（test_phase2_web、test_phase2_restore），首版历史新增 `history` 分类（test_history_recorder/viewer/integration/e2e）与 `frontend/scripts/history.mjs`（合成只读 API）/`history-e2e.mjs`（真实只读 viewer + Edge）真实浏览器检查。不再有 Qt 测试依赖 |
| 规划/可选 | pyserial、pymodbus、pyusb、scipy、h5py | extras 声明不能当作串口反馈、FFT 或 HDF5 存储已实现的证据 |
| 已删除 | PyQt6、pyqtgraph、qasync、`scope/ui/`、`UIBridge`/`MainWindow`/`ScopeApp`、Qt 专用测试与入口 | 不在安装清单或运行/测试路径中；仅由 Git 历史保留 |

pyproject 包版本仍为 0.1.0；v0.9.1 等是文档与提交使用的功能里程碑。本阶段不修改包版本。`uv.lock` 已由 `uv lock` 按新依赖同步（移除 PyQt6/pyqtgraph/qasync，加入 rpyc 到核心依赖、加入 starlette/uvicorn/websockets）；版本选择见锁文件。

## 当前代码目录

```text
scope/
  application.py          ScopeApplication：唯一后台装配、状态锁存与生命周期
  main.py                 独立服务入口；CLI/回环校验/Uvicorn 启动与缺资源失败
  web.py                  同源 HTTP 业务接口（设备/测量/配置/恢复/反馈）、WS 有界显示流、鉴权/输入边界、显示抽取
  model/                  RawFrame、枚举
  hardware/               DeviceManager、DeviceConfig、ArtDevice、SimulatorDevice、TriggerDetector、StreamWatchdog
  runtime/                EventBus、测量处理/规格、MeasurementControl、PID、ConfigControl、命令 worker、回执和状态
  io/                     反馈 manager/worker/命令、RPyC 池与服务、AD9910/RTMQ/DAC sender
  config/settings.py      SettingsStore（草稿读写/校验/原子保存）与 ConfigManager 数据能力
  history/                长期记录器/配置/SQLite 月库/只读查询与独立查看器应用；scope/history_viewer.py 为只读回放 CLI 入口
frontend/
  src/                    Vue 3 单页应用（设备表单/test/retry/故障提示、波形与窗口编辑、完整测量/趋势/平台告警、反馈编辑、配置保存/回读/恢复）
  src/history/            独立只读回放页（history.html）：选路/跨月/多图/游标/定义/选区统计/CSV
  dist/                   生产构建产物（由 Python 服务静态托管）
  package.json / package-lock.json / vite.config.ts / tsconfig.json
artdaq/                   ART 驱动包装
tests/                    离线回归与端到端（无 Qt；含 phase2 契约/恢复安全、history 记录/回放测试与 e2e/test_web_flow、e2e/test_art_acceptance）
scripts/                  离线测试运行器、内存/队列诊断、ART 验收、历史负载脚本（可选）与文档治理校验
feedback_example/         反馈服务示例
config/                   项目配置
doc/                      分类文档
```

详细分工见 [架构](ARCHITECTURE.md)，后续功能见 [待办](../status/ACTIVE_TODO.md)。
