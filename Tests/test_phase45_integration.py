"""Phase 4/5 integration: app wiring for security, websockets, background,
sessions, cache/ratelimit exports."""

import types

from jsweb import (
    BackgroundTasks,
    JsWebApp,
    OAuth2PasswordBearer,
    Security,
    TestClient,
    create_access_token,
    decode_token,
)


def test_websocket_route_typed_param_and_echo():
    app = JsWebApp()

    @app.websocket("/ws/{room}")
    async def ws(websocket, room: str):
        await websocket.accept()
        await websocket.send_text(f"room:{room}")
        await websocket.send_text("echo:" + await websocket.receive_text())
        await websocket.close()

    with TestClient(app).websocket_connect("/ws/lobby") as w:
        assert w.receive_text() == "room:lobby"
        w.send_text("hi")
        assert w.receive_text() == "echo:hi"


def test_websocket_unknown_route_rejected():
    app = JsWebApp()
    try:
        with TestClient(app).websocket_connect("/nope"):
            raise AssertionError("should reject")
    except RuntimeError as exc:
        assert "4404" in str(exc)


def test_background_tasks_injection_runs_after_response():
    app = JsWebApp()
    done = []

    @app.post("/bg", csrf_exempt=True)
    async def bg(background_tasks: BackgroundTasks):
        background_tasks.add_task(done.append, 1)
        return {"ok": True}

    async def observe(scope, receive, send):
        async def record(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                done.append("sent")

        await app(scope, receive, record)

    assert TestClient(observe).post("/bg").json() == {"ok": True}
    assert done == ["sent", 1]


def test_oauth2_jwt_route_and_openapi_scheme():
    app = JsWebApp()
    oauth = OAuth2PasswordBearer(tokenUrl="/token")

    @app.get("/me")
    async def me(token=Security(oauth)):
        return decode_token(token, "secret")

    client = TestClient(app)
    assert client.get("/me").status_code == 401
    tok = create_access_token({"sub": "jones"}, "secret")
    r = client.get("/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.json()["sub"] == "jones"
    spec = app.openapi()
    assert "OAuth2PasswordBearer" in spec["components"]["securitySchemes"]
    assert spec["paths"]["/me"]["get"]["security"] == [{"OAuth2PasswordBearer": []}]


def test_signed_cookie_session_roundtrip():
    cfg = types.SimpleNamespace(SECRET_KEY="test-secret")
    app = JsWebApp(cfg)

    @app.get("/set")
    async def set_session(req):
        req.session["user"] = "jones"
        return {"ok": True}

    @app.get("/get")
    async def get_session(req):
        return {"user": req.session.get("user")}

    client = TestClient(app)
    assert client.get("/set").status_code == 200
    assert client.get("/get").json() == {"user": "jones"}
