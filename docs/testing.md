# Testing

JsWeb ships a `TestClient` that drives your app in-process over ASGI — no server, no
ports, no network. It works with plain asserts or pytest.

## Basics

```python title="test_main.py"
from jsweb import TestClient

from main import app

client = TestClient(app)


def test_root():
    r = client.get("/")
    assert r.status_code == 200
    assert r.json() == {"message": "Hello from JsWeb!"}


def test_typed_param():
    assert client.get("/users/42?q=hi").json() == {"id": 42, "q": "hi"}


def test_validation_error():
    r = client.get("/users/nope")
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["path", "uid"]
```

```bash
python -m pytest
```

## Requests

```python
r = client.post("/items", json={"name": "pen", "price": 1.5})
assert r.status_code == 201

r = client.get("/search", params={"q": "pen", "limit": 5},
               headers={"x-token": "secret-token"},
               cookies={"session": "s1"})

r = client.put("/items/1", json={"name": "pencil", "price": 2.0})
r = client.delete("/items/1")
assert r.status_code == 204
```

Responses expose `status_code`, `headers`, `text`, `content` (bytes), `json()` and
`is_success`. Raw bodies: `client.post(url, content=b"...", headers={...})`.

## Authenticated requests

```python
def test_me():
    login = client.post("/token", json={"username": "ada", "password": "…"})
    token = login.json()["access_token"]
    r = client.get("/me", headers={"authorization": f"Bearer {token}"})
    assert r.json() == {"username": "ada"}
```

## Overriding dependencies

The cleanest way to fake databases, external APIs and auth: swap the dependency, keep
the handler real.

```python
from main import app, get_db


def fake_db():
    return FakeSession()


def test_users():
    app.dependency_overrides[get_db] = fake_db
    try:
        r = client.get("/users")
        assert r.status_code == 200
    finally:
        app.dependency_overrides.clear()
```

A pytest fixture keeps this tidy:

```python
import pytest


@pytest.fixture()
def client():
    app.dependency_overrides[get_db] = fake_db
    yield TestClient(app)
    app.dependency_overrides.clear()
```

See [Dependency injection](dependency-injection.md#overriding-dependencies-in-tests).

## Lifespan events

Startup/shutdown handlers run when the client is used as a context manager:

```python
def test_startup():
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
    # shutdown handlers have run here
```

Use this form whenever your app initializes resources in `@app.on_startup`
(database pools, caches) that handlers depend on.

## What to test

- **Happy paths** for every route, asserting status *and* body shape.
- **Validation**: bad types, missing fields → `422` with the expected `loc`.
- **Auth**: no token → `401`, wrong scope → `403`, expired token → `401`.
- **CSRF**: cookie-authenticated POST without a token → `403`; API routes with
  `csrf_exempt=True` still work.
- **Response filtering**: `response_model` strips internal fields.

!!! tip "Test through the client, not the handler"
    Calling handler functions directly skips routing, validation, middleware and
    serialization — exactly the layers where integration bugs live. `TestClient`
    exercises the whole stack at in-process speed.
