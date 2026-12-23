# Getting Started

JsWeb works two ways: as a **single-file API framework** (FastAPI-style) and as a
**full-stack project** with templates, forms, database and admin (Flask/Django-style).
This page covers both. You can mix them in one app.

## Prerequisites

- Python 3.10+
- `pip`

## Installation

=== "Core"

    ```bash
    pip install jsweb
    ```

=== "With extras"

    ```bash
    pip install "jsweb[fast]"    # orjson: faster JSON
    pip install "jsweb[db]"      # SQLAlchemy + Alembic (sync & async)
    pip install "jsweb[cache]"   # Redis-backed cache
    pip install "jsweb[db,fast,cache]"
    ```

!!! tip "Use a virtual environment"
    ```bash
    python -m venv venv
    source venv/bin/activate        # Windows: venv\Scripts\activate
    pip install jsweb
    ```

The core install is deliberately small: no SQLAlchemy/Alembic unless you ask for
`jsweb[db]`, no Redis client unless you ask for `jsweb[cache]`.

## Your first API (single file)

Create `main.py`:

```python title="main.py"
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


Run it with uvicorn (installed as a JsWeb dependency):

```bash
uvicorn main:app --reload
```

| URL | Result |
|---|---|
| <http://127.0.0.1:8000/> | `{"message": "Hello from JsWeb!"}` |
| <http://127.0.0.1:8000/users/42?q=hi> | `{"id": 42, "q": "hi"}` |
| <http://127.0.0.1:8000/users/nope> | `422` with a validation detail list |
| <http://127.0.0.1:8000/docs> | Swagger UI |
| <http://127.0.0.1:8000/redoc> | ReDoc |
| <http://127.0.0.1:8000/openapi.json> | OpenAPI 3 schema |

Try the POST:

```bash
curl -X POST http://127.0.0.1:8000/items \
  -H "Content-Type: application/json" \
  -d '{"name": "pen", "price": 1.5}'
# → 201 {"name": "pen", "price": 1.5}
```

!!! warning "Why `csrf_exempt=True` on the POST?"
    JsWeb protects cookie-authenticated, state-changing routes with CSRF tokens by
    default. Stateless JSON APIs opt out per route with `csrf_exempt=True`; requests
    carrying an `Authorization` header are exempt automatically. Browser form routes
    should keep CSRF on. Details: [Security](security.md#csrf-protection).

!!! note "Docs are automatic"
    `/docs`, `/redoc` and `/openapi.json` are served with no setup call, and the
    schema is generated lazily on first access and cached until routes change —
    normal requests never pay for it. Customise via the constructor
    (`JsWebApp(title=..., version=..., docs_url=..., redoc_url=...,
    openapi_url=...)`), and disable docs in production by setting those URLs
    to `None`.

## Your first full-stack project

For server-rendered pages, forms, database and admin, scaffold a project:

```bash
jsweb new my_project
cd my_project
jsweb run --reload
```

Visit <http://127.0.0.1:8000>. The generated layout (`app.py`, `config.py`, `views.py`,
`models.py`, `templates/`, `static/`, …) is explained in
[Project structure](project-structure.md), and settings in
[Configuration](configuration.md).

Useful CLI commands:

```bash
jsweb run --reload --port 5000   # dev server (auto-reload, custom port)
jsweb run --reload --qr          # QR code for testing on your phone
jsweb db prepare -m "init"       # generate a migration (needs jsweb[db])
jsweb db upgrade                 # apply migrations
jsweb create-admin               # create an admin user
```

Full reference: [CLI](cli.md).

## Return values

Handlers can return plain Python values; JsWeb converts them:

```python
@app.get("/dict")
async def a():
    return {"ok": True}            # → JSON

@app.get("/list")
async def b():
    return [1, 2, 3]               # → JSON

@app.get("/page")
async def c():
    return "<h1>Hello</h1>"        # → HTML

@app.delete("/thing", status_code=204, csrf_exempt=True)
async def d():
    return None                    # → 204 No Content
```

Pydantic models, dataclasses and explicit response objects
(`JSONResponse`, `HTMLResponse`, `RedirectResponse`, `StreamingResponse`,
`FileResponse`, …) also work. See [Response types](response-types.md).

Sync handlers are fine too — they run in a threadpool so they don't block the event loop:

```python
@app.get("/sync")
def sync_handler():
    return {"ok": True}
```

## Next steps

1. [Routing](routing.md) — methods, path params, route options
2. [Validation](validation.md) — typed params, body models, `response_model`, 422s
3. [Dependency injection](dependency-injection.md) — `Depends`, yield deps, overrides
4. [Security](security.md) — JWT, OAuth2, API keys, CSRF
5. [Testing](testing.md) — the built-in `TestClient`
6. [Deployment](deployment.md) — uvicorn workers and the production checklist
