---
kind: procedure
status: active
scope: development.environment
authority: supporting
owner: ART Oscilloscope maintainers
last_verified: "2026-12-03"
applies_to: Windows repository environment
source: project-maintained
source_commit: db3750c6f78b99b8196cf2d35dc0842339ed2792
---

# 环境、运行与验证

在仓库根目录运行命令。依赖声明见 [技术栈](../project/TECH_STACK.md)，最新测试结果见 [NOW](../current/NOW.md)。

## 解释器选择

生产机使用仓库内虚拟环境，2026-12-03 实测为 Windows venv 布局（`.venv` 下含 `Include`、`Lib`、`Scripts`、`pyvenv.cfg`，无 `conda-meta`），解释器是 `.venv\Scripts\python.exe`（Python 3.10.0），使用：

```powershell
& .\.venv\Scripts\python.exe -c "import sys; print(sys.executable); print(sys.version)"
```

统一使用该路径，不使用全局 Python 代跑测试，也不要依赖 `conda activate`。若另一台机器沿用 conda 布局，解释器可能位于 `.venv\python.exe`；此时以 `sys.executable` 的实测结果为准，并把差异回写本页。

## 新环境安装

Python >=3.10。已创建环境后，通过该环境解释器安装所需 extras，例如：

```powershell
& .\.venv\Scripts\python.exe -m pip install -e ".[all]"
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

安装输入不是冻结环境清单。厂商 ART 驱动/DLL 需另行配置；安装 Python extras 不会替代硬件驱动。

## 启动

```powershell
# 模拟采集
& .\.venv\Scripts\python.exe -m scope.main --mock
# 实际 ART 采集（省略 --mock）
& .\.venv\Scripts\python.exe -m scope.main
```

模拟模式只替换采集设备，反馈 sender 仍按目标配置发送。离线操作保持 target 为空；通讯测试按钮会加载 DLL 并操作 ArtDevice。

RPyC 测量设定值服务默认开启，监听 `0.0.0.0:18864`；用 `--no-rpyc` 关闭，或用 `--rpyc-host` / `--rpyc-port` 调整。接口和客户端示例见 [远程反馈控制指南](FEEDBACK_RPYC.md)。

配置文件加载先恢复 UI，再通过 config.change/load_batch 应用设备与反馈；配置保存格式见 [架构](../project/ARCHITECTURE.md) / [反馈规范](../specs/FEEDBACK_SPEC.md)。

## 测试

```powershell
& .\.venv\Scripts\python.exe -m pytest -q
```

若已有 `.pytest_cache` 或系统 pytest 临时目录拒绝访问，可不改 ACL，使用新的临时目录：

```powershell
$scopeTestTemp = Join-Path $PWD ('.venv\pytest-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -m pytest -q --ignore=.pytest_cache -p no:cacheprovider --basetemp=$scopeTestTemp
```

`--basetemp` 会由 pytest 管理/清理该目录，所以每次使用新的专用路径，不指向已有工作文件目录。

## 纯文档验证

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/validate_doc_governance.ps1
git diff --check
```

治理校验覆盖 front matter、分类/生命周期、权威唯一性、根目录文档范围、导航可达性、本地 Markdown 链接目标和非 Markdown 资源登记。人工检查技术语义和证据日期。文档变更未改代码时无需重跑硬件测试。
