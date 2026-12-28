"""MemoShuttle. HTTPS через Funnel, сеансы и передача частей файлов."""
import asyncio
import os
from accounts import Accounts
import gzip
from datetime import datetime
from contextlib import asynccontextmanager
import json
import subprocess
from pathlib import Path
from aiohttp import web

PORT = 18765
TARGET = f"http://127.0.0.1:{PORT}"
PAGE = Path(__file__).with_name("index.html")
SDK = Path(__file__).with_name("telegram-web-app.js").read_bytes()
PACKED = gzip.compress(SDK)
LOG = PAGE.resolve().parents[2] / "work" / "webcheck.log"


def mark(stage):
    try:
        if LOG.exists() and LOG.stat().st_size > 65536:
            LOG.replace(LOG.with_suffix(".previous"))
        with LOG.open("a") as out:
            print(datetime.now().isoformat(timespec="seconds"), stage, file=out)
    except OSError:
        pass


async def sdk(request):
    mark("sdk")
    headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
    data = SDK
    if "gzip" in request.headers.get("Accept-Encoding", ""):
        data = PACKED
        headers["Content-Encoding"] = "gzip"
    return web.Response(body=data, content_type="application/javascript", headers=headers)






async def icon(request):
    return web.FileResponse(PAGE.with_name("shuttle.png"),headers={"Cache-Control":"public, max-age=604800"})

async def page(request):
    target = PAGE.with_name("menu.html")
    if request.path == "/tg5":
        ua = request.headers.get("User-Agent","").lower()
        kind = "ios" if "iphone" in ua or "ipad" in ua else "bot" if "bot" in ua else "other"
        mark("menu6 " + request.method + " " + kind)
    else:
        mark("page")
    return web.Response(body=target.read_bytes(), content_type="text/html", charset="utf-8",
                        headers={"Cache-Control": "no-store"})


async def health(request):
    stage = request.query.get("stage")
    mark(stage if stage in ("ready", "tg-ready", "tg-js", "menu-js", "tg-error") else "health")
    return web.json_response({"service": "MemoShuttle", "status": "ok"},
                             headers={"Cache-Control": "no-store"})


@asynccontextmanager
async def publish():
    def funnel(*args):
        return subprocess.check_output(["tailscale", "funnel", *args], timeout=20, text=True)
    config = json.loads(funnel("status", "--json") or "{}") or {}
    if config:
        for name, site in config.get("Web", {}).items():
            if (name.endswith(":443") and config.get("AllowFunnel", {}).get(name)
                    and site.get("Handlers", {}).get("/", {}).get("Proxy") == TARGET):
                print("https://" + name[:-4] + "/")
                break
        else:
            raise RuntimeError("Проверьте настройки Tailscale. Изменений нет.")
    else:
        print(funnel("--bg", str(PORT)))
    try:
        yield
    finally:
        funnel("--https=443", "off")


async def main():
    os.umask(0o077)
    private = LOG.parent / "private"
    private.mkdir(mode=0o700,exist_ok=True)
    app = web.Application(client_max_size=800000)
    Accounts(private / "accounts.sqlite3").install(app)
    app.router.add_get("/shuttle.png",icon)
    app.router.add_get("/", page)
    app.router.add_get("/tg5", page)
    app.router.add_get("/telegram-web-app.js", sdk)
    app.router.add_get("/healthz", health)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=3)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", PORT).start()
        async with publish():
            print("MemoShuttle | 10 профилей · до 2 ГБ")
            await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
