# Background Tasks & Streaming

Three related tools: run work **after** the response (`BackgroundTasks`), send a
response **in pieces** (`StreamingResponse`, `EventSourceResponse`), and send
**files** efficiently (`FileResponse`).

## Background tasks

Declare a `BackgroundTasks` parameter and schedule callables with `add_task`. They run
after the response has been sent, so the client isn't kept waiting:

```python
from jsweb import JsWebApp
from jsweb.background import BackgroundTasks

app = JsWebApp()


def send_welcome_email(address: str, name: str):
    ...  # slow SMTP call


@app.post("/signup", status_code=201, csrf_exempt=True)
async def signup(user: UserIn, tasks: BackgroundTasks):
    create_user(user)
    tasks.add_task(send_welcome_email, user.email, user.name)
    return {"ok": True}
```

- Tasks can be sync or async functions; arguments are passed positionally/keyword.
- Multiple `add_task` calls run in order after the response.
- Exceptions in a task are logged; they can't change the already-sent response.

!!! warning "Not a job queue"
    Background tasks live in the web process: if the worker restarts, pending tasks
    are lost, and long tasks compete with request handling. For durable, retried or
    scheduled work use a real queue (Celery, RQ, arq…) and enqueue from the handler.
    Background tasks are for "send the email / write the audit log / warm the cache".

### What does a 202 confirm?

[`TestClient`](testing.md) waits for the ASGI call to finish, including callbacks.
An HTTP client can see the response sooner. To test the order, record when
`send` returns for the final `http.response.body` and when the callback runs.

If a report must survive a restart, save the request under a known ID before
returning 202. A callback can send a notification. If the reply goes missing,
the same owner can GET that ID without submitting again.
[Try a failed notification and recover the report locally](https://github.com/primitivesystemsdev/examples/blob/3099797ef0b8309efd99f8fab74cdfc56b6eab15/python/jsweb_receipt/README.md)
with JsWeb and SQLite.

## Streaming responses

`StreamingResponse` sends an (async) iterator chunk by chunk — for large exports,
generated content, or anything produced incrementally:

```python
import asyncio

from jsweb.streaming import StreamingResponse


async def numbers():
    for i in range(10):
        yield f"{i}\n"
        await asyncio.sleep(0.1)


@app.get("/stream")
async def stream():
    return StreamingResponse(numbers(), media_type="text/plain")
```

Chunks may be `str` or `bytes`. The client receives each chunk as it's yielded;
nothing is buffered whole in memory.

## Server-Sent Events (SSE)

`EventSourceResponse` is streaming specialized for the browser `EventSource` API —
ideal for notifications, progress bars and live feeds:

```python
import asyncio
import json

from jsweb.streaming import EventSourceResponse


async def events():
    for i in range(5):
        yield {"event": "progress", "data": json.dumps({"pct": i * 25})}
        await asyncio.sleep(1)
    yield {"event": "done", "data": "{}"}


@app.get("/events")
async def sse():
    return EventSourceResponse(events())
```

```javascript
const source = new EventSource("/events");
source.addEventListener("progress", (e) => console.log(JSON.parse(e.data).pct));
source.addEventListener("done", () => source.close());
```

Yield dicts with `event`/`data` (and optionally `id`/`retry`), or plain strings for
unnamed `message` events. Browsers reconnect automatically if the connection drops.

!!! tip "SSE vs WebSockets"
    One-way server → client updates: SSE (plain HTTP, auto-reconnect, proxy-friendly).
    Frequent two-way messaging: [WebSockets](websockets.md).

## File responses

```python
from jsweb.streaming import FileResponse


@app.get("/report")
async def report():
    return FileResponse("reports/q4.pdf", filename="q4-report.pdf")
```

`FileResponse` streams the file from disk (no whole-file read into memory), sets the
content type from the extension, and sends `Content-Disposition: attachment` when
`filename` is given. For user uploads and form files see [Forms](forms.md); for
static assets use the built-in static file serving ([Configuration](configuration.md)).

!!! danger "Never serve arbitrary user-supplied paths"
    `FileResponse(requested_path)` with unchecked input is a path-traversal hole
    (`../../etc/passwd`). Resolve the path, confirm it stays inside your allowed
    directory, and 404 otherwise.
