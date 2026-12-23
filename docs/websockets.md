# WebSockets

JsWeb speaks WebSockets natively over ASGI — no extra package needed for the server
side. Declare a handler with `@app.websocket`, accept the connection, then exchange
messages.

## Echo server

```python title="main.py"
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

```bash
uvicorn main:app --reload
```

Connect from a browser console:

```javascript
const ws = new WebSocket("ws://127.0.0.1:8000/ws");
ws.onmessage = (e) => console.log(e.data);
ws.onopen = () => ws.send("hello");
// → "connected", then "echo: hello"
```

## JSON messages

```python
@app.websocket("/ws/chat")
async def chat(websocket):
    await websocket.accept()
    while True:
        data = await websocket.receive_json()
        await websocket.send_json({"type": "ack", "got": data})
```

`send_text`/`receive_text`, `send_json`/`receive_json` and `send_bytes`/`receive_bytes`
cover the three payload kinds.

## Path parameters

```python
@app.websocket("/ws/rooms/{room_id}")
async def room(websocket, room_id: int):
    await websocket.accept()
    await websocket.send_text(f"welcome to room {room_id}")
    ...
```

Typed path parameters work like HTTP routes; a value that doesn't parse closes the
connection instead of reaching your handler.

## Broadcasting to many clients

Keep a registry of connections and fan messages out:

```python
clients = set()


@app.websocket("/ws/chat")
async def chat(websocket):
    await websocket.accept()
    clients.add(websocket)
    try:
        while True:
            message = await websocket.receive_text()
            for client in list(clients):
                await client.send_text(message)
    finally:
        clients.discard(websocket)
```

!!! warning "In-memory registries are per-process"
    The `clients` set above only knows about connections to **this** worker. With
    multiple uvicorn workers, messages won't cross processes — use Redis pub/sub
    (see [Cache & rate limiting](cache-and-rate-limiting.md)) or a single worker for
    the WebSocket tier. See [Deployment](deployment.md).

## Authentication

Browsers can't set an `Authorization` header on a WebSocket handshake, so pass the
token as a query parameter (over `wss://`) or rely on the session cookie, and verify
**before** accepting:

```python
from jsweb import decode_token


@app.websocket("/ws")
async def ws(websocket):
    token = websocket.query_params.get("token", "")
    try:
        payload = decode_token(token, SECRET)
    except Exception:
        await websocket.close(code=4401)   # application-specific close code
        return
    await websocket.accept()
    await websocket.send_text(f"hello {payload['sub']}")
    ...
```

Rejecting before `accept()` means unauthenticated clients never get an open socket.

## Closing and errors

- `await websocket.close(code=1000)` closes gracefully (1000 = normal closure).
- When the client disconnects, `receive_*` raises; wrap your loop in `try/finally`
  to clean up registries and subscriptions, as in the broadcast example.
- Validate incoming JSON like any other untrusted input — parse it into a Pydantic
  model before acting on it.

## WebSockets vs SSE

If clients only need server → client updates (notifications, progress, live feeds),
[Server-Sent Events](background-tasks.md#server-sent-events-sse) are simpler: plain
HTTP, automatic browser reconnection, no special proxy configuration. Reach for
WebSockets when the client also sends messages frequently (chat, games, collaboration).
