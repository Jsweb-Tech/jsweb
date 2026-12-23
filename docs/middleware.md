# Middleware

Middleware wraps every request/response: CORS, compression, security headers, rate
limiting, request IDs, and your own cross-cutting logic. Add class-based middleware
with `app.add_middleware(...)`; the **last added runs outermost** (Starlette order).

```python
from jsweb import CORSMiddleware, GZipMiddleware, JsWebApp, SecurityHeadersMiddleware

app = JsWebApp()
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://example.com"],
    allow_methods=["GET", "POST"],
    allow_headers=["x-token"],
)
```

The middleware stack is built **once** at startup, not per request — one of the
reasons JsWeb's per-request overhead is low ([Benchmarks](benchmarks.md)).

## CORS

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.example.com"],   # exact origins, not "*" with credentials
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["authorization", "content-type"],
    allow_credentials=True,                       # only with explicit origins
)
```

Preflight (`OPTIONS`) requests are answered by the middleware; simple requests get
`Access-Control-Allow-Origin` only when the `Origin` is allow-listed.

!!! danger "`allow_origins=["*"]` + credentials"
    Never combine wildcard origins with `allow_credentials=True` — that lets any site
    make credentialed requests as your users. List real origins.

## GZip

```python
app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)
```

Responses larger than `minimum_size` bytes are gzipped when the client sends
`Accept-Encoding: gzip`. Small responses skip compression (it would cost more than it
saves). If your reverse proxy already gzips, you may not need this.

## Security headers

```python
app.add_middleware(SecurityHeadersMiddleware)
# or customize:
app.add_middleware(
    SecurityHeadersMiddleware,
    custom_headers={"x-frame-options": "SAMEORIGIN"},
)
```

Sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`,
and HSTS on HTTPS responses (never on plain HTTP). Browser apps with a configured
`SECRET_KEY` get these automatically; API apps should add the middleware explicitly.
See [Security](security.md#security-headers).

## Trusted hosts

Reject requests whose `Host` header isn't yours (protects against host-header attacks
on password-reset links, caches, etc.):

```python
from jsweb import TrustedHostMiddleware

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["example.com", "*.example.com"],
)
# Host: evil.com → 400
```

## Rate limiting & request IDs

```python
from jsweb.observability import RequestIDMiddleware
from jsweb.ratelimit import RateLimitMiddleware

app.add_middleware(RateLimitMiddleware, requests=100, window=60)
app.add_middleware(RequestIDMiddleware)
```

Details and tuning: [Cache & rate limiting](cache-and-rate-limiting.md).
`RequestIDMiddleware` assigns each request an ID (honouring an incoming
`X-Request-ID`), echoes it on the response, and makes log lines correlatable across
services.

## Custom middleware

For one-off logic, the decorator form is simplest — `call_next(req)` runs the rest of
the stack and returns the response:

```python
import time


@app.middleware("http")
async def add_timing_header(req, call_next):
    start = time.perf_counter()
    response = await call_next(req)
    response.headers["x-process-time"] = f"{time.perf_counter() - start:.4f}"
    return response
```

For reusable middleware, write an ASGI class and register it with `add_middleware`:

```python
class TimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


app.add_middleware(TimingMiddleware)
```

## Built-in middleware you don't add yourself

JsWeb always runs, in order: your middleware → CSRF protection → static files →
database session handling → route handler. CSRF behaviour and exemptions are covered
in [Security](security.md#csrf-protection); static files in
[Configuration](configuration.md).
