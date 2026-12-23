"""Phase 3: FastAPI core API parity + security hardening."""

import dataclasses
import gzip
import threading
from typing import Annotated, Optional

import pytest
from pydantic import BaseModel

from jsweb import (
    Body,
    Cookie,
    CORSMiddleware,
    Depends,
    GZipMiddleware,
    Header,
    HTTPException,
    JsWebApp,
    Query,
    TestClient,
    TrustedHostMiddleware,
)


class Item(BaseModel):
    name: str
    price: float
    secret: str = "hidden"


class ItemOut(BaseModel):
    name: str
    price: float


@pytest.fixture()
def app():
    return JsWebApp()


@pytest.fixture()
def client(app):
    return TestClient(app)


# -- typed params ---------------------------------------------------------


def test_typed_path_query_header_cookie(app, client):
    @app.get("/users/{uid}")
    async def user(
        uid: int,
        q: str = "x",
        x_token: str = Header(default="none"),
        session: str = Cookie(default="anon"),
    ):
        return {"id": uid, "q": q, "tok": x_token, "s": session}

    r = client.get(
        "/users/42?q=y", headers={"x-token": "abc"}, cookies={"session": "s1"}
    )
    assert r.status_code == 200
    assert r.json() == {"id": 42, "q": "y", "tok": "abc", "s": "s1"}


def test_annotated_query_and_list(app, client):
    @app.get("/search")
    async def search(
        tags: Annotated[list[str], Query()] = None, limit: Annotated[int, Query()] = 10
    ):
        return {"tags": tags or [], "limit": limit}

    r = client.get("/search?tags=a&tags=b&limit=3")
    assert r.json() == {"tags": ["a", "b"], "limit": 3}


def test_validation_422_shape(app, client):
    @app.get("/users/{uid}")
    async def user(uid: int, q: int = 1):
        return {"id": uid}

    r = client.get("/users/nope?q=zz")
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert {tuple(d["loc"]) for d in detail} == {("path", "uid"), ("query", "q")}


def test_missing_required_query_422(app, client):
    @app.get("/need")
    async def need(q: str):
        return {"q": q}

    assert client.get("/need").status_code == 422


def test_body_model_dataclass_dict(app, client):
    @dataclasses.dataclass
    class Point:
        x: int
        y: int

    @app.post("/items", status_code=201, csrf_exempt=True)
    async def create(item: Item):
        return item

    @app.post("/points", csrf_exempt=True)
    async def point(p: Point):
        return {"x": p.x, "y": p.y}

    @app.post("/raw", csrf_exempt=True)
    async def raw(payload: dict = Body()):
        return payload

    r = client.post("/items", json={"name": "a", "price": 1.5})
    assert r.status_code == 201 and r.json()["name"] == "a"
    assert client.post("/points", json={"x": 1, "y": 2}).json() == {"x": 1, "y": 2}
    assert client.post("/raw", json={"k": 1}).json() == {"k": 1}
    assert client.post("/items", json={"name": "a"}).status_code == 422


def test_invalid_json_422_not_silent(app, client):
    @app.post("/items", csrf_exempt=True)
    async def create(item: Item):
        return item

    r = client.post(
        "/items", content=b"{not json", headers={"content-type": "application/json"}
    )
    assert r.status_code == 422


def test_old_style_handler_still_works(app, client):
    @app.route("/old/<int:uid>")
    async def old(req, uid):
        return {"id": uid, "path": req.path}

    assert client.get("/old/7").json() == {"id": 7, "path": "/old/7"}


def test_return_serialization_and_response_model(app, client):
    @app.get("/item", response_model=ItemOut)
    async def item():
        return {"name": "a", "price": 2.0, "secret": "nope"}

    @app.get("/list")
    async def lst():
        return [1, 2, 3]

    assert client.get("/item").json() == {"name": "a", "price": 2.0}
    assert client.get("/list").json() == [1, 2, 3]


def test_method_shortcuts_and_status(app, client):
    @app.put("/thing", csrf_exempt=True)
    async def put_thing():
        return {"m": "put"}

    @app.delete("/thing", status_code=204, csrf_exempt=True)
    async def del_thing():
        return None

    assert client.put("/thing").json() == {"m": "put"}
    assert client.delete("/thing").status_code == 204
    r = client.post("/thing")
    assert r.status_code == 405
    assert "PUT" in r.headers.get("allow", "")


# -- dependency injection ---------------------------------------------------


def test_di_subdeps_yield_and_cache(app, client):
    events = []

    def base():
        events.append("base")
        return 10

    async def dep(v=Depends(base)):
        events.append("open")
        yield v + 1
        events.append("close")

    @app.get("/di")
    async def handler(a=Depends(dep), b=Depends(dep)):
        return {"a": a, "b": b}

    assert client.get("/di").json() == {"a": 11, "b": 11}
    assert events == ["base", "open", "close"]  # cached: ran once


def test_di_override(app, client):
    def real():
        return "real"

    @app.get("/who")
    async def who(v=Depends(real)):
        return {"v": v}

    assert client.get("/who").json() == {"v": "real"}
    app.dependency_overrides[real] = lambda: "fake"
    assert client.get("/who").json() == {"v": "fake"}


def test_di_typed_params_in_dependency(app, client):
    def pagination(skip: int = 0, limit: int = 10):
        return {"skip": skip, "limit": limit}

    @app.get("/page")
    async def page(p=Depends(pagination)):
        return p

    assert client.get("/page?skip=5").json() == {"skip": 5, "limit": 10}


# -- exceptions -------------------------------------------------------------


def test_http_exception_and_handlers(app, client):
    @app.get("/missing-thing")
    async def missing():
        raise HTTPException(404, "thing not found", headers={"x-why": "gone"})

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret internals /home/user/passwd")

    r = client.get("/missing-thing")
    assert r.status_code == 404 and r.json() == {"detail": "thing not found"}
    assert r.headers["x-why"] == "gone"

    r = client.get("/boom")
    assert r.status_code == 500
    assert "secret" not in r.text and "Traceback" not in r.text

    assert client.get("/no-such-route").status_code == 404


def test_custom_exception_handler(app, client):
    class Teapot(Exception):
        pass

    @app.exception_handler(Teapot)
    async def handle_teapot(req, exc):
        from jsweb import JSONResponse

        return JSONResponse({"detail": "teapot"}, status_code=418)

    @app.get("/tea")
    async def tea():
        raise Teapot()

    r = client.get("/tea")
    assert r.status_code == 418 and r.json() == {"detail": "teapot"}


# -- middleware -------------------------------------------------------------


def test_cors_preflight_and_simple(app, client):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://example.com"],
        allow_methods=["GET", "POST"],
        allow_headers=["x-token"],
    )

    @app.get("/data")
    async def data():
        return {"ok": True}

    r = client.options(
        "/data",
        headers={
            "origin": "https://example.com",
            "access-control-request-method": "POST",
            "access-control-request-headers": "x-token",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "https://example.com"
    r = client.get("/data", headers={"origin": "https://example.com"})
    assert r.headers["access-control-allow-origin"] == "https://example.com"
    r = client.get("/data", headers={"origin": "https://evil.com"})
    assert "access-control-allow-origin" not in r.headers


def test_gzip_middleware(app, client):
    app.add_middleware(GZipMiddleware, minimum_size=10)

    @app.get("/big")
    async def big():
        return {"data": "x" * 500}

    r = client.get("/big", headers={"accept-encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    assert b"x" * 10 in gzip.decompress(r.content)


def test_trusted_host(app, client):
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["example.com", "*.example.com"]
    )

    @app.get("/hi")
    async def hi():
        return {"ok": True}

    assert client.get("/hi", headers={"host": "example.com"}).status_code == 200
    assert client.get("/hi", headers={"host": "api.example.com"}).status_code == 200
    assert client.get("/hi", headers={"host": "evil.com"}).status_code == 400


def test_function_middleware(app, client):
    @app.middleware("http")
    async def add_header(req, call_next):
        response = await call_next(req)
        response.headers["x-custom"] = "yes"
        return response

    @app.get("/hi")
    async def hi():
        return {"ok": True}

    assert client.get("/hi").headers["x-custom"] == "yes"


# -- lifespan / sync threadpool ---------------------------------------------


def test_lifespan_and_events(app):
    events = []

    @app.on_startup
    async def startup():
        events.append("start")

    @app.on_shutdown
    def shutdown():
        events.append("stop")

    @app.get("/hi")
    async def hi():
        return {"ok": True}

    with TestClient(app) as client:
        assert events == ["start"]
        assert client.get("/hi").status_code == 200
    assert events == ["start", "stop"]


def test_sync_handler_runs_in_threadpool(app, client):
    main_thread = threading.get_ident()
    seen = {}

    @app.get("/sync")
    def sync_handler():
        seen["thread"] = threading.get_ident()
        return {"ok": True}

    assert client.get("/sync").json() == {"ok": True}
    assert seen["thread"] != main_thread


# -- OpenAPI ----------------------------------------------------------------


def test_openapi_signature_driven(app, client):
    @app.get("/users/{uid}", tags=["users"], response_model=ItemOut)
    async def user(uid: int, q: str = "x"):
        """Get a user."""
        return {"name": "a", "price": 1.0}

    @app.post("/items", status_code=201, csrf_exempt=True)
    async def create(item: Item):
        return item

    @app.route("/multi", methods=["GET", "POST"], csrf_exempt=True)
    async def multi(req):
        return {"ok": True}

    spec = app.openapi()
    assert "/users/{uid}" in spec["paths"]
    op = spec["paths"]["/users/{uid}"]["get"]
    params = {(p["name"], p["in"]) for p in op["parameters"]}
    assert ("uid", "path") in params and ("q", "query") in params
    assert op["tags"] == ["users"]
    assert "422" in op["responses"]
    post = spec["paths"]["/items"]["post"]
    assert "201" in post["responses"]
    assert "requestBody" in post
    assert set(spec["paths"]["/multi"]) == {"get", "post"}


def test_setup_openapi_docs_serves_spec(app, client):
    from jsweb.docs import setup_openapi_docs

    @app.get("/users/{uid}")
    async def user(uid: int):
        return {"id": uid}

    setup_openapi_docs(app, title="T", version="2")
    r = client.get("/openapi.json")
    assert r.status_code == 200
    assert "/users/{uid}" in r.json()["paths"]
    assert client.get("/docs").status_code == 200


# -- security hardening -------------------------------------------------------


class _Cfg:
    SECRET_KEY = "test-secret"


def test_csrf_on_by_default_for_cookie_routes():
    app = JsWebApp(_Cfg())
    client = TestClient(app)

    @app.post("/submit")
    async def submit(req):
        return {"ok": True}

    @app.post("/api/token", csrf_exempt=True)
    async def token_api():
        return {"ok": True}

    assert client.post("/submit", json={}).status_code == 403
    assert client.post("/api/token", json={}).status_code == 200
    # Bearer-token API clients are not cookie-authenticated: exempt.
    r = client.post("/submit", json={}, headers={"authorization": "Bearer abc"})
    assert r.status_code == 200


def test_security_headers_with_secret_key():
    app = JsWebApp(_Cfg())
    client = TestClient(app)

    @app.get("/hi")
    async def hi():
        return {"ok": True}

    r = client.get("/hi")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "referrer-policy" in r.headers
    # HSTS must not be sent over plain http
    assert "strict-transport-security" not in r.headers


def test_body_size_limit_413():
    class Cfg:
        MAX_REQUEST_BODY_SIZE = 16

    app = JsWebApp(Cfg())
    client = TestClient(app)

    @app.post("/echo", csrf_exempt=True)
    async def echo(payload: dict = Body()):
        return payload

    r = client.post("/echo", json={"data": "x" * 100})
    assert r.status_code == 413


def test_password_hashing_strong():
    from jsweb import check_password_hash, generate_password_hash

    hashed = generate_password_hash("correct horse battery staple")
    # Werkzeug default is scrypt (strong, salted, slow by design)
    assert hashed.startswith("scrypt:")
    assert check_password_hash(hashed, "correct horse battery staple")
    assert not check_password_hash(hashed, "wrong")


def test_status_alias():
    from jsweb import JSONResponse
    from jsweb.response import json as json_helper

    assert JSONResponse({}, status=201).status_code == 201
    assert json_helper({}, status=202).status_code == 202
