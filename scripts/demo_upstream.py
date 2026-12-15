"""演示用上游：给控制台造点真实流量。端口由 argv[1] 指定，默认 9001。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime_env  # noqa: E402,F401  把 src 与 vendor 依赖挂进 sys.path，没装 pip 也能跑

from aiohttp import web  # noqa: E402


async def index(request: web.Request) -> web.Response:
    return web.Response(text='{"ok":true,"app":"demo-upstream"}\n', content_type="application/json")


async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def items(request: web.Request) -> web.Response:
    return web.json_response({"items": [{"id": i, "name": f"item-{i}"} for i in range(5)]})


async def missing(request: web.Request) -> web.Response:
    return web.Response(status=404, text="not found")


async def echo(request: web.Request) -> web.Response:
    """把收到的请求原样回显，用来验证代理是否真的把自定义头送到了上游。"""
    return web.json_response(
        {
            "method": request.method,
            "path": request.path_qs,
            "headers": {k: v for k, v in request.headers.items()},
        }
    )


def make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/healthz", health)
    app.router.add_route("*", "/echo", echo)
    app.router.add_get("/api/items", items)
    app.router.add_get("/", index)
    return app


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001
    web.run_app(make_app(), host="127.0.0.1", port=port, print=None)
