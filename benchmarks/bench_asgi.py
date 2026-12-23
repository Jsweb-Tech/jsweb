"""In-process ASGI benchmark: JsWeb vs FastAPI (optional).

No network/server involved: each request is a direct ASGI call, so numbers
measure framework overhead only. Run from the repo root:

    python benchmarks/bench_asgi.py [--calls 3000] [--rounds 3]

FastAPI is benchmarked only if installed. orjson use is reported if present.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time

from pydantic import BaseModel

from jsweb import Depends, JsWebApp, OAuth2PasswordBearer, Security, cache, create_access_token, decode_token
from jsweb.response import JSONResponse


class Item(BaseModel):
    name: str
    price: float


class _Config:
    pass


def build_jsweb_app():
    app = JsWebApp(_Config())

    @app.route("/hello")
    async def hello(req):
        return JSONResponse({"msg": "hello"})

    @app.route("/users/<int:uid>")
    async def user(req, uid):
        return JSONResponse({"id": uid})

    # Many dynamic routes sharing prefixes: stresses route resolution.
    for i in range(100):

        def make_handler(n):
            async def handler(req, item_id):
                return JSONResponse({"n": n, "id": item_id})

            return handler

        app.router.add_route(
            f"/section{i}/<int:item_id>",
            make_handler(i),
            methods=["GET"],
            endpoint=f"section{i}",
        )
    @app.get("/typed/{uid}")
    async def typed(uid: int, q: str = "x"):
        return {"id": uid, "q": q}

    @app.post("/items", status_code=201, csrf_exempt=True)
    async def create(item: Item):
        return item

    async def get_value():
        return 42

    @app.get("/di")
    async def di(v=Depends(get_value)):
        return {"v": v}

    oauth = OAuth2PasswordBearer(tokenUrl="/token")

    @app.get("/me")
    async def me(token=Security(oauth)):
        return {"sub": decode_token(token, "bench-secret")["sub"]}

    @app.get("/cached")
    @cache(ttl=60)
    async def cached():
        return {"msg": "cached", "n": 42}

    @app.websocket("/ws")
    async def ws(websocket):
        await websocket.accept()
        while True:
            msg = await websocket.receive_text()
            await websocket.send_text(msg)

    return app


def build_fastapi_app():
    try:
        from fastapi import FastAPI
    except ImportError:
        return None
    app = FastAPI()

    @app.get("/hello")
    async def hello():
        return {"msg": "hello"}

    @app.get("/users/{uid}")
    async def user(uid: int):
        return {"id": uid}

    @app.get("/typed/{uid}")
    async def typed(uid: int, q: str = "x"):
        return {"id": uid, "q": q}

    @app.post("/items", status_code=201)
    async def create(item: Item):
        return item

    async def get_value():
        return 42

    from fastapi import Depends as FDepends

    @app.get("/di")
    async def di(v=FDepends(get_value)):
        return {"v": v}

    from fastapi import WebSocket
    globals()['WebSocket'] = WebSocket  # resolve string annotation
    from fastapi.security import OAuth2PasswordBearer as FOAuth2

    foauth = FOAuth2(tokenUrl="/token")

    @app.get("/me")
    async def me(token=FDepends(foauth)):
        # Same stdlib JWT verify as JsWeb, isolating framework overhead.
        return {"sub": decode_token(token, "bench-secret")["sub"]}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        while True:
            msg = await websocket.receive_text()
            await websocket.send_text(msg)

    return app


async def call(app, path, method="GET", body=b"", query=b"", headers=None):
    headers = [(b"host", b"test")] + list(headers or [])
    if body:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body)).encode()))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "root_path": "",
        "headers": headers,
        "client": ("test", 1234),
        "server": ("test", 80),
    }

    async def receive():
        return {"type": "http.request", "body": body}

    async def send(message):
        pass

    await app(scope, receive, send)


async def bench(app, path, calls, rounds, **kw):
    await call(app, path, **kw)  # warm up
    rates = []
    for _ in range(rounds):
        start = time.perf_counter()
        for _ in range(calls):
            await call(app, path, **kw)
        rates.append(calls / (time.perf_counter() - start))
    return statistics.median(rates)


async def bench_websocket(app, calls, rounds):
    """Sequential echo round-trips over one connection."""
    rates = []
    for _ in range(rounds):
        scope = {
            "type": "websocket", "asgi": {"version": "3.0"},
            "http_version": "1.1", "scheme": "ws", "path": "/ws",
            "raw_path": b"/ws", "query_string": b"", "root_path": "",
            "headers": [(b"host", b"test")], "client": ("test", 1234),
            "server": ("test", 80), "subprotocols": [],
        }
        inbox = asyncio.Queue()
        outbox = asyncio.Queue()
        await inbox.put({"type": "websocket.connect"})

        async def receive():
            return await inbox.get()

        async def send(message):
            await outbox.put(message)

        task = asyncio.create_task(app(scope, receive, send))
        await outbox.get()  # accept
        start = time.perf_counter()
        for _ in range(calls):
            await inbox.put({"type": "websocket.receive", "text": "ping"})
            await outbox.get()
        rates.append(calls / (time.perf_counter() - start))
        await inbox.put({"type": "websocket.disconnect", "code": 1000})
        try:
            await asyncio.wait_for(task, timeout=5)
        except Exception:
            task.cancel()
    return statistics.median(rates)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=3000)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()

    try:
        import orjson  # noqa: F401

        print("orjson: installed (JsWeb JSON fast path active)")
    except ImportError:
        print("orjson: not installed (JsWeb uses stdlib json)")

    item_body = b'{"name": "widget", "price": 9.99}'
    token = create_access_token({"sub": "bench"}, "bench-secret")
    auth = [(b"authorization", f"Bearer {token}".encode())]
    cases = [
        ("/hello", {}),
        ("/users/42", {}),
        ("/typed/42", {"query": b"q=y"}),
        ("/items", {"method": "POST", "body": item_body}),
        ("/di", {}),
        ("/me", {"headers": auth}),
    ]
    apps = [("JsWeb", build_jsweb_app(),
             cases + [("/section99/7", {}), ("/cached", {})])]
    fastapi_app = build_fastapi_app()
    if fastapi_app is not None:
        apps.append(("FastAPI", fastapi_app, cases))

    for name, app, paths in apps:
        for path, kw in paths:
            rps = await bench(app, path, args.calls, args.rounds, **kw)
            label = f"{kw.get('method', 'GET')} {path}"
            print(f"{name} {label}: {rps:,.0f} req/s (in-process ASGI, median)")
        rps = await bench_websocket(app, args.calls, args.rounds)
        print(f"{name} WS /ws echo: {rps:,.0f} msg/s (in-process ASGI, median)")


if __name__ == "__main__":
    asyncio.run(main())
