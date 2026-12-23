"""Automatic /docs, /redoc, /openapi.json (Phase 6 step 1).

Docs must be FastAPI-style automatic, lazily built, cached until routes
change, disableable, and free on the request hot path.
"""

from jsweb import Blueprint, JsWebApp
from jsweb.testclient import TestClient


def _app_with_route(**kwargs):
    app = JsWebApp(**kwargs)

    @app.get("/users/{uid}", tags=["users"])
    async def user(uid: int, q: str = "x"):
        return {"id": uid, "q": q}

    return app


def test_docs_automatic_no_setup_call():
    client = TestClient(_app_with_route())
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
    r = client.get("/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert spec["info"] == {"title": "JsWeb", "version": "1.0.0"}
    assert "/users/{uid}" in spec["paths"]
    params = {
        (p["name"], p["in"]) for p in spec["paths"]["/users/{uid}"]["get"]["parameters"]
    }
    assert ("uid", "path") in params and ("q", "query") in params
    # Docs routes never document themselves.
    assert "/docs" not in spec["paths"]
    assert "/redoc" not in spec["paths"]
    assert "/openapi.json" not in spec["paths"]


def test_custom_title_version_description_and_urls():
    app = _app_with_route(
        title="My API",
        version="2.5",
        description="Things",
        docs_url="/api-docs",
        redoc_url="/api-redoc",
        openapi_url="/api/openapi.json",
    )
    client = TestClient(app)
    assert client.get("/docs").status_code == 404
    docs = client.get("/api-docs")
    assert docs.status_code == 200
    assert "/api/openapi.json" in docs.text  # UI points at custom spec URL
    assert client.get("/api-redoc").status_code == 200
    spec = client.get("/api/openapi.json").json()
    assert spec["info"] == {
        "title": "My API",
        "version": "2.5",
        "description": "Things",
    }


def test_each_docs_url_can_be_disabled():
    client = TestClient(_app_with_route(docs_url=None))
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 200

    client = TestClient(_app_with_route(redoc_url=None))
    assert client.get("/redoc").status_code == 404
    assert client.get("/docs").status_code == 200

    client = TestClient(_app_with_route(openapi_url=None))
    assert client.get("/openapi.json").status_code == 404

    client = TestClient(
        _app_with_route(docs_url=None, redoc_url=None, openapi_url=None)
    )
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/users/42").status_code == 200


def test_schema_lazy_and_cached():
    app = _app_with_route()
    client = TestClient(app)
    # Normal requests never build the schema.
    assert app._openapi_cache is None
    assert client.get("/users/42").status_code == 200
    assert app._openapi_cache is None
    # First docs access builds it; repeats serve the cached object.
    first = client.get("/openapi.json").json()
    cache_after_first = app._openapi_cache
    assert cache_after_first is not None
    second = client.get("/openapi.json").json()
    assert first == second
    assert app._openapi_cache is cache_after_first
    assert app.openapi() is cache_after_first[1]


def test_cache_invalidated_when_routes_added():
    app = JsWebApp()
    client = TestClient(app)
    assert client.get("/openapi.json").json()["paths"] == {}

    @app.get("/late/{lid}")
    async def late(lid: int):
        return {"id": lid}

    assert "/late/{lid}" in client.get("/openapi.json").json()["paths"]

    bp = Blueprint("api", url_prefix="/api")

    @bp.get("/items")
    async def items():
        return []

    app.register_blueprint(bp)
    assert "/api/items" in client.get("/openapi.json").json()["paths"]


def test_blueprint_routes_in_docs():
    app = JsWebApp()
    bp = Blueprint("api", url_prefix="/api")

    @bp.post("/items", status_code=201)
    async def create(name: str):
        return {"name": name}

    app.register_blueprint(bp)
    spec = TestClient(app).get("/openapi.json").json()
    assert "201" in spec["paths"]["/api/items"]["post"]["responses"]


def test_setup_openapi_docs_still_works_and_is_idempotent():
    from jsweb.docs import setup_openapi_docs

    app = _app_with_route()
    setup_openapi_docs(app, title="T", version="2")
    setup_openapi_docs(app, title="T2", version="3", docs_url="/api-docs")
    client = TestClient(app)
    spec = client.get("/openapi.json").json()
    assert spec["info"]["title"] == "T2"
    assert spec["info"]["version"] == "3"
    assert "/users/{uid}" in spec["paths"]
    assert "/docs" not in spec["paths"]
    assert client.get("/docs").status_code == 404  # moved, not duplicated
    assert client.get("/api-docs").status_code == 200
    docs_endpoints = [e for e in app.router.endpoints if e.startswith("jsweb_docs")]
    assert len(docs_endpoints) == 3


def test_legacy_config_apps_get_docs_and_config_keys():
    class Config:
        API_TITLE = "Cfg API"
        API_VERSION = "9"
        OPENAPI_DOCS_URL = "/api-docs"

    app = _app_with_route()
    app = JsWebApp(Config())

    @app.get("/things")
    async def things():
        return []

    client = TestClient(app)
    assert client.get("/api-docs").status_code == 200
    assert client.get("/docs").status_code == 404
    info = client.get("/openapi.json").json()["info"]
    assert info == {"title": "Cfg API", "version": "9"}


def test_legacy_config_can_disable_docs():
    class Config:
        ENABLE_OPENAPI_DOCS = False

    client = TestClient(JsWebApp(Config()))
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_constructor_overrides_config():
    class Config:
        ENABLE_OPENAPI_DOCS = False
        API_TITLE = "Cfg API"

    app = JsWebApp(Config(), title="Explicit", docs_url="/docs")
    client = TestClient(app)
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 404  # config disabled
    assert app.title == "Explicit"


def test_user_route_wins_over_docs_url():
    app = JsWebApp()

    @app.get("/docs")
    async def my_docs():
        return {"mine": True}

    client = TestClient(app)
    assert client.get("/docs").json() == {"mine": True}
    assert client.get("/openapi.json").status_code == 200
