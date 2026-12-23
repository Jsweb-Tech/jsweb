# Deployment

JsWeb apps are standard ASGI applications: anything that runs ASGI runs JsWeb.
In practice that means **uvicorn** (bundled as a dependency) behind a reverse proxy.

## Run with uvicorn

```bash
# Development (auto-reload, single worker)
uvicorn main:app --reload

# Production-ish (multiple workers, no reload)
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4
```

For scaffolded full-stack projects, `jsweb run` wraps the dev server
([CLI](cli.md)); use uvicorn directly in production.

### How many workers?

- Start with **one worker per CPU core** for CPU-bound APIs; I/O-bound (DB/network)
  apps often do well with 2× cores. Measure, don't guess.
- Each worker is a separate process with its own memory, caches and connection pools:
  total DB connections ≈ workers × pool size must fit your database's limit
  ([Database](database.md)).
- In-process state (memory cache, WebSocket client registries, rate-limit counters)
  is **per worker**. Shared state needs Redis ([Cache & rate limiting](cache-and-rate-limiting.md))
  or sticky sessions.

## Behind a reverse proxy

Run uvicorn on localhost and let nginx/Caddy/Traefik terminate TLS and serve static
files:

```nginx
server {
    listen 443 ssl;
    server_name example.com;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # WebSockets:
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

!!! warning "Trust forwarded headers carefully"
    Only honour `X-Forwarded-For`/`X-Forwarded-Proto` from proxies you control.
    If clients can set them directly, IP-based rate limiting and HTTPS detection
    can be spoofed.

## Health checks

Register the built-in health route and point your load balancer / orchestrator at it:

```python
from jsweb.observability import add_health_route

add_health_route(app)   # GET /healthz → {"status": "ok"}
```

```bash
curl http://127.0.0.1:8000/healthz
# → {"status": "ok"}
```

Use it for liveness; for readiness (database reachable, migrations applied) add your
own route that checks dependencies and returns `503` until they're ready.

## Environment & secrets

- Configure via environment variables: `DATABASE_URL`, `JWT_SECRET`, `SECRET_KEY`.
  Never commit secrets to git.
- Install the production extras you use: `pip install "jsweb[db,fast,cache]"`.
- Pin versions (`requirements.txt` / lockfile) and deploy the same artifact you tested.

## Production checklist

- [ ] `--reload` off; workers sized to the machine
- [ ] HTTPS terminated at the proxy; HTTP redirects to HTTPS
- [ ] Secrets from environment/secret manager
- [ ] `TrustedHostMiddleware` with real hostnames; CORS allow-list is explicit
      ([Middleware](middleware.md))
- [ ] Rate limiting on, especially `/token` and login routes
      ([Cache & rate limiting](cache-and-rate-limiting.md))
- [ ] Database pool sized for worker count; migrations run as a deploy step
      (`jsweb db upgrade`), not on app startup
- [ ] `/healthz` wired to the load balancer; logs shipped somewhere searchable,
      with request IDs ([Middleware](middleware.md#rate-limiting--request-ids))
- [ ] Static files served by the proxy/CDN, not the app workers
- [ ] Backups + a rollback plan (previous artifact/image) tested once

## Docker sketch

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]
```

Run one container per replica behind your platform's load balancer, and scale
replicas rather than workers when you outgrow one machine.
