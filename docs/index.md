---
hide:
  - navigation
  - toc
---

<style>
  .md-typeset h1 { display: none; }
</style>

<p align="center">
  <img src="https://github.com/Jsweb-Tech/jsweb/blob/main/images/jsweb-main-logo.png?raw=true" alt="JsWeb Logo" width="220">
</p>

<p align="center" style="font-size: 1.35em; font-weight: 600; margin-bottom: 0.4em;">
  FastAPI-style APIs. Flask-style full-stack. One lightweight ASGI framework.
</p>

<p align="center">
  Typed parameters, dependency injection, JWT/OAuth2 security, WebSockets, caching and
  auto-generated OpenAPI docs — plus Jinja2 templates, forms, an admin panel and a CLI,
  in a single pure-Python package with a very small core.
</p>

<p align="center">
  <a href="https://pypi.org/project/jsweb/"><img src="https://img.shields.io/pypi/v/jsweb" alt="PyPI version"></a>
  <a href="https://pypi.org/project/jsweb/"><img src="https://img.shields.io/pypi/pyversions/jsweb" alt="Python versions"></a>
  <a href="https://pypi.org/project/jsweb/"><img src="https://img.shields.io/pypi/dm/jsweb" alt="PyPI downloads"></a>
  <a href="https://github.com/Jsweb-Tech/jsweb/actions/workflows/tests.yml"><img src="https://github.com/Jsweb-Tech/jsweb/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://github.com/Jsweb-Tech/jsweb/blob/main/LICENSE"><img src="https://img.shields.io/github/license/Jsweb-Tech/jsweb" alt="License"></a>
</p>

```bash
pip install jsweb
```

```python title="main.py"
from jsweb import JsWebApp

app = JsWebApp(title="My API")


@app.get("/users/{uid}")
async def get_user(uid: int, q: str = "x"):
    return {"id": uid, "q": q}
```

```bash
uvicorn main:app --reload
# → http://127.0.0.1:8000/users/42?q=hi   {"id": 42, "q": "hi"}
```

That one typed signature gives you parsing, `422` validation errors, and an OpenAPI
schema, served automatically at `/docs`, `/redoc` and `/openapi.json`
(see [Getting started](getting-started.md)) for
interactive docs at `/docs` and `/redoc`.

## Why JsWeb?

- **⚡ Fast by design** — handler plans and the middleware stack are compiled once, not
  rebuilt per request; dynamic routes are indexed; JSON uses orjson when available.
  See the [benchmarks](benchmarks.md) — including the caveats.
- **🧠 Typed, validated, documented** — Pydantic v2 models, typed
  query/header/cookie/body parameters, `response_model` filtering, OpenAPI 3 output.
- **🔐 Secure by default** — CSRF for cookie routes, security headers, scrypt password
  hashing, JWT/OAuth2/API-key schemes, rate limiting, request IDs.
- **🧩 Full-stack when you want it** — Jinja2 templates, forms, sessions, auto admin
  panel, blueprints, optional SQLAlchemy (sync + async) with Alembic, scaffolding CLI.
  A pure API app never imports the database stack.
- **📦 Lightweight core** — extras pull in only what you use:
  `jsweb[db]`, `jsweb[fast]`, `jsweb[cache]`.

## Start here

| I want to… | Go to |
|---|---|
| Install and run my first app | [Getting started](getting-started.md) |
| Define routes and typed parameters | [Routing](routing.md), [Validation](validation.md) |
| Share logic with dependency injection | [Dependency injection](dependency-injection.md) |
| Add login / JWT / API keys | [Security](security.md) |
| Push real-time updates | [WebSockets](websockets.md), [Background tasks & streaming](background-tasks.md) |
| Store data | [Database](database.md) |
| Speed things up / protect endpoints | [Cache & rate limiting](cache-and-rate-limiting.md), [Middleware](middleware.md) |
| Test and ship | [Testing](testing.md), [Deployment](deployment.md) |
| Move an existing FastAPI app | [Migrating from FastAPI](migration-from-fastapi.md) |
| Build server-rendered pages | [Templating](templating.md), [Forms](forms.md), [Admin](admin.md), [Blueprints](blueprints.md) |

## Community

- **GitHub**: [Jsweb-Tech/jsweb](https://github.com/Jsweb-Tech/jsweb)
- **Discord**: [Join the community](https://discord.gg/cqg5wgEVhP)
- **Issues**: [Report a bug](https://github.com/Jsweb-Tech/jsweb/issues)
- **Sponsor**: [GitHub Sponsors](https://github.com/sponsors/Jones-peter)

JsWeb is MIT-licensed. Copyright © 2025 Jones Peter.
