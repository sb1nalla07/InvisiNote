"""Loopback-only acceptance console, isolated PostgreSQL and a controllable clock."""

import asyncio
import os
import secrets
import sys
import webbrowser
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiohttp import web
from dotenv import load_dotenv

from app.ai import Gateway
from app.db import query
from app.dialog import Dialog
from app.reminders import deliver
from app.when import show
from tools.isolated import isolated


def app_for(engine, key=""):
    owner = 1
    dialog = Dialog(engine, Gateway(key))
    now = datetime(2026, 12, 7, 11, tzinfo=UTC)
    nonce = secrets.token_urlsafe(24)
    lock = asyncio.Lock()
    html = (
        Path(__file__)
        .with_name("demo.html")
        .read_text(encoding="utf-8")
        .replace("__SESSION__", nonce)
    )

    async def index(request):
        if request.host != "127.0.0.1:8765":
            raise web.HTTPForbidden()
        return web.Response(
            text=html,
            content_type="text/html",
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
        )

    async def post(request):
        nonlocal now
        if request.host != "127.0.0.1:8765" or request.headers.get("X-Session") != nonce:
            raise web.HTTPForbidden()
        payload = await request.json()
        async with lock:
            out = []

            async def capture(uid, m):
                if uid == owner:
                    out.append(m)

            if payload.get("advance"):
                with engine.begin() as c:
                    due = query(
                        c, "SELECT min(due) AS first FROM alarms WHERE state='waiting'"
                    ).one()["first"]
                if payload["advance"] == "due" and due:
                    now = max(due, now)
                else:
                    now += timedelta(minutes=1)
                while await deliver(engine, capture, now):
                    pass
            else:
                out = await asyncio.to_thread(
                    dialog.handle,
                    owner,
                    payload.get("text", ""),
                    payload.get("button", ""),
                    now,
                    browser_zone=payload.get("deviceZone"),
                )
            with engine.begin() as c:
                tz = c.exec_driver_sql("SELECT zone FROM chats WHERE owner=1").scalar()
                tasks = query(
                    c,
                    "SELECT title,state,due,hard_due FROM tasks t JOIN alarms a ON t.id=a.task WHERE NOT t.done ORDER BY created",
                ).all()
            tz = tz or "Europe/Amsterdam"
            return web.json_response(
                {
                    "messages": out,
                    "clock": show(now, tz),
                    "zone": tz,
                    "tasks": [
                        {
                            "title": t["title"],
                            "state": t["state"],
                            "time": show(t["due"], tz),
                            "hard": show(t["hard_due"], tz) if t["hard_due"] else None,
                        }
                        for t in tasks
                    ],
                    "model": bool(key),
                }
            )

    app = web.Application(client_max_size=8192)
    app.add_routes([web.get("/", index), web.post("/turn", post)])
    return app


def announce_ready(message):
    # aiohttp calls this only after binding the listening socket.
    print(message, flush=True)
    if "--open" in sys.argv[1:]:
        try:
            if webbrowser.open("http://127.0.0.1:8765/"):
                return
        except OSError, webbrowser.Error:
            pass
        print("Open http://127.0.0.1:8765/ in your browser.", flush=True)


if __name__ == "__main__":
    load_dotenv()
    with isolated() as engine:
        web.run_app(
            app_for(engine, os.getenv("GROQ_API_KEY", "")),
            host="127.0.0.1",
            port=8765,
            access_log=None,
            print=announce_ready,
        )
