"""Public static Mini App. Identity and timezone return only via Telegram updates."""

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web


def clock_url(value):
    origin = value.strip().rstrip("/")
    if not origin:
        return None
    try:
        parts = urlsplit(origin)
        if (
            parts.scheme == "https"
            and parts.hostname
            and not parts.username
            and not parts.password
            and not parts.query
            and not parts.fragment
            and not parts.path
            and not any(ch.isspace() or ch in "@?#\\" for ch in origin)
            and parts.port in (None, 443)
        ):
            return origin + "/clock"
    except ValueError:
        pass
    raise SystemExit(
        "В CLOCK_ORIGIN укажи публичный адрес приложения с https:// без пути и параметров."
    )


def create_app():
    app = web.Application()
    content = Path(__file__).with_name("clock.html").read_bytes()

    async def clock(request):
        return web.Response(
            body=content,
            content_type="text/html",
            charset="utf-8",
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    app.router.add_get("/clock", clock)
    app.router.add_get("/", clock)
    return app


@asynccontextmanager
async def serve_clock(url):
    if not url:
        yield
        return
    runner = web.AppRunner(create_app(), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", 8080).start()
        print("Синхронизация времени включена · порт 8080", flush=True)
        yield
    finally:
        await runner.cleanup()
