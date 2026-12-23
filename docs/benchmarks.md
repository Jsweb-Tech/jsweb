# Benchmarks

JsWeb is designed for low per-request overhead: handler plans are compiled once at
route registration, the middleware stack is built once, dynamic routes are indexed by
first path segment, and JSON serialization uses orjson when the `jsweb[fast]` extra
is installed. This page shows what that buys — and, just as importantly, what these
numbers do **not** mean.

## Results

In-process ASGI benchmark, same machine, median of rounds, measured 2026-12-23.
Higher is better.

| Scenario | JsWeb (req/s) | FastAPI (req/s) | Speedup |
|---|---:|---:|---:|
| Plain `GET /hello` | ~65,900 | ~15,300 | ~4.3× |
| Dynamic `GET /users/42` | ~57,300 | ~12,100 | ~4.7× |
| Typed params (`uid: int, q: str`) | ~40,000 | ~9,500 | ~4.2× |
| `POST` body validation (Pydantic) | ~39,700 | ~9,000 | ~4.4× |
| Dependency injection | ~56,100 | ~10,900 | ~5.1× |
| 100 dynamic routes registered | ~57,800 | — | — |
| JWT-authenticated route (OAuth2 bearer + HS256 verify) | ~22,600 | ~7,900 | ~2.8× |
| Cache hit (`@cache`, in-memory) | ~39,100 | no built-in cache | — |
| WebSocket echo (msg/s, one connection) | ~80,000 | ~74,000 | ~1.1× |

The scenarios are intentionally minimal and equivalent in both frameworks, e.g.:

=== "JsWeb"

    ```python
    @app.get("/typed/{uid}")
    async def typed(uid: int, q: str = "x"):
        return {"id": uid, "q": q}
    ```

=== "FastAPI"

    ```python
    @app.get("/typed/{uid}")
    async def typed(uid: int, q: str = "x"):
        return {"id": uid, "q": q}
    ```

## Methodology

- **In-process ASGI calls.** Each "request" is a direct call into the ASGI app —
  no sockets, no uvicorn, no HTTP parsing, no TLS. This isolates framework overhead:
  routing, parameter parsing/validation, dependency resolution, response
  serialization.
- **Same machine, same session**, both frameworks installed in the same environment;
  reported figures are medians across rounds to damp noise.
- **Tiny payloads** (`{"msg": "hello"}`-sized responses; a two-field Pydantic body
  for the validation scenario).
- The 100-routes scenario registers 100 dynamic routes with shared prefixes to check
  that route resolution doesn't degrade linearly.

## Caveats — read before quoting

!!! warning "These are not real-world throughput numbers"
    - **No network/server.** Behind uvicorn + a proxy, absolute numbers drop a lot
      and the *ratio* usually shrinks, because socket and HTTP overhead is shared.
    - **No I/O in handlers.** The moment a handler queries a database or calls
      another service, that I/O dominates and framework overhead becomes a small
      fraction of total latency. A 5× overhead advantage might be a 5% end-to-end
      advantage on a DB-bound endpoint — still worth having, but not 5×.
    - **Small payloads.** Large JSON bodies, file downloads and streaming compress
      the gap further.
    - **One machine, one day, one FastAPI version.** Results vary with CPU, Python
      version, and framework releases. This is a comparison, not a universal
      "world's fastest framework" claim — we don't make that claim.
    - **Micro-benchmarks reward minimal handlers.** Your workload's shape (auth,
      DB, serialization of real models) is what matters. Benchmark that.

What the numbers *do* support: on small API routes, JsWeb's per-request framework
overhead is several times lower than FastAPI's, so more of your CPU budget goes to
your code — and you need fewer/smaller workers for the same API load.

## Reproduce it

From a clone of the repository:

```bash
git clone https://github.com/Jsweb-Tech/jsweb
cd jsweb
pip install -e ".[fast]"
pip install fastapi        # optional: enables the comparison column
python benchmarks/bench_asgi.py
```

Options: `python benchmarks/bench_asgi.py --calls 3000 --rounds 3`.
If FastAPI isn't installed, only the JsWeb column is measured. Run it on your own
hardware, ideally idle, and compare medians across a few runs.

## Making your app fast

1. Install `jsweb[fast]` for orjson serialization.
2. Keep handlers async and non-blocking; push CPU work to a process pool/queue.
3. Cache shareable GET responses with `@cache` ([Cache & rate limiting](cache-and-rate-limiting.md)).
4. Use the async database API so queries don't block the event loop
   ([Database](database.md)).
5. Size uvicorn workers to the machine ([Deployment](deployment.md)) — and profile
   before optimizing; the bottleneck is usually I/O, not the framework.
