<p align="center">
  <a href="https://jsweb-tech.github.io/jsweb/" target="_blank">
    <img src="https://github.com/Jsweb-Tech/jsweb/blob/main/images/jsweb-main-logo.png?raw=true" alt="JsWeb Logo" width="300">
  </a>
</p>

<h1 align="center">JsWeb</h1>

<p align="center">
  <strong>FastAPI-style APIs. Flask-style full-stack. One lightweight ASGI framework.</strong>
</p>

<p align="center">
  Typed parameters, dependency injection, JWT/OAuth2 security, WebSockets, caching and
  auto-generated OpenAPI docs — plus Jinja2 templates, forms, an admin panel and a CLI,
  in a single pure-Python package with a very small core.
</p>

<p align="center">
  <a href="https://pypi.org/project/jsweb/"><img src="https://img.shields.io/pypi/v/jsweb" alt="PyPI version"></a>
  <a href="https://pypi.org/project/jsweb/"><img src="https://img.shields.io/pypi/pyversions/jsweb" alt="Python versions"></a>
  <a href="https://pypi.org/project/jsweb/"><img src="https://img.shields.io/pypi/dm/jsweb" alt="PyPI downloads"></a>
  <a href="https://github.com/Jsweb-Tech/jsweb/actions/workflows/tests.yml"><img src="https://github.com/Jsweb-Tech/jsweb/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://github.com/Jsweb-Tech/jsweb/blob/main/LICENSE"><img src="https://img.shields.io/github/license/Jsweb-Tech/jsweb" alt="License"></a>
</p>

<p align="center">
  <a href="https://jsweb-tech.github.io/jsweb">Documentation</a> ·
  <a href="https://discord.gg/cqg5wgEVhP">Discord</a> ·
  <a href="https://github.com/Jsweb-Tech/jsweb/issues">Issues</a> ·
  <a href="https://github.com/sponsors/Jones-peter">Sponsor</a>
</p>

---

## Why JsWeb?

Most Python developers end up choosing between two worlds: a modern API framework
(FastAPI) **or** a batteries-included full-stack framework (Django/Flask + extensions).
JsWeb is built to be both, without the weight of either:

- **⚡ Fast by design** — handler "plans" are compiled once at route registration, the
  middleware stack is built once (not per request), dynamic routes are indexed by first
  path segment, and JSON uses [orjson](https://github.com/ijl/orjson) when available.
  In our in-process benchmark JsWeb serves simple routes several times faster than
  FastAPI (see [Benchmarks](#benchmarks) — with honest caveats).
- **🧠 Typed, validated, documented** — declare `uid: int` or a Pydantic model and you get
  parsing, `422` validation errors, and an OpenAPI schema at `/docs` and `/redoc` for free.
- **🔐 Secure by default** — CSRF protection for cookie-based routes, security headers,
  scrypt password hashing, JWT + OAuth2 + API-key schemes, rate limiting, request IDs.
- **🧩 Full-stack when you want it** — Jinja2 templates, forms with validation, sessions,
  an auto-generated admin panel, blueprints, SQLAlchemy (sync **and** async) with Alembic
  migrations, and a project-scaffolding CLI. All optional: a pure API app never imports
  the database stack.
- **📦 Lightweight core** — no mandatory SQLAlchemy/Alembic. Extras pull in only what you
  use: `jsweb[db]`, `jsweb[fast]`, `jsweb[cache]`.

## Features

| Area | What you get |
|---|---|
| Routing | `@app.get/post/put/delete/patch`, typed path params (`/users/{uid}` or `/users/<int:uid>`), blueprints |
| Validation | Typed query/header/cookie/body params, Pydantic v2 models, dataclasses, `response_model` filtering |
| Dependency injection | `Depends(...)`, sub-dependencies, `yield` dependencies with cleanup, per-request caching, test overrides |
| Security | JWT (`create_access_token`/`decode_token`), OAuth2 password bearer + scopes, HTTP Basic/Bearer, API keys (header/query/cookie), CSRF, security headers, password hashing |
| Real-time | WebSockets (`@app.websocket`), Server-Sent Events (`EventSourceResponse`), streaming & file responses |
| Performance | Compiled handler plans, orjson extra, response caching (`@cache`), rate limiting |
| Background work | `BackgroundTasks` — run work after the response is sent |
| Database | Optional SQLAlchemy 2.0, sync + async (`init_async_db`/`get_async_session`), Alembic migrations |
| Full-stack | Jinja2 templates, forms, sessions/auth, auto admin panel, static files, CLI (`jsweb new/run/db`) |
| Docs & testing | OpenAPI 3 at `/docs`, `/redoc`, `/openapi.json`; built-in `TestClient`; `/healthz` health-check helper |

## Installation

```bash
pip install jsweb
```

Optional extras — install only what you use:

```bash
pip install "jsweb[fast]"    # orjson: faster JSON serialization
pip install "jsweb[db]"      # SQLAlchemy + Alembic (sync & async ORM, migrations)
pip install "jsweb[cache]"   # Redis-backed cache
pip install "jsweb[db,fast,cache]"
```

Requires Python 3.10+.

## Quickstart

Create `main.py`:

```python
from pydantic import BaseModel

from jsweb import JsWebApp

app = JsWebApp(title="My API", version="1.0.0")


class Item(BaseModel):
    name: str
    price: float


@app.get("/")
async def root():
    return {"message": "Hello from JsWeb!"}


@app.get("/users/{uid}")
async def get_user(uid: int, q: str = "x"):
    return {"id": uid, "q": q}


@app.post("/items", status_code=201, csrf_exempt=True)
async def create_item(item: Item):
    return item
```

Docs are automatic — no setup call. Disable them in production with
`JsWebApp(docs_url=None, redoc_url=None, openapi_url=None)`.

Run it:

```bash
uvicorn main:app --reload
```

Then open:

- <http://127.0.0.1:8000/> → `{"message": "Hello from JsWeb!"}`
- <http://127.0.0.1:8000/users/42?q=hi> → `{"id": 42, "q": "hi"}`
- <http://127.0.0.1:8000/docs> → interactive Swagger UI (ReDoc at `/redoc`)

> **Why `csrf_exempt=True`?** JsWeb protects cookie-authenticated, state-changing routes
> with CSRF tokens by default. Stateless JSON APIs should opt out per route with
> `csrf_exempt=True` (requests carrying an `Authorization` header are exempt automatically).
> Browser form routes should keep CSRF on. See the
> [security docs](https://jsweb-tech.github.io/jsweb/security/).

Prefer a full-stack project scaffold instead of a single file?

```bash
jsweb new my_project
cd my_project
jsweb run --reload
```

## Typed parameters & dependency injection

```python
from typing import Annotated

from jsweb import Depends, Header, HTTPException, JsWebApp, Query

app = JsWebApp()


def pagination(skip: int = 0, limit: int = 10):
    return {"skip": skip, "limit": limit}


async def require_token(x_token: str = Header(default="")):
    if x_token != "secret-token":
        raise HTTPException(401, "Invalid or missing X-Token header")
    return x_token


@app.get("/items", dependencies=[Depends(require_token)])
async def list_items(
    page: Annotated[dict, Depends(pagination)],
    tags: Annotated[list[str], Query()] = [],
):
    return {"page": page, "tags": tags}
```

Dependencies can be sync or async, depend on other dependencies, `yield` a value with
cleanup after the response, and be swapped in tests via `app.dependency_overrides`.
Invalid input (e.g. `/users/nope` for `uid: int`) returns a FastAPI-shaped `422`:
`{"detail": [{"loc": ["path", "uid"], "msg": "...", "type": "..."}]}`.

## Security: JWT + OAuth2

```python
import os

from pydantic import BaseModel

from jsweb import (
    Depends,
    HTTPException,
    JsWebApp,
    OAuth2PasswordBearer,
    Security,
    SecurityScopes,
    create_access_token,
    decode_token,
)

app = JsWebApp()
SECRET = os.environ["JWT_SECRET"]  # long random string, never hard-code in production

oauth2 = OAuth2PasswordBearer(tokenUrl="/token", scopes={"read": "Read your data"})


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/token", csrf_exempt=True)
async def login(form: LoginIn):
    user = authenticate(form.username, form.password)  # your user lookup
    if not user:
        raise HTTPException(401, "Incorrect username or password")
    token = create_access_token(
        {"sub": user.username, "scope": "read"}, SECRET, expires_minutes=30
    )
    return {"access_token": token, "token_type": "bearer"}


async def current_user(security_scopes: SecurityScopes, token: str = Depends(oauth2)):
    payload = decode_token(token, SECRET)  # raises HTTPException(401) if invalid/expired
    have = payload.get("scope", "").split()
    for scope in security_scopes.scopes:
        if scope not in have:
            raise HTTPException(403, "Not enough permissions")
    return payload["sub"]


@app.get("/me")
async def me(username: str = Security(current_user, scopes=["read"])):
    return {"username": username}
```

Also built in: `HTTPBasic`, `HTTPBearer`, `APIKeyHeader`, `APIKeyQuery`, `APIKeyCookie`,
plus session auth, CSRF and `generate_password_hash`/`check_password_hash` (scrypt) for
browser apps. Full guide: [Security](https://jsweb-tech.github.io/jsweb/security/).

## WebSockets

```python
from jsweb import JsWebApp

app = JsWebApp()


@app.websocket("/ws")
async def ws(websocket):
    await websocket.accept()
    await websocket.send_text("connected")
    while True:
        message = await websocket.receive_text()
        await websocket.send_text(f"echo: {message}")
```

JSON helpers (`send_json`/`receive_json`), path parameters and close codes are covered in
[WebSockets](https://jsweb-tech.github.io/jsweb/websockets/).

## Caching & rate limiting

```python
from jsweb import JsWebApp
from jsweb.cache import cache
from jsweb.ratelimit import RateLimitMiddleware

app = JsWebApp()
app.add_middleware(RateLimitMiddleware, requests=100, window=60)  # 100 req / 60 s per client


@app.get("/expensive")
@cache(ttl=60)
async def expensive():
    return {"result": compute_something_slow()}
```

The default cache is in-process memory; install `jsweb[cache]` and pass a shared
`RedisCache` backend (`@cache(ttl=60, backend=RedisCache(...))`) to share cached
responses across workers. See
[Cache & rate limiting](https://jsweb-tech.github.io/jsweb/cache-and-rate-limiting/).

## Benchmarks

In-process ASGI benchmark (direct ASGI calls, no network/server), same machine,
median of rounds, 2026-12-23. Higher is better.

| Scenario | JsWeb (req/s) | FastAPI (req/s) | Speedup |
|---|---:|---:|---:|
| Plain `GET /hello` | ~65,900 | ~15,300 | ~4.3× |
| Dynamic `GET /users/42` | ~57,300 | ~12,100 | ~4.7× |
| Typed params (`uid: int, q: str`) | ~40,000 | ~9,500 | ~4.2× |
| `POST` body validation (Pydantic) | ~39,700 | ~9,000 | ~4.4× |
| Dependency injection | ~56,100 | ~10,900 | ~5.1× |
| 100 dynamic routes registered | ~57,800 | — | — |
| JWT-authenticated route (OAuth2 bearer + HS256 verify) | ~22,600 | ~7,900 | ~2.8× |
| Cache hit (`@cache`, in-memory) | ~39,100 | no built-in cache | — |
| WebSocket echo (msg/s, one connection) | ~80,000 | ~74,000 | ~1.1× |

**Read this before quoting the numbers:**

- These are **in-process** numbers: they measure framework overhead only. There is no
  network, no uvicorn, no TLS, no database. Real-world throughput will be far lower and
  dominated by I/O and your handler code.
- Payloads are tiny (`{"msg": "hello"}`-sized). Large payloads, streaming and DB-bound
  handlers compress the gap considerably.
- It is a **same-machine, same-day comparison** against the FastAPI version installed in
  the benchmark environment — not a claim that JsWeb is "the world's fastest framework",
  and not a substitute for benchmarking your own workload.
- What it does show: JsWeb's per-request overhead (routing, validation, DI, JSON) is
  several times lower than FastAPI's on small API routes, because handler plans and the
  middleware stack are compiled once instead of being rebuilt per request.

Reproduce it yourself from a clone of this repo:

```bash
pip install fastapi   # optional, for the comparison column
python benchmarks/bench_asgi.py
```

Full methodology: [Benchmarks](https://jsweb-tech.github.io/jsweb/benchmarks/).

## JsWeb vs FastAPI

An honest comparison — FastAPI is a mature, excellent framework with a huge ecosystem.
JsWeb aims to match its API ergonomics, beat its per-request overhead, and add the
full-stack pieces FastAPI deliberately leaves to other libraries.

| | JsWeb | FastAPI |
|---|---|---|
| Typed params + Pydantic validation | ✅ | ✅ |
| Dependency injection + overrides | ✅ | ✅ |
| OpenAPI `/docs` + `/redoc` | ✅ | ✅ |
| JWT / OAuth2 / API-key security schemes | ✅ built in | ✅ (via `fastapi.security`) |
| WebSockets, SSE, streaming, background tasks | ✅ | ✅ |
| Templates, forms, sessions, admin panel | ✅ built in | ❌ bring your own |
| ORM + migrations | ✅ optional extra (SQLAlchemy/Alembic) | ❌ bring your own |
| Response cache + rate limiting | ✅ built in | ❌ bring your own |
| CSRF protection by default | ✅ | ❌ |
| Project scaffolding CLI | ✅ `jsweb new` | ❌ |
| Per-request overhead (our benchmark) | lower (see above) | higher |
| Ecosystem, community, third-party packages | small, growing | very large |
| Maturity / production track record | younger (beta) | battle-tested |

Coming from FastAPI? Most code translates mechanically — see
[Migrating from FastAPI](https://jsweb-tech.github.io/jsweb/migration-from-fastapi/).

## Documentation

Full documentation: **<https://jsweb-tech.github.io/jsweb>**

- [Getting started](https://jsweb-tech.github.io/jsweb/getting-started/) — install, first app, project scaffold
- [Routing](https://jsweb-tech.github.io/jsweb/routing/) · [Validation](https://jsweb-tech.github.io/jsweb/validation/) · [Dependency injection](https://jsweb-tech.github.io/jsweb/dependency-injection/)
- [Security](https://jsweb-tech.github.io/jsweb/security/) — JWT, OAuth2, API keys, CSRF
- [WebSockets](https://jsweb-tech.github.io/jsweb/websockets/) · [Background tasks & streaming](https://jsweb-tech.github.io/jsweb/background-tasks/)
- [Database](https://jsweb-tech.github.io/jsweb/database/) · [Cache & rate limiting](https://jsweb-tech.github.io/jsweb/cache-and-rate-limiting/) · [Middleware](https://jsweb-tech.github.io/jsweb/middleware/)
- [Testing](https://jsweb-tech.github.io/jsweb/testing/) · [Deployment](https://jsweb-tech.github.io/jsweb/deployment/) · [Benchmarks](https://jsweb-tech.github.io/jsweb/benchmarks/)
- Full-stack: [Templating](https://jsweb-tech.github.io/jsweb/templating/) · [Forms](https://jsweb-tech.github.io/jsweb/forms/) · [Admin](https://jsweb-tech.github.io/jsweb/admin/) · [Blueprints](https://jsweb-tech.github.io/jsweb/blueprints/) · [CLI](https://jsweb-tech.github.io/jsweb/cli/)

## Contributing

Contributions are welcome — bug reports, docs fixes, features and benchmarks alike.

1. Fork the repository and create a feature branch.
2. Install dev dependencies: `pip install -e ".[dev]"`.
3. Make your change and add tests under `Tests/`.
4. Run the test suite: `python -m pytest`.
5. Open a pull request describing what changed and why.

See [CONTRIBUTING.md](CONTRIBUTING.md) for details, and join the
[Discord](https://discord.gg/cqg5wgEVhP) to discuss ideas.

## License

MIT — see [LICENSE](LICENSE). Copyright © 2025 Jones Peter.

<p align="center">
  Made and maintained by <a href="https://github.com/Jones-peter">Jones Peter</a> and the JsWeb community.
</p>
