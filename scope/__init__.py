"""Scope — 数字示波器核心包。

包级导入保持轻量：具体服务与后端模块在 ``scope.application``、``scope.web`` 等
各自模块中按需导入，不在这里牵连 UI 或任何 Qt 依赖。
"""

__all__: list[str] = []
