"""Phase 4: security dependencies, JWT, sessions, websockets,
background tasks, streaming/file/SSE responses.

Everything here runs against the current app/plan code with no
app.py/plan.py changes: security schemes and Security() plug into the
existing Depends() plan system, streaming responses subclass Response,
and websockets are driven by direct ASGI calls.
"""

import asyncio
import base64
import json as jsonlib
import logging
import time
from datetime import timedelta
from typing import Annotated

import pytest

from jsweb import Depends, HTTPException, JsWebApp, TestClient
from jsweb.background import BackgroundTask, BackgroundTasks
from jsweb.plan import compile_plan
from jsweb.response import JSONResponse
from jsweb.security_deps import (
    APIKeyCookie,
    APIKeyHeader,
    APIKeyQuery,
    HTTPBasic,
    HTTPBearer,
    JWTError,
    OAuth2PasswordBearer,
    Security,
    SecurityScopes,
    collect_openapi_security,
    create_access_token,
    decode_session,
    decode_token,
    encode_session,
)
from jsweb.streaming import (
    EventSourceResponse,
    FileResponse,
    StreamingResponse,
    format_sse,
    sse_event,
)
from jsweb.websockets import WebSocket, WebSocketDisconnect

SECRET = "phase4-test-secret"


@pytest.fixture()
def app():
    return JsWebApp()


@pytest.fixture()
def client(app):
    return TestClient(app)


def basic_header(user="jones", password="hunter2"):
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


# -- HTTPBasic -------------------------------------------------------------


def test_http_basic_ok(app, client):
    @app.get("/basic")
    async def basic(creds=Depends(HTTPBasic())):
        return {"user": creds.username, "pw": creds.password}

    r = client.get("/basic", headers=basic_header())
    assert r.status_code == 200
    assert r.json() == {"user": "jones", "pw": "hunter2"}


def test_http_basic_password_with_colon(app, client):
    @app.get("/basic")
    async def basic(creds=Depends(HTTPBasic())):
        return {"pw": creds.password}

    r = client.get("/basic", headers=basic_header(password="a:b:c"))
    assert r.json() == {"pw": "a:b:c"}


def test_http_basic_missing_401_challenge(app, client):
    @app.get("/basic")
    async def basic(creds=Depends(HTTPBasic(realm="members"))):
        return {"user": creds.username}

    r = client.get("/basic")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Basic realm="members"'


@pytest.mark.parametrize(
    "header",
    [
        "Bearer abc",  # wrong scheme
        "Basic !!!not-base64!!!",  # malformed base64
        "Basic " + base64.b64encode(b"nocolon").decode(),
    ],
)
def test_http_basic_invalid_401(app, client, header):
    @app.get("/basic")
    async def basic(creds=Depends(HTTPBasic())):
        return {"user": creds.username}

    r = client.get("/basic", headers={"Authorization": header})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Basic"


def test_http_basic_auto_error_false(app, client):
    @app.get("/maybe")
    async def maybe(creds=Depends(HTTPBasic(auto_error=False))):
        return {"user": creds.username if creds else None}

    assert client.get("/maybe").json() == {"user": None}
    assert client.get("/maybe", headers=basic_header()).json() == {"user": "jones"}


# -- HTTPBearer --------------------------------------------------------------


def test_http_bearer_ok_annotated(app, client):
    from jsweb.security_deps import HTTPAuthorizationCredentials

    @app.get("/bearer")
    async def bearer(
        creds: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
    ):
        return {"scheme": creds.scheme, "token": creds.credentials}

    r = client.get("/bearer", headers={"Authorization": "Bearer abc123"})
    assert r.json() == {"scheme": "Bearer", "token": "abc123"}


def test_http_bearer_missing_403(app, client):
    @app.get("/bearer")
    async def bearer(creds=Depends(HTTPBearer())):
        return {"token": creds.credentials}

    r = client.get("/bearer")
    assert r.status_code == 403
    assert r.headers["www-authenticate"] == "Bearer"
    r = client.get("/bearer", headers=basic_header())
    assert r.status_code == 403


def test_http_bearer_auto_error_false(app, client):
    @app.get("/maybe")
    async def maybe(creds=Depends(HTTPBearer(auto_error=False))):
        return {"auth": creds is not None}

    assert client.get("/maybe").json() == {"auth": False}
    r = client.get("/maybe", headers={"Authorization": "bearer xyz"})
    assert r.json() == {"auth": True}


# -- API keys ------------------------------------------------------------------


def test_api_key_header(app, client):
    @app.get("/key")
    async def key(api_key=Depends(APIKeyHeader())):
        return {"key": api_key}

    assert client.get("/key").status_code == 403
    r = client.get("/key", headers={"X-API-Key": "k1"})
    assert r.json() == {"key": "k1"}


def test_api_key_header_custom_name(app, client):
    @app.get("/key")
    async def key(api_key=Depends(APIKeyHeader(name="X-Custom"))):
        return {"key": api_key}

    assert client.get("/key", headers={"X-API-Key": "k1"}).status_code == 403
    assert client.get("/key", headers={"X-Custom": "k2"}).json() == {"key": "k2"}


def test_api_key_query(app, client):
    @app.get("/key")
    async def key(api_key=Depends(APIKeyQuery())):
        return {"key": api_key}

    assert client.get("/key").status_code == 403
    assert client.get("/key?api_key=q1").json() == {"key": "q1"}


def test_api_key_cookie(app, client):
    @app.get("/key")
    async def key(api_key=Depends(APIKeyCookie())):
        return {"key": api_key}

    assert client.get("/key").status_code == 403
    r = client.get("/key", cookies={"api_key": "c1"})
    assert r.json() == {"key": "c1"}


def test_api_key_auto_error_false(app, client):
    @app.get("/maybe")
    async def maybe(api_key=Depends(APIKeyHeader(auto_error=False))):
        return {"key": api_key}

    assert client.get("/maybe").json() == {"key": None}


# -- OAuth2 + OpenAPI schemes ----------------------------------------------------


def test_oauth2_password_bearer(app, client):
    oauth2 = OAuth2PasswordBearer(tokenUrl="/token")

    @app.get("/me")
    async def me(token=Depends(oauth2)):
        return {"token": token}

    r = client.get("/me")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    r = client.get("/me", headers={"Authorization": "Bearer tok"})
    assert r.json() == {"token": "tok"}


def test_oauth2_requires_token_url():
    with pytest.raises(TypeError):
        OAuth2PasswordBearer()


def test_openapi_schemes():
    assert HTTPBasic().openapi_scheme() == {"type": "http", "scheme": "basic"}
    assert HTTPBearer(bearerFormat="JWT").openapi_scheme() == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }
    assert APIKeyHeader().openapi_scheme() == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
    }
    assert APIKeyQuery(name="key").openapi_scheme() == {
        "type": "apiKey",
        "in": "query",
        "name": "key",
    }
    assert APIKeyCookie().openapi_scheme()["in"] == "cookie"
    oauth2 = OAuth2PasswordBearer(tokenUrl="/token", scopes=["read", "write"])
    assert oauth2.openapi_scheme() == {
        "type": "oauth2",
        "flows": {
            "password": {
                "tokenUrl": "/token",
                "scopes": {"read": "", "write": ""},
            }
        },
    }
    assert oauth2.scheme_name == "OAuth2PasswordBearer"
    assert HTTPBearer(scheme_name="MyBearer").scheme_name == "MyBearer"


# -- Security() with scopes -------------------------------------------------------


def _scoped_app(app):
    oauth2 = OAuth2PasswordBearer(
        tokenUrl="/token", scopes={"read": "read items", "write": "write"}
    )

    async def current_user(security_scopes: SecurityScopes, token=Depends(oauth2)):
        payload = decode_token(token, SECRET)
        have = payload.get("scope", "").split()
        for scope in security_scopes.scopes:
            if scope not in have:
                raise HTTPException(
                    403,
                    "Not enough permissions",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        return payload["sub"]

    @app.get("/items")
    async def items(user=Security(current_user, scopes=["read"])):
        return {"user": user}

    return items


def test_security_scopes_enforced(app, client):
    _scoped_app(app)
    assert client.get("/items").status_code == 401

    read = create_access_token({"sub": "jones", "scope": "read"}, SECRET)
    r = client.get("/items", headers={"Authorization": f"Bearer {read}"})
    assert r.json() == {"user": "jones"}

    write_only = create_access_token({"sub": "jones", "scope": "write"}, SECRET)
    r = client.get("/items", headers={"Authorization": f"Bearer {write_only}"})
    assert r.status_code == 403
    assert r.json() == {"detail": "Not enough permissions"}


def test_security_without_scopes_param(app, client):
    # Dependency does not declare security_scopes: still works.
    def current_user(token=Depends(HTTPBearer())):
        return token.credentials

    @app.get("/me")
    async def me(user=Security(current_user)):
        return {"user": user}

    r = client.get("/me", headers={"Authorization": "Bearer abc"})
    assert r.json() == {"user": "abc"}


def test_security_annotated_form(app, client):
    oauth2 = OAuth2PasswordBearer(tokenUrl="/token")

    async def current_user(token=Depends(oauth2)):
        return decode_token(token, SECRET)["sub"]

    @app.get("/me")
    async def me(user: Annotated[str, Security(current_user, scopes=[])]):
        return {"user": user}

    token = create_access_token({"sub": "jones"}, SECRET)
    r = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert r.json() == {"user": "jones"}


def test_collect_openapi_security_scopes(app):
    items = _scoped_app(app)
    schemes, requirements = collect_openapi_security(compile_plan(items))
    assert schemes["OAuth2PasswordBearer"]["type"] == "oauth2"
    assert requirements == [{"OAuth2PasswordBearer": ["read"]}]


def test_collect_openapi_security_plain_depends_and_collision(app):
    @app.get("/a")
    async def a(
        one=Depends(APIKeyHeader(name="X-One")),
        two=Depends(APIKeyHeader(name="X-Two")),
    ):
        return {}

    schemes, requirements = collect_openapi_security(compile_plan(a))
    # Same default scheme_name, different definitions -> disambiguated.
    assert set(schemes) == {"APIKeyHeader", "APIKeyHeader_2"}
    assert {list(r)[0] for r in requirements} == set(schemes)


# -- JWT ---------------------------------------------------------------------------


def test_jwt_roundtrip_and_claims():
    data = {"sub": "jones", "scope": "read"}
    token = create_access_token(data, SECRET, expires_minutes=30)
    assert data == {"sub": "jones", "scope": "read"}  # not mutated
    payload = decode_token(token, SECRET)
    assert payload["sub"] == "jones"
    assert payload["exp"] - payload["iat"] == 30 * 60
    assert abs(payload["iat"] - int(time.time())) <= 2


def test_jwt_expires_delta_and_no_expiry():
    token = create_access_token(
        {"sub": "x"}, SECRET, expires_delta=timedelta(minutes=5)
    )
    payload = decode_token(token, SECRET)
    assert payload["exp"] - payload["iat"] == 300
    token = create_access_token({"sub": "x"}, SECRET, expires_minutes=None)
    assert "exp" not in decode_token(token, SECRET)


def test_jwt_expired():
    token = create_access_token({"sub": "x"}, SECRET, expires_minutes=-1)
    with pytest.raises(JWTError) as excinfo:
        decode_token(token, SECRET)
    assert excinfo.value.status_code == 401
    assert "expired" in excinfo.value.detail
    # Leeway rescues a just-expired token.
    token = create_access_token({"sub": "x"}, SECRET, expires_minutes=-10 / 60)
    assert decode_token(token, SECRET, leeway=60)["sub"] == "x"


def test_jwt_tampered_and_wrong_secret():
    token = create_access_token({"sub": "jones"}, SECRET)
    head, payload, sig = token.split(".")
    forged_payload = (
        base64.urlsafe_b64encode(
            jsonlib.dumps({"sub": "admin", "exp": 9999999999}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    with pytest.raises(JWTError):
        decode_token(f"{head}.{forged_payload}.{sig}", SECRET)
    with pytest.raises(JWTError):
        decode_token(token, "wrong-secret")
    with pytest.raises(JWTError):
        decode_token(token[:-2] + "xx", SECRET)


def _craft_token(header, payload, signature=b""):
    def enc(obj):
        return (
            base64.urlsafe_b64encode(jsonlib.dumps(obj).encode()).rstrip(b"=").decode()
        )

    sig = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{enc(header)}.{enc(payload)}.{sig}"


@pytest.mark.parametrize("alg", ["none", "RS256", "HS384", ""])
def test_jwt_alg_confusion_rejected(alg):
    token = _craft_token(
        {"alg": alg, "typ": "JWT"}, {"sub": "admin", "exp": 9999999999}
    )
    with pytest.raises(JWTError):
        decode_token(token, SECRET)
    # Even if the caller mistakenly allows it, we never verify non-HS256.
    with pytest.raises(JWTError):
        decode_token(token, SECRET, algorithms=(alg, "HS256"))


def test_jwt_malformed():
    for bad in ["", "abc", "a.b", "a.b.c.d", "!.!.!", None, 123]:
        with pytest.raises(JWTError):
            decode_token(bad, SECRET)


def test_jwt_nbf_future():
    token = create_access_token({"sub": "x", "nbf": int(time.time()) + 3600}, SECRET)
    with pytest.raises(JWTError):
        decode_token(token, SECRET)


def test_jwt_bad_algorithm_on_create():
    with pytest.raises(ValueError):
        create_access_token({"sub": "x"}, SECRET, algorithm="RS256")
    with pytest.raises(ValueError):
        create_access_token({"sub": "x"}, "")


def test_jwt_error_is_http_401(app, client):
    oauth2 = OAuth2PasswordBearer(tokenUrl="/token")

    async def current_user(token=Depends(oauth2)):
        return decode_token(token, SECRET)["sub"]  # JWTError -> 401

    @app.get("/me")
    async def me(user=Depends(current_user)):
        return {"user": user}

    r = client.get("/me", headers={"Authorization": "Bearer garbage.token.here"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


# -- Signed sessions -----------------------------------------------------------------


def test_session_roundtrip():
    value = encode_session({"uid": 42, "theme": "dark"}, SECRET)
    assert decode_session(value, SECRET) == {"uid": 42, "theme": "dark"}


def test_session_tamper_and_garbage():
    value = encode_session({"uid": 42}, SECRET)
    segment, sig = value.split(".")
    forged = (
        base64.urlsafe_b64encode(
            jsonlib.dumps({"d": {"uid": 1}, "iat": int(time.time())}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    assert decode_session(f"{forged}.{sig}", SECRET) is None
    assert decode_session(value, "wrong-secret") is None
    assert decode_session("garbage", SECRET) is None
    assert decode_session("", SECRET) is None
    assert decode_session(None, SECRET) is None
    assert decode_session(segment, SECRET) is None


def test_session_max_age():
    value = encode_session({"uid": 42}, SECRET)
    assert decode_session(value, SECRET, max_age=3600) == {"uid": 42}
    assert decode_session(value, SECRET, max_age=-1) is None


def test_session_cookie_route_roundtrip(app, client):
    from jsweb import Cookie

    @app.get("/login")
    async def login():
        resp = JSONResponse({"ok": True})
        resp.set_cookie("session", encode_session({"uid": 7}, SECRET), httponly=True)
        return resp

    @app.get("/whoami")
    async def whoami(session: str = Cookie(default="")):
        data = decode_session(session, SECRET) or {}
        return {"uid": data.get("uid")}

    assert client.get("/whoami").json() == {"uid": None}
    client.get("/login")
    assert client.get("/whoami").json() == {"uid": 7}


# -- Background tasks ------------------------------------------------------------------


def test_background_order_sync_and_async():
    events = []

    def sync_task(name, suffix="!"):
        events.append(f"sync-{name}{suffix}")

    async def async_task(name):
        events.append(f"async-{name}")

    tasks = BackgroundTasks()
    tasks.add_task(sync_task, "a")
    tasks.add_task(async_task, "b")
    tasks.add_task(sync_task, "c", suffix="?")
    assert len(tasks) == 3 and bool(tasks)
    asyncio.run(tasks.run())
    assert events == ["sync-a!", "async-b", "sync-c?"]


def test_background_failure_logged_and_continues(caplog):
    events = []

    def boom():
        raise RuntimeError("kaboom")

    tasks = BackgroundTasks()
    tasks.add_task(boom)
    tasks.add_task(lambda: events.append("after"))
    with caplog.at_level(logging.ERROR, logger="jsweb.background"):
        asyncio.run(tasks.run())  # must not raise
    assert events == ["after"]
    assert "kaboom" in caplog.text or "Background task" in caplog.text


def test_background_task_single_and_async_callable_instance():
    events = []

    class AsyncCallable:
        async def __call__(self):
            events.append("instance")

    tasks = BackgroundTasks([BackgroundTask(AsyncCallable())])
    asyncio.run(tasks())
    assert events == ["instance"]


# -- Streaming ---------------------------------------------------------------------------


def test_streaming_async_generator(app, client):
    @app.get("/stream")
    async def stream():
        async def gen():
            yield "a"
            yield b"b"
            yield "c"

        return StreamingResponse(
            gen(), media_type="text/plain", headers={"X-Test": "1"}
        )

    r = client.get("/stream")
    assert r.status_code == 200
    assert r.text == "abc"
    assert r.headers["content-type"] == "text/plain"
    assert r.headers["x-test"] == "1"
    assert "content-length" not in r.headers


def test_streaming_sync_iterator_and_status(app, client):
    @app.get("/stream")
    async def stream():
        return StreamingResponse(iter(["x", "y"]), status_code=201)

    r = client.get("/stream")
    assert r.status_code == 201
    assert r.text == "xy"


def test_streaming_background_runs(app, client):
    events = []
    tasks = BackgroundTasks()
    tasks.add_task(lambda: events.append("done"))

    @app.get("/stream")
    async def stream():
        return StreamingResponse(iter(["hi"]), background=tasks)

    assert client.get("/stream").text == "hi"
    assert events == ["done"]


def test_streaming_bad_chunk_type():
    async def collect():
        resp = StreamingResponse(iter([123]))
        sent = []

        async def receive():
            return {"type": "http.request"}

        async def send(message):
            sent.append(message)

        await resp({"type": "http"}, receive, send)

    with pytest.raises(TypeError):
        asyncio.run(collect())


# -- FileResponse ---------------------------------------------------------------------------


@pytest.fixture()
def sample_file(tmp_path):
    path = tmp_path / "hello.txt"
    path.write_bytes(b"0123456789abcdef")
    return path


def test_file_response(app, client, sample_file):
    @app.get("/file")
    async def file_route():
        return FileResponse(sample_file, filename="hello.txt")

    r = client.get("/file")
    assert r.status_code == 200
    assert r.content == b"0123456789abcdef"
    assert r.headers["content-length"] == "16"
    assert r.headers["content-type"] == "text/plain"
    assert r.headers["accept-ranges"] == "bytes"
    assert 'filename="hello.txt"' in r.headers["content-disposition"]
    assert r.headers["etag"]


def test_file_response_range(app, client, sample_file):
    @app.get("/file")
    async def file_route():
        return FileResponse(sample_file)

    r = client.get("/file", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206
    assert r.content == b"2345"
    assert r.headers["content-range"] == "bytes 2-5/16"
    assert r.headers["content-length"] == "4"

    r = client.get("/file", headers={"Range": "bytes=12-"})
    assert r.content == b"cdef"
    r = client.get("/file", headers={"Range": "bytes=-4"})
    assert r.content == b"cdef"


def test_file_response_range_unsatisfiable(app, client, sample_file):
    @app.get("/file")
    async def file_route():
        return FileResponse(sample_file)

    r = client.get("/file", headers={"Range": "bytes=100-200"})
    assert r.status_code == 416
    assert r.headers["content-range"] == "bytes */16"


def test_file_response_etag_304_and_head(app, client, sample_file):
    @app.get("/file")
    async def file_route():
        return FileResponse(sample_file)

    etag = client.get("/file").headers["etag"]
    r = client.get("/file", headers={"If-None-Match": etag})
    assert r.status_code == 304
    assert r.content == b""

    # HEAD via direct ASGI (the router does not yet map HEAD onto GET).
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    asyncio.run(
        FileResponse(sample_file)(
            {"type": "http", "method": "HEAD", "headers": []}, receive, send
        )
    )
    assert sent[0]["status"] == 200
    headers = {k.decode(): v.decode() for k, v in sent[0]["headers"]}
    assert headers["content-length"] == "16"
    assert b"".join(m.get("body", b"") for m in sent[1:]) == b""


def test_file_response_missing_and_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        FileResponse(tmp_path / "nope.txt")
    with pytest.raises(IsADirectoryError):
        FileResponse(tmp_path)


# -- SSE --------------------------------------------------------------------------------------


def test_format_sse():
    assert format_sse("hello") == "data: hello\n\n"
    assert format_sse({"n": 1}, event="tick", id=7) == (
        'id: 7\nevent: tick\ndata: {"n": 1}\n\n'
    )
    assert format_sse("line1\nline2") == "data: line1\ndata: line2\n\n"
    assert format_sse(comment="ping") == ": ping\n\n"
    assert sse_event("x", retry=3000) == "retry: 3000\ndata: x\n\n"


def test_event_source_response(app, client):
    @app.get("/events")
    async def events():
        async def gen():
            yield {"event": "tick", "data": {"n": 1}}
            yield "plain"
            yield {"n": 2}

        return EventSourceResponse(gen())

    r = client.get("/events")
    assert r.headers["content-type"] == "text/event-stream"
    assert r.headers["cache-control"] == "no-cache"
    assert r.text == (
        'event: tick\ndata: {"n": 1}\n\n' "data: plain\n\n" 'data: {"n": 2}\n\n'
    )


# -- WebSockets (direct ASGI) -------------------------------------------------------------------


def run_ws(
    handler, messages, path_params=None, headers=None, query_string=b"token=abc&x=1&x=2"
):
    scope = {
        "type": "websocket",
        "scheme": "ws",
        "path": "/ws/room1",
        "query_string": query_string,
        "headers": (
            headers
            if headers is not None
            else [
                (b"host", b"testserver"),
                (b"authorization", b"Bearer tok123"),
                (b"cookie", b"session=s1; theme=dark"),
            ]
        ),
        "client": ("1.2.3.4", 1234),
        "server": ("testserver", 80),
        "subprotocols": ["chat"],
    }
    incoming = [{"type": "websocket.connect"}] + list(messages)
    sent = []

    async def receive():
        if incoming:
            return incoming.pop(0)
        return {"type": "websocket.disconnect", "code": 1000}

    async def send(message):
        sent.append(message)

    ws = WebSocket(scope, receive, send, path_params=path_params or {"room": "room1"})
    asyncio.run(handler(ws))
    return ws, sent


def test_websocket_echo_text_json_bytes():
    async def handler(ws):
        await ws.accept()
        text = await ws.receive_text()
        await ws.send_text(f"echo:{text}")
        data = await ws.receive_json()
        await ws.send_json({"got": data})
        raw = await ws.receive_bytes()
        await ws.send_bytes(raw.upper())
        await ws.close(code=1001)

    ws, sent = run_ws(
        handler,
        [
            {"type": "websocket.receive", "text": "hello"},
            {"type": "websocket.receive", "text": '{"n": 1}'},
            {"type": "websocket.receive", "bytes": b"abc"},
        ],
    )
    assert sent[0] == {
        "type": "websocket.accept",
        "subprotocol": None,
        "headers": [],
    }
    assert sent[1] == {"type": "websocket.send", "text": "echo:hello"}
    assert sent[2] == {"type": "websocket.send", "text": '{"got":{"n":1}}'}
    assert sent[3] == {"type": "websocket.send", "bytes": b"ABC"}
    assert sent[4]["type"] == "websocket.close"
    assert sent[4]["code"] == 1001
    assert ws.closed


def test_websocket_handshake_data():
    seen = {}

    async def handler(ws):
        seen["query"] = ws.query_params
        seen["multi"] = ws.query_multi
        seen["headers"] = ws.headers
        seen["cookies"] = ws.cookies
        seen["path_params"] = ws.path_params
        seen["client"] = ws.client
        seen["path"] = ws.path
        # Security schemes accept a WebSocket like a Request.
        seen["bearer"] = HTTPBearer()(ws).credentials
        seen["api_key"] = APIKeyQuery(name="token")(ws)
        await ws.accept()
        await ws.close()

    run_ws(handler, [])
    assert seen["query"] == {"token": "abc", "x": "1"}
    assert seen["multi"]["x"] == ["1", "2"]
    assert seen["headers"]["host"] == "testserver"
    assert seen["cookies"] == {"session": "s1", "theme": "dark"}
    assert seen["path_params"] == {"room": "room1"}
    assert seen["client"] == ("1.2.3.4", 1234)
    assert seen["path"] == "/ws/room1"
    assert seen["bearer"] == "tok123"
    assert seen["api_key"] == "abc"


def test_websocket_disconnect_raises_with_code():
    codes = []

    async def handler(ws):
        await ws.accept()
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect as exc:
            codes.append(exc.code)

    run_ws(
        handler,
        [
            {"type": "websocket.receive", "text": "hi"},
            {"type": "websocket.disconnect", "code": 1006},
        ],
    )
    assert codes == [1006]


def test_websocket_iter_text_ends_on_disconnect():
    received = []

    async def handler(ws):
        await ws.accept()
        async for text in ws.iter_text():
            received.append(text)

    run_ws(
        handler,
        [
            {"type": "websocket.receive", "text": "a"},
            {"type": "websocket.receive", "text": "b"},
            {"type": "websocket.disconnect", "code": 1000},
        ],
    )
    assert received == ["a", "b"]


def test_websocket_close_before_accept_rejects():
    async def handler(ws):
        await ws.close(code=4401, reason="unauthorized")

    ws, sent = run_ws(handler, [])
    assert sent == [
        {
            "type": "websocket.close",
            "code": 4401,
            "reason": "unauthorized",
        }
    ]
    assert ws.closed


def test_websocket_send_before_accept_raises():
    async def handler(ws):
        with pytest.raises(RuntimeError):
            await ws.send_text("too soon")
        with pytest.raises(RuntimeError):
            await ws.receive_text()
        await ws.accept()
        await ws.close()
        with pytest.raises(RuntimeError):
            await ws.send_text("too late")
        await ws.close()  # second close is a no-op

    run_ws(handler, [])
