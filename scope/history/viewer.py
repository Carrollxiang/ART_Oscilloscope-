"""独立只读历史回放 Starlette 应用。

本模块只做传输、参数边界与静态资源服务：不导入 ``ScopeApplication``、设备、反馈、
RPyC 或实时 Web 模块，不创建记录器/设备/自管常驻线程池，不写历史目录。所有数据来自
:mod:`scope.history.query` 的只读查询。

路由（仅只读 GET/HEAD，其余方法 405）：

* ``GET /``、``GET /history.html`` → 回放前端入口
* ``GET /assets/{path}`` → 构建资源
* ``GET /api/history/meta``
* ``GET /api/history/items?from&to``
* ``GET /api/history/series?from&to&tags&max_points``
* ``GET /api/history/summary?from&to&tags``
* ``GET /api/history/export.csv?from&to&tags``

错误统一为 ``{"ok": false, "error_code": "...", "message": "..."}``；所有响应带
``Cache-Control: no-store``。
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from anyio import CapacityLimiter, get_cancelled_exc_class, to_thread
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from scope.history.query import (
    DEFAULT_MAX_POINTS,
    EXPORT_HEADER,
    MAX_EXPORT_ROWS,
    HistoryQueryError,
    HistoryReader,
    parse_max_points,
    parse_tags,
    parse_time_range,
)

logger = logging.getLogger("scope.history_viewer")

# 有界只读查询工作线程：重查询与 meta 分列，长时间 series/summary 不阻塞 ASGI
# 事件循环，meta 仍可独立响应；使用 Starlette/AnyIO 运行时 to_thread 工作线程，
# 不为应用自建常驻线程池；每个应用独立 CapacityLimiter 限制并发。
MAX_QUERY_WORKERS = 4
MAX_META_WORKERS = 1

# 仓库根目录下的前端构建产物：frontend/dist（history.html 与 assets/）。
DEFAULT_STATIC_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"
HISTORY_ENTRY = "history.html"

_ITEM_QUERY_KEYS = frozenset({"from", "to"})
_SERIES_QUERY_KEYS = frozenset({"from", "to", "tags", "max_points"})
_SUMMARY_QUERY_KEYS = frozenset({"from", "to", "tags"})
_EXPORT_QUERY_KEYS = frozenset({"from", "to", "tags"})
_META_QUERY_KEYS: frozenset[str] = frozenset()

_ASSET_MEDIA_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error_code": code, "message": message},
        status_code=status_code,
    )


def _resolve_static_dir(static_dir: str | Path | None) -> tuple[Path, Path, Path]:
    """校验静态目录/入口文件；缺失时在启动前明确失败（RuntimeError）。"""
    candidate = Path(
        static_dir if static_dir is not None else DEFAULT_STATIC_DIR,
    ).expanduser()
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise RuntimeError(f"无法解析回放前端静态目录 {candidate}: {exc}") from exc
    if not resolved.is_dir():
        raise RuntimeError(
            f"回放前端构建目录不存在: {resolved}；"
            "请先在 frontend 目录构建 history 入口（history.html 与 assets/）"
        )
    index_path = resolved / HISTORY_ENTRY
    if not index_path.is_file():
        raise RuntimeError(
            f"回放前端入口文件缺失: {index_path} 不存在；"
            "请先在 frontend 目录执行 npm run build 生成 history.html 后重试"
        )
    return resolved, index_path, resolved / "assets"


@dataclass(frozen=True)
class HistoryViewerContext:
    """只读查看器的不可变上下文（无记录器/设备/反馈对象；查询用有界工作线程）。"""

    reader: HistoryReader
    static_dir: Path
    index_path: Path
    assets_dir: Path
    query_limiter: CapacityLimiter
    meta_limiter: CapacityLimiter


class _NoStoreMiddleware:
    """所有 HTTP 响应加 ``Cache-Control: no-store``（刷新即重读已提交数据）。"""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Any) -> None:
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _context(request: Request) -> HistoryViewerContext:
    return request.app.state.history_viewer


def _checked_params(
    request: Request, allowed: frozenset[str],
) -> dict[str, str]:
    """只接受白名单参数；未知参数或重复参数 → 400。"""
    params: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed:
            raise HistoryQueryError(
                "unknown_parameter", f"不支持的查询参数: {key}", status_code=400,
            )
        if key in params:
            raise HistoryQueryError(
                "duplicate_parameter", f"查询参数 {key} 只能出现一次", status_code=400,
            )
        params[key] = value
    return params


def _execute(
    request: Request, operation: Callable[[Request, HistoryViewerContext], Any],
) -> Response:
    """运行同步只读查询并把异常映射为稳定 JSON 错误。"""
    try:
        context = _context(request)
        result = operation(request, context)
    except HistoryQueryError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    except Exception:  # pragma: no cover - 防御：任何意外都必须返回 JSON
        logger.exception("历史回放查询失败: %s %s", request.method, request.url.path)
        return _error(500, "internal_error", "历史回放服务内部错误")
    if isinstance(result, Response):
        return result
    return JSONResponse(result)


async def _execute_async(
    request: Request,
    operation: Callable[[Request, HistoryViewerContext], Any],
    *,
    meta: bool = False,
) -> Response:
    """在有界只读工作线程中执行完整同步查询（含序列化/CSV 编码），不阻塞事件循环。"""
    context = _context(request)
    limiter = context.meta_limiter if meta else context.query_limiter
    cancelled = get_cancelled_exc_class()
    try:
        # 用 shield 保持 AnyIO 线程任务继续持有 limiter 直到工作线程真正结束：
        # 外部任务取消不会提前释放槽位，因此不会放大并发；abandon_on_cancel=False
        # 同时避免放弃仍在执行的线程。
        return await asyncio.shield(
            to_thread.run_sync(
                _execute, request, operation, limiter=limiter,
            ),
        )
    except cancelled:
        raise
    except Exception:  # pragma: no cover - 防御：工作线程/执行器异常
        logger.exception("历史回放查询工作线程失败: %s %s", request.method, request.url.path)
        return _error(500, "internal_error", "历史回放服务内部错误")


# ── API 处理器 ──────────────────────────────────────────────────────────


def _meta_payload(request: Request, context: HistoryViewerContext) -> dict[str, Any]:
    _checked_params(request, _META_QUERY_KEYS)
    return context.reader.meta()


def _items_payload(request: Request, context: HistoryViewerContext) -> dict[str, Any]:
    params = _checked_params(request, _ITEM_QUERY_KEYS)
    start, end = parse_time_range(params.get("from"), params.get("to"))
    return context.reader.items(start, end)


def _series_payload(request: Request, context: HistoryViewerContext) -> dict[str, Any]:
    params = _checked_params(request, _SERIES_QUERY_KEYS)
    start, end = parse_time_range(params.get("from"), params.get("to"))
    tags = parse_tags(params.get("tags"))
    max_points = parse_max_points(params.get("max_points"))
    return context.reader.series(start, end, tags, max_points)


def _summary_payload(request: Request, context: HistoryViewerContext) -> dict[str, Any]:
    params = _checked_params(request, _SUMMARY_QUERY_KEYS)
    start, end = parse_time_range(params.get("from"), params.get("to"))
    tags = parse_tags(params.get("tags"))
    return context.reader.summary(start, end, tags)


def _export_payload(request: Request, context: HistoryViewerContext) -> Response:
    params = _checked_params(request, _EXPORT_QUERY_KEYS)
    start, end = parse_time_range(params.get("from"), params.get("to"))
    tags = parse_tags(params.get("tags"))
    text, row_count, filename = context.reader.export_csv(start, end, tags)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Content-Type-Options": "nosniff",
        "X-History-Row-Count": str(row_count),
    }
    return Response(
        content=text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )


async def _api_meta(request: Request) -> Response:
    return await _execute_async(request, _meta_payload, meta=True)


async def _api_items(request: Request) -> Response:
    return await _execute_async(request, _items_payload)


async def _api_series(request: Request) -> Response:
    return await _execute_async(request, _series_payload)


async def _api_summary(request: Request) -> Response:
    return await _execute_async(request, _summary_payload)


async def _api_export(request: Request) -> Response:
    return await _execute_async(request, _export_payload)


# ── 静态资源 ────────────────────────────────────────────────────────────


async def _serve_index(request: Request) -> Response:
    context = _context(request)
    try:
        return FileResponse(
            context.index_path, media_type="text/html; charset=utf-8",
        )
    except Exception:  # pragma: no cover - 文件在运行中被删除
        logger.exception("读取回放入口文件失败: %s", context.index_path)
        return _error(500, "static_unavailable", "回放前端入口文件不可用")


def _asset_media_type(path: Path) -> str:
    suffix = path.suffix.lower()
    declared = _ASSET_MEDIA_TYPES.get(suffix)
    if declared is not None:
        return declared
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


async def _serve_asset(request: Request) -> Response:
    context = _context(request)
    relative = request.path_params.get("asset_path", "")
    if not relative or "\x00" in relative:
        return _error(404, "not_found", "请求的资源不存在")
    try:
        root = context.assets_dir.resolve()
        candidate = (context.assets_dir / relative).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        return _error(404, "not_found", "请求的资源不存在")
    if not candidate.is_file():
        return _error(404, "not_found", "请求的资源不存在")
    try:
        return FileResponse(candidate, media_type=_asset_media_type(candidate))
    except Exception:  # pragma: no cover - 文件在运行中被删除
        logger.exception("读取回放静态资源失败: %s", candidate)
        return _error(500, "static_unavailable", "回放静态资源不可用")


async def _not_found(request: Request) -> Response:
    return _error(404, "not_found", "请求的资源不存在")


# ── 异常处理 ────────────────────────────────────────────────────────────


async def _handle_http_exception(
    request: Request, exc: StarletteHTTPException,
) -> JSONResponse:
    status_code = int(getattr(exc, "status_code", 500))
    if status_code == 404:
        code, message = "not_found", "请求的资源不存在"
    elif status_code == 405:
        code, message = "method_not_allowed", "回放服务只允许只读 GET，其他方法不允许"
    else:
        code, message = "http_error", str(getattr(exc, "detail", "请求失败"))
    response = _error(status_code, code, message)
    headers = getattr(exc, "headers", None) or {}
    for key, value in headers.items():
        response.headers[key] = value
    return response


async def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("回放服务未处理异常: %s %s", request.method, request.url.path)
    return _error(500, "internal_error", "历史回放服务内部错误")


# ── 应用工厂 ────────────────────────────────────────────────────────────


def create_history_app(
    directory: str | Path,
    *,
    static_dir: str | Path | None = None,
    max_export_rows: int | None = None,
) -> Starlette:
    """构造独立只读回放应用（同步；不启动线程、不访问实时运行时）。

    Args:
        directory: 历史库目录；不存在时按空历史返回，绝不创建。
        static_dir: 回放前端构建目录；默认仓库 ``frontend/dist``，必须包含
            ``history.html``。
        max_export_rows: 可选的导出行上限覆盖（默认 200000，测试用）。
    """
    if directory is None:
        raise ValueError("directory 不能为空")
    if max_export_rows is not None:
        if isinstance(max_export_rows, bool) or not isinstance(max_export_rows, int):
            raise TypeError("max_export_rows 必须是正整数")
        if max_export_rows <= 0:
            raise ValueError("max_export_rows 必须是正整数")
    resolved_static, index_path, assets_dir = _resolve_static_dir(static_dir)
    try:
        reader = (
            HistoryReader(directory)
            if max_export_rows is None
            else HistoryReader(directory, max_export_rows=max_export_rows)
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"历史目录无效: {exc}") from exc
    context = HistoryViewerContext(
        reader=reader,
        static_dir=resolved_static,
        index_path=index_path,
        assets_dir=assets_dir,
        query_limiter=CapacityLimiter(MAX_QUERY_WORKERS),
        meta_limiter=CapacityLimiter(MAX_META_WORKERS),
    )
    routes = [
        Route("/", _serve_index, methods=["GET"]),
        Route("/history.html", _serve_index, methods=["GET"]),
        Route("/api/history/meta", _api_meta, methods=["GET"]),
        Route("/api/history/items", _api_items, methods=["GET"]),
        Route("/api/history/series", _api_series, methods=["GET"]),
        Route("/api/history/summary", _api_summary, methods=["GET"]),
        Route("/api/history/export.csv", _api_export, methods=["GET"]),
        Route("/assets/{asset_path:path}", _serve_asset, methods=["GET"]),
        # 仅兜底 GET/HEAD 的未知路径；其他方法对已知路径由 Starlette 返回 405。
        Route("/{path:path}", _not_found, methods=["GET"]),
    ]
    application = Starlette(
        routes=routes,
        middleware=[Middleware(_NoStoreMiddleware)],
        exception_handlers={
            StarletteHTTPException: _handle_http_exception,
            Exception: _handle_unexpected_exception,
        },
    )
    application.state.history_viewer = context
    return application


__all__ = [
    "DEFAULT_MAX_POINTS",
    "DEFAULT_STATIC_DIR",
    "EXPORT_HEADER",
    "HISTORY_ENTRY",
    "HistoryViewerContext",
    "MAX_EXPORT_ROWS",
    "MAX_META_WORKERS",
    "MAX_QUERY_WORKERS",
    "create_history_app",
]
