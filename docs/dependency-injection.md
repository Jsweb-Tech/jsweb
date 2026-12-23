# Dependency Injection

Dependencies are reusable functions JsWeb calls before your handler — for auth checks,
pagination, database sessions, settings, anything shared. Declare them with `Depends`.

## Basics

```python
from jsweb import Depends, JsWebApp

app = JsWebApp()


def pagination(skip: int = 0, limit: int = 10):
    return {"skip": skip, "limit": limit}


@app.get("/items")
async def list_items(page=Depends(pagination)):
    return page

# GET /items?skip=5  →  {"skip": 5, "limit": 10}
```

Dependencies get the same typed-parameter treatment as handlers: `skip`/`limit` above
are parsed from the query string and documented in OpenAPI. They can be sync or async,
and can raise `HTTPException` to abort the request:

```python
from jsweb import Header, HTTPException


async def require_token(x_token: str = Header(default="")):
    if x_token != "secret-token":
        raise HTTPException(401, "Invalid or missing X-Token header")
    return x_token


@app.get("/private")
async def private(token=Depends(require_token)):
    return {"ok": True}
```

The `Annotated` spelling is equivalent:

```python
from typing import Annotated

@app.get("/items")
async def list_items(page: Annotated[dict, Depends(pagination)]):
    return page
```

## Sub-dependencies

Dependencies can depend on other dependencies; JsWeb resolves the whole tree:

```python
def get_settings():
    return {"db_url": "sqlite:///app.db"}


async def get_db(settings=Depends(get_settings)):
    ...


@app.get("/users")
async def list_users(db=Depends(get_db)):
    ...
```

## `yield` dependencies (setup + cleanup)

Yield a value and put cleanup after the `yield` — it runs after the response is sent,
even if the handler raises:

```python
async def get_session():
    session = open_session()
    try:
        yield session
    finally:
        session.close()


@app.get("/users")
async def list_users(session=Depends(get_session)):
    return session.query(...)
```

This is the standard pattern for database sessions, file handles and locks. For the
async database specifically, see [Database](database.md).

## Per-request caching

Within one request, the same dependency is executed **once** and its result reused,
even if several parameters (or sub-dependencies) ask for it:

```python
calls = 0

def base():
    global calls
    calls += 1
    return 10

async def dep(v=Depends(base)):
    yield v + 1

@app.get("/di")
async def handler(a=Depends(dep), b=Depends(dep)):
    return {"a": a, "b": b}   # base() and dep() each ran once
```

Pass `Depends(fn, use_cache=False)` to force re-execution.

## Route-level and app-level dependencies

For side-effect dependencies (auth guards, rate checks) whose return value you don't
need, attach them to the route or the whole app:

```python
# Every route in the app:
app = JsWebApp(dependencies=[Depends(require_token)])

# One route only:
@app.get("/admin/stats", dependencies=[Depends(require_token)])
async def stats():
    return {"users": 42}
```

## Overriding dependencies in tests

Swap any dependency without touching handler code:

```python
def real_service():
    return "real"

@app.get("/who")
async def who(v=Depends(real_service)):
    return {"v": v}

# In tests:
app.dependency_overrides[real_service] = lambda: "fake"
# GET /who → {"v": "fake"}

app.dependency_overrides.clear()   # restore
```

This is the cleanest way to fake databases, external APIs and auth in tests — see
[Testing](testing.md).

!!! tip "Keep dependencies small and typed"
    A dependency that declares typed parameters is self-documenting in `/docs` and
    fails fast with `422`/`401` before handler code runs. Prefer several small
    dependencies over one giant "context" object.
