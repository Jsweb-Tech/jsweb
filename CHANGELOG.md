# Changelog

All notable changes to JsWeb are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Automatic API docs**: `JsWebApp()` now serves `/docs` (Swagger UI),
  `/redoc` and `/openapi.json` with no `setup_openapi_docs()` call,
  FastAPI-style. Constructor options `title` (default `"JsWeb"`),
  `version` (default `"1.0.0"`), `description`, `docs_url`, `redoc_url`,
  `openapi_url`; setting a URL to `None` disables it (recommended in
  production). The schema is generated lazily on first docs access and
  cached until routes change, and docs are plain static routes, so
  normal requests pay nothing. Legacy config apps honour
  `ENABLE_OPENAPI_DOCS` / `API_TITLE` / `API_VERSION` /
  `OPENAPI_DOCS_URL` / `OPENAPI_REDOC_URL` / `OPENAPI_JSON_URL`.
  `setup_openapi_docs()` still works (idempotent; overrides settings
  and merges legacy decorator-registry metadata).

## [2.0.0] - 2026-12-23

A ground-up performance and feature release: FastAPI-level developer
experience, compiled-at-registration handler plans, runtime security,
realtime support, caching and rate limiting — measured 4–5× faster than
FastAPI across plain, typed, validation and dependency-injection routes
in in-process ASGI benchmarks (see the README benchmark report and
`docs/benchmarks.md`; reproduce with `python benchmarks/bench_asgi.py`).

### Added

- **Typed handler signatures**: path/query/header/cookie/body parameters
  from type hints (`Query`, `Header`, `Cookie`, `Path`, `Body` markers,
  `Annotated[...]` support, list query params), FastAPI-shaped 422
  validation errors, `response_model` filtering, dict/model/dataclass
  return serialisation, method shortcuts (`app.get/post/put/delete/...`),
  route `status_code`/`tags`/`summary` metadata.
- **Dependency injection**: `Depends`, sub-dependencies, yield
  dependencies with teardown, per-request caching, `dependency_overrides`
  for testing, app- and route-level `dependencies=[...]`.
- **Runtime security**: `HTTPBasic`, `HTTPBearer`, `APIKeyHeader/Query/Cookie`,
  `OAuth2PasswordBearer` with scopes via `Security()`, stdlib HS256 JWT
  helpers (`create_access_token`, `decode_token`), automatic OpenAPI
  security schemes, signed-cookie sessions (`request.session`).
- **Security defaults**: CSRF on for cookie/session routes with explicit
  API exemptions, security headers (CSP, `X-Frame-Options`, HSTS on
  HTTPS), request body size limit (413), no stack-trace leakage in 500s.
- **Realtime**: WebSockets (`@app.websocket`) with typed params and DI
  guards, `BackgroundTasks`, `StreamingResponse`, `FileResponse`
  (range/ETag), Server-Sent Events (`EventSourceResponse`).
- **Beyond FastAPI**: response/function cache (in-memory LRU+TTL, Redis
  via `jsweb[cache]`), `ETagMiddleware` (304), rate limiting
  (429 + `Retry-After`), health route, request-id and JSON access-log
  middleware.
- **Async database API**: `init_async_db`, `get_async_session`,
  `AsyncModelBase`, connection pooling — alongside the existing sync API.
- **Middleware & lifecycle**: `add_middleware`, function middleware,
  built-in CORS/GZip/TrustedHost, lifespan protocol plus
  startup/shutdown events, sync handlers run in a threadpool.
- **`TestClient`** with cookie jar, lifespan context and WebSocket support.
- **Signature-driven OpenAPI**: typed routes, parameters, bodies and
  security schemes appear correctly in `/openapi.json`, `/docs`, `/redoc`.
- **Benchmarks in-repo**: `benchmarks/bench_asgi.py` and
  `benchmarks/bench_db.py`, with a benchmark report in the README.
- **Documentation overhaul**: 25 pages with runnable examples at
  <https://jsweb-tech.github.io/jsweb/>, including a
  migration-from-FastAPI guide.
- **Project structure refactor** (#7): implementation organised into
  `jsweb.core`, `jsweb.authn`, `jsweb.db`, `jsweb.realtime` and
  `jsweb.plugins` subpackages; old module paths remain as compatibility
  shims, so existing imports keep working.

### Changed

- **Speed**: handler signatures are compiled once at route registration
  (zero per-request introspection), middleware stack is built once,
  dynamic routing is indexed, orjson fast JSON path via `jsweb[fast]`,
  and DB session middleware is a pass-through when no database is
  configured. Plain routes measure ~66k req/s vs FastAPI ~15k in-process.
- Documentation moved to <https://jsweb-tech.github.io/jsweb/>.
- CI tests Python 3.10–3.13.

### Breaking

- **Database is now optional**: `pip install jsweb` no longer installs
  SQLAlchemy/Alembic. Database users must install `jsweb[db]`
  (plus an async driver such as `aiosqlite`/`asyncpg` for async use).
- **Python >= 3.10 required** (3.8/3.9 are end-of-life and untestable in CI).
- **`Request.json()` raises on malformed JSON** instead of silently
  returning `{}`; invalid JSON bodies now produce a 422.
- Sync handlers now run in a threadpool; thread-local sync DB sessions
  may not observe handler-thread state (model `save()` commits itself).

## [1.2.1] - 2026

Previous stable release. See the GitHub release history for details.

[2.0.0]: https://github.com/Jsweb-Tech/jsweb/releases/tag/v2.0.0
[1.2.1]: https://github.com/Jsweb-Tech/jsweb/releases/tag/v1.2.1
