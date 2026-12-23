"""Phase 1 core-speed tests: indexed routing, middleware stack, JSON."""

import json as pyjson

import pytest

from jsweb.routing import NotFound, Router


def _handler(name):
    def handler(req, **params):
        return name

    handler.__name__ = name
    return handler


@pytest.mark.unit
def test_overlapping_dynamic_routes_keep_registration_order():
    router = Router()
    str_handler = _handler("by_name")
    int_handler = _handler("by_id")
    router.add_route("/users/<str:name>", str_handler, endpoint="by_name")
    router.add_route("/users/<int:uid>", int_handler, endpoint="by_id")

    handler, params = router.resolve("/users/42", "GET")
    assert handler is str_handler  # registered first, still wins
    assert params == {"name": "42"}


@pytest.mark.unit
def test_overlapping_dynamic_routes_reverse_order():
    router = Router()
    int_handler = _handler("by_id")
    str_handler = _handler("by_name")
    router.add_route("/users/<int:uid>", int_handler, endpoint="by_id")
    router.add_route("/users/<str:name>", str_handler, endpoint="by_name")

    handler, params = router.resolve("/users/42", "GET")
    assert handler is int_handler
    assert params == {"uid": 42}

    handler, params = router.resolve("/users/abc", "GET")
    assert handler is str_handler
    assert params == {"name": "abc"}


@pytest.mark.unit
def test_wildcard_first_segment_ordering():
    router = Router()
    wild = _handler("wild")
    specific = _handler("specific")
    router.add_route("/<str:section>/<int:item_id>", wild, endpoint="wild")
    router.add_route("/users/<int:uid>", specific, endpoint="specific")

    handler, _ = router.resolve("/users/7", "GET")
    assert handler is wild  # earlier registration wins over bucket route

    router2 = Router()
    router2.add_route("/users/<int:uid>", specific, endpoint="specific")
    router2.add_route("/<str:section>/<int:item_id>", wild, endpoint="wild")
    handler, params = router2.resolve("/users/7", "GET")
    assert handler is specific
    assert params == {"uid": 7}
    handler, _ = router2.resolve("/posts/7", "GET")
    assert handler is wild


@pytest.mark.unit
def test_dynamic_method_mismatch_is_method_not_allowed():
    # Phase 3 parity fix: dynamic route with wrong method raises
    # MethodNotAllowed (405 + Allow), like FastAPI/Starlette.
    from jsweb.routing import MethodNotAllowed

    router = Router()
    router.add_route(
        "/items/<int:item_id>", _handler("item"), methods=["POST"], endpoint="item"
    )
    with pytest.raises(MethodNotAllowed) as exc:
        router.resolve("/items/3", "GET")
    assert exc.value.allowed_methods == ["POST"]


@pytest.mark.unit
def test_many_dynamic_routes_resolve_correctly():
    router = Router()
    handlers = {}
    for i in range(100):
        h = _handler(f"section{i}")
        handlers[i] = h
        router.add_route(
            f"/section{i}/<int:item_id>", h, endpoint=f"section{i}"
        )
    handler, params = router.resolve("/section99/7", "GET")
    assert handler is handlers[99]
    assert params == {"item_id": 7}
    with pytest.raises(NotFound):
        router.resolve("/nope/7", "GET")


@pytest.mark.unit
def test_json_response_body_is_valid_json_bytes():
    from jsweb.response import JSONResponse

    response = JSONResponse({"msg": "hello", "n": 42})
    body = response.body
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    assert pyjson.loads(body) == {"msg": "hello", "n": 42}
    assert response.headers["content-type"] == "application/json"


@pytest.mark.unit
def test_middleware_stack_built_once():
    from jsweb.app import JsWebApp
    from jsweb.response import JSONResponse

    class Config:
        pass

    app = JsWebApp(Config())

    @app.route("/hello")
    async def hello(req):
        return JSONResponse({"msg": "hello"})

    import asyncio

    async def call():
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/hello",
            "query_string": b"",
            "headers": [(b"host", b"test")],
            "client": ("test", 1234),
        }
        sent = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            sent.append(message)

        await app(scope, receive, send)
        return sent

    sent = asyncio.run(call())
    stack = app._middleware_stack
    assert stack is not None
    assert sent[0]["status"] == 200
    asyncio.run(call())
    assert app._middleware_stack is stack  # same object, not rebuilt
