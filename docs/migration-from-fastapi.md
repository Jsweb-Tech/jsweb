# Migrating from FastAPI

JsWeb's API layer is deliberately FastAPI-shaped, so most applications translate
mechanically: same typed signatures, same Pydantic models, same `422` error format,
same `/docs`. This page is the mapping, plus the handful of real differences.

## Side by side

=== "FastAPI"

    ```python
    from fastapi import Depends, FastAPI, Header, HTTPException
    from pydantic import BaseModel

    app = FastAPI(title="My API")


    class Item(BaseModel):
        name: str
        price: float


    @app.get("/users/{uid}")
    async def get_user(uid: int, q: str = "x"):
        return {"id": uid, "q": q}


    @app.post("/items", status_code=201)
    async def create_item(item: Item):
        return item
    ```

=== "JsWeb"

    ```python
    from jsweb import Depends, Header, HTTPException, JsWebApp
    from pydantic import BaseModel

    app = JsWebApp(title="My API")


    class Item(BaseModel):
        name: str
        price: float


    @app.get("/users/{uid}")
    async def get_user(uid: int, q: str = "x"):
        return {"id": uid, "q": q}


    @app.post("/items", status_code=201, csrf_exempt=True)
    async def create_item(item: Item):
        return item


    ```

## Name mapping

| FastAPI | JsWeb |
|---|---|
| `FastAPI(...)` | `JsWebApp(...)` |
| `APIRouter` + `include_router` | `Blueprint` + `register_blueprint` (alias `include_router`) |
| `Depends`, `Security` | `Depends`, `Security` (same names) |
| `Query`, `Header`, `Cookie`, `Path`, `Body` | same names |
| `HTTPException`, `status` | same names |
| `response_model=`, `status_code=`, `tags=` | same route options |
| `app.dependency_overrides` | same |
| `fastapi.security.HTTPBearer` etc. | `jsweb.HTTPBearer`, `HTTPBasic`, `APIKeyHeader/Query/Cookie`, `OAuth2PasswordBearer` |
| `BackgroundTasks` | `BackgroundTasks` (`add_task`) |
| `StreamingResponse`, `FileResponse` | same names (+ `EventSourceResponse` for SSE) |
| `@app.websocket("/ws")` | same; `websocket.accept/send_text/receive_text` |
| `CORSMiddleware`, `GZipMiddleware`, `TrustedHostMiddleware` (Starlette) | same names, `app.add_middleware(...)` |
| `TestClient` (httpx-based) | `jsweb.TestClient` (built in, in-process) |
| Docs at `/docs`, `/redoc`, `/openapi.json` | same URLs, automatic (same constructor options) |
| `uvicorn main:app` | identical — JsWeb is a standard ASGI app |

JWT helpers are built in rather than bring-your-own:
`create_access_token(data, secret, expires_minutes=30)` and `decode_token(token, secret)`
replace the usual `python-jose`/`PyJWT` boilerplate ([Security](security.md)).

## Real differences

### 1. CSRF is on by default

FastAPI has no CSRF protection; JsWeb protects cookie-authenticated state-changing
routes by default. Stateless API routes opt out per route:

```python
@app.post("/items", status_code=201, csrf_exempt=True)
```

Requests carrying an `Authorization` header are exempt automatically, so
token-authenticated routes usually need no change. See
[Security](security.md#csrf-protection).

### 2. OpenAPI docs are automatic, same as FastAPI

`/docs`, `/redoc` and `/openapi.json` are served with no setup call, and the
schema is built lazily and cached until routes change. Constructor options
match FastAPI's: `title`, `version`, `description`, `docs_url`, `redoc_url`,
`openapi_url` (set any URL to `None` to disable it, e.g. in production).

### 3. Routers are blueprints

```python
from jsweb import Blueprint

users_bp = Blueprint("users", url_prefix="/users")

@users_bp.get("/{uid}")
async def get_user(uid: int):
    return {"id": uid}

app.register_blueprint(users_bp)
```

Blueprints also carry templates/static files for full-stack modules
([Blueprints](blueprints.md)).

### 4. Extras are optional installs

Database (`jsweb[db]`), orjson (`jsweb[fast]`) and Redis cache (`jsweb[cache]`) are
extras, so a migrated API stays lean until you opt in. Things FastAPI leaves to other
libraries are built in if you want them: templates, forms, sessions, admin, response
caching, rate limiting, CLI scaffolding.

### 5. Classic handlers still exist

JsWeb also accepts Flask-style `(req, **path_params)` handlers and
`/users/<int:uid>` paths, which is how the full-stack features (templates/forms) are
usually written. Migrated typed handlers don't need to change.

## Migration checklist

1. `pip install jsweb` (add `[fast]` for orjson; `[db]`/`[cache]` if needed).
2. Replace imports: `fastapi` → `jsweb`, `FastAPI` → `JsWebApp`,
   `APIRouter` → `Blueprint`.
3. Check `/docs` — it is already there; set `docs_url=None` etc. to disable in production.
4. Add `csrf_exempt=True` to stateless `POST/PUT/PATCH/DELETE` API routes
   (skip token-authenticated ones — already exempt).
5. Swap JWT library calls for `create_access_token`/`decode_token`, or keep your
   existing library — it works unchanged.
6. Point tests at `jsweb.TestClient`; dependency overrides work the same.
7. Run your test suite, then benchmark your real workload
   ([Benchmarks](benchmarks.md) explains how, and what to expect).

## What you gain

- Lower per-request overhead on API routes ([Benchmarks](benchmarks.md), with caveats).
- Full-stack pieces in the same framework when you need them: Jinja2 templates, forms,
  sessions, admin panel, migrations, CLI.
- CSRF + security headers by default, built-in cache/rate-limiting/request IDs.

## What you give up

- FastAPI's much larger ecosystem and community; some third-party FastAPI packages
  won't drop in unchanged (pure ASGI middleware generally will).
- Maturity: JsWeb is younger and beta. Pin versions and keep your test suite close.
