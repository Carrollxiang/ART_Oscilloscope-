"""数字示波器服务入口 — 仅转发 scope.main。参数与生命周期由 scope.main 负责。"""

from scope.main import main

if __name__ == "__main__":
    raise SystemExit(main())
