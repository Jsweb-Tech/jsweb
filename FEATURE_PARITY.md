# JsWeb vs FastAPI — Feature-Parity Audit

> **Status (2.0.0, 2026-12-23):** the gaps identified by this audit were
> addressed in the 2.0 release — typed params/validation, dependency
> injection, runtime JWT/OAuth2/API-key security, WebSockets, background
> tasks, streaming/SSE, cache, rate limiting, TestClient and
> signature-driven OpenAPI are all implemented and tested (250 tests).
> This file is kept at the repository root as the historical audit
> record; current feature documentation lives at
> <https://jsweb-tech.github.io/jsweb/> and release details in
> `CHANGELOG.md`. Known remaining gaps: `OAuth2PasswordRequestForm`,
> SSE heartbeat, cache stampede protection, multi-worker rate-limit
> state without Redis.

> Evidence-based audit of the code in this repository (branch
> `perf/phase-1-core-speed`, including its uncommitted Phase 1 changes) against
> the feature surface a FastAPI user expects. Inspected: `jsweb/` (`app`,
> `routing`, `request`, `response`, `middleware`, `auth`, `security`, `forms`,
> `dto/`, `docs/`, `admin/`, `cli`, `blueprints`, `database`, `validators`,
> `template`, `static`, `server`), `Tests/`, `examples/`, `sample-app/`, and
> `README.md`. No code was changed for this audit; nothing here is a marketing
> claim. Where the README/examples claim more than the code does, that is
> called out explicitly.

## How to read the statuses

- **Have** — usable end-to-end today, roughly comparable to FastAPI/Starlette
  for that feature (caveats still noted).
- **Partial** — something exists, but it is manual, documentation-only,
  not wired into the app, missing major sub-parts, or has known breakage.
- **Missing** — no runtime implementation. Documentation-only support
  (e.g. an OpenAPI security *scheme* with nothing enforcing it) counts as
  Missing, because a FastAPI user relying on it would be unprotected.

## Summary counts

| Status | Count |
|---|---:|
| Have | **7** |
| Partial | **20** |
| Missing | **21** |
| **Total features audited** | **48** |

The pattern is clear: JsWeb today is a **Flask-style full-stack framework**
(blueprints, Jinja templates, HTML forms, session-cookie auth, auto admin,
CLI scaffolding, Alembic migrations) with an **OpenAPI/DTO layer bolted on**,
rather than a FastAPI-style framework. The single biggest structural gap is
that **handlers receive only `(req, **path_params)`** — there is no signature
introspection, so type-hint parameter injection, dependency injection, and
response-model filtering (the three things that define FastAPI) do not exist
yet. Several "extras beyond FastAPI" (admin, forms, AJAX, CLI, migrations)
are genuinely present and are JsWeb's differentiators; they should be kept
and deepened, not traded away for parity.

## Parity table

| # | FastAPI feature | Status | Code evidence in JsWeb |
|---|---|---|---|
| 1 | Type-hint **path** params (`/items/{id}` + `id: int`, constraints, enums) | Partial | Flask-style converters only: `Route.TYPE_CONVERTERS` (`str/int/float/uuid/path`) in `jsweb/routing.py`; handler annotations are never inspected (`JsWebApp._asgi_app_handler` in `jsweb/app.py` passes `handler(req, **params)`). No `Path(...)` constraints, no enum/datetime conversion, int capped to 32-bit in `_int_converter`. |
| 2 | Type-hint **query** params (defaults, `Query(...)`, list params, validation) | Partial | `Request.query` is a plain `dict` of strings (`_parse_query` in `jsweb/request.py`, first value wins, no repeated-key lists). `@api_query` in `jsweb/docs/decorators.py` only writes OpenAPI metadata — no coercion, defaults, or validation at runtime; handler must parse `req.query` manually (example even uses a non-existent `req.query_params`). |
| 3 | Type-hint **header** params (`Header(...)`, underscore conversion) | Partial | `Request.headers` dict (`_parse_headers`, keys as-sent lower-cased by ASGI). `@api_header` is documentation-only. No injection, no required-header 422. |
| 4 | Type-hint **cookie** params (`Cookie(...)`) | Partial | `Request.cookies` dict (`_parse_cookies`). No `@api_cookie` decorator exists at all (`jsweb/docs/decorators.py` has query/header only), no injection or validation. |
| 5 | **Body** params (Pydantic model / scalar / embedded body injected by type hint) | Partial | Closest equivalent is `@api_body(Dto)` (`jsweb/docs/decorators.py`) which validates and stashes the result on `req.validated_body` / `req.validated_data` via `validate_request_body` in `jsweb/docs/auto_validation.py` — not a handler argument. No scalar/list/union bodies, no `Body(embed=True)`. DTOs themselves are real Pydantic v2 (`JswebBaseModel`, `Field` in `jsweb/dto/models.py`). |
| 6 | **Validation** with structured 422 errors | Partial | Pydantic validation exists for DTO bodies and form validators exist (`jsweb/validators.py`), but: errors return **400, not 422**; `validate_request_body` constructs `JSONResponse(..., status=400)` although the parameter is `status_code` (`jsweb/response.py`), so the error path itself raises `TypeError`; invalid JSON is silently swallowed to `{}` by `Request.json()`; the wrapper `await`s the handler unconditionally, breaking sync handlers. `jsweb/dto/core.py` is dead/broken (imports `JswebBaseModel` from itself) and `jsweb/dto/decorators.py` is a stub (`FieldInfoRegistry` has only a docstring). |
| 7 | **Response models** (filtering, serialization, `response_model_exclude_*`) | Partial | `@api_response(status, Dto)` (`jsweb/docs/decorators.py`) only documents the response. `auto_serialize_response` exists in `jsweb/docs/auto_validation.py` but is never wired into `@api_response` or the app, and it serializes without validating/filtering fields — so secret fields are **not** stripped the way FastAPI strips them. |
| 8 | **Dependency injection** (`Depends`) | Missing | No `Depends`, no signature inspection anywhere in `jsweb/app.py` / `jsweb/routing.py`. Cross-cutting logic is done with decorators (`login_required`, `admin_required` in `jsweb/auth.py`) and middleware only. |
| 9 | **Sub-dependencies**, app/router-level dependencies, `dependency_overrides` | Missing | Follows from #8. `Blueprint` (`jsweb/blueprints.py`) has no `dependencies=`; there is no override mechanism for tests. |
| 10 | **Yield dependencies** (setup/teardown, e.g. DB session per request) | Missing | No yield-dependency support. The one equivalent is hard-coded: `DBSessionMiddleware` (`jsweb/middleware.py`) commits on 2xx / rolls back otherwise — and it does so with a **sync** SQLAlchemy session inside the async loop. |
| 11 | **OpenAPI** schema generation | Partial | Real but manual: `setup_openapi_docs()` / `configure_openapi()` (`jsweb/docs/setup.py`), `OpenAPISchemaBuilder` (OpenAPI 3.0.3, `jsweb/docs/schema_builder.py`), `introspect_app_routes()` (`jsweb/docs/introspection.py`), global `openapi_registry` (`jsweb/docs/registry.py`). Gaps: not automatic on app creation (CLI `run` bolts it on, `jsweb/cli.py`); only the **first** method of a multi-method route is documented (`metadata.method = methods[0]`); schemas are inlined, not `$ref` components, despite registration; `uuid` path params missing from the type map; the global registry leaks routes/schemas across app instances (tests, multiple apps); no callbacks/webhooks, no `openapi_tags` validation. |
| 12 | **Swagger UI / ReDoc** | Have | `swagger_ui_handler`, `redoc_handler`, plus bonus `rapidoc_handler` in `jsweb/docs/ui_handlers.py`, registered by `setup_openapi_docs`. Caveats: assets load from public CDNs (no offline/self-hosted mode), and the spec URL is hard-coded to `/openapi.json` in the HTML even if `openapi_url` is customized. |
| 13 | **OAuth2** (password flow, authorization code, scopes, `OAuth2PasswordBearer`) | Missing | `add_security_scheme(..., type="oauth2", flows=...)` and `@api_security(..., scopes=[...])` only *document* a scheme in OpenAPI. Nothing parses tokens, checks scopes, or provides a `/token` flow. |
| 14 | **JWT** auth helpers | Missing | No JWT encode/decode/verify code and no JWT dependency in `pyproject.toml`. The example API advertises "JWT authentication support" and a `bearer_auth` scheme (`examples/example_api.py`) but `delete_user` performs no authentication at all. |
| 15 | **API-key** auth (`APIKeyHeader/Query/Cookie`) | Missing | Documentable as an OpenAPI scheme only; no runtime extraction or checking. |
| 16 | **HTTP Basic / Bearer** auth (`HTTPBasic`, `HTTPBearer`) | Missing | Same: scheme documentation only (`jsweb/docs/setup.py`). What does exist is a different model — signed session-cookie login (`login_user`/`get_current_user`/`login_required` in `jsweb/auth.py`, itsdangerous, 30-day max age) plus Werkzeug password hashing (`jsweb/security.py`). Good for server-rendered apps; not a substitute for API auth. |
| 17 | **WebSockets** | Missing | `JsWebApp.__call__` returns immediately for any scope whose type is not `"http"` (`jsweb/app.py`) — websocket and lifespan scopes are silently dropped. No `WebSocket` class, no `websocket` route decorator. (`websockets` appears only as a dev dependency.) |
| 18 | **Background tasks** (`BackgroundTasks`, run after response) | Missing | No background-task API; handlers have no way to schedule post-response work except hand-rolled `asyncio.create_task`. |
| 19 | **File uploads** (`UploadFile`, `File(...)`) | Have | Multipart parsing via Werkzeug (`Request._parse_multipart`, `UploadedFile` with `read/save/size/filename/content_type` in `jsweb/request.py`), `FileField` in `jsweb/forms.py`, `FileRequired/FileAllowed/FileSize` validators. Caveats: whole body is buffered in memory first (10 MB cap, `MAX_REQUEST_BODY_SIZE`), no streaming-to-disk, no type-hint injection of files. |
| 20 | **Form data** (`Form(...)`, urlencoded + multipart) | Have | `Request.form()` handles both encodings; class-based `Form` with typed fields and HTML rendering in `jsweb/forms.py`. Caveat: no `Form(...)` parameter injection/validation into handler arguments (see #45 for form-system limits). |
| 21 | **CORS middleware** | Missing | No CORS middleware in `jsweb/middleware.py`; browsers will block cross-origin API calls. This alone blocks most SPA/mobile API use. |
| 22 | **GZip middleware** | Missing | No compression middleware. |
| 23 | **TrustedHost middleware** | Missing | No host validation. |
| 24 | **Custom middleware** (`add_middleware`, `@app.middleware("http")`) | Partial | A `Middleware` base class exists (`jsweb/middleware.py`) but there is **no `app.add_middleware()`** — the stack is hard-coded in `JsWebApp._build_middleware_stack` (CSRF → StaticFiles → DBSession). `SecurityHeadersMiddleware` is defined but never wired in. `ValidationMiddleware` (`jsweb/docs/validation_middleware.py`) is a pass-through stub whose docstring shows the non-existent `app.add_middleware(...)` call. |
| 25 | **Exception handlers** (`HTTPException`, `@app.exception_handler`, validation-error handler) | Missing | No `HTTPException` type and no handler registry. 404/405/500 are hard-coded JSON in `_asgi_app_handler`; exceptions raised *inside* a handler are outside that `try` and propagate to the server. No `Allow` header on 405, no custom error pages. |
| 26 | **Status codes** (`status.HTTP_201_CREATED`, route `status_code=`) | Partial | `status_code=` parameters exist on response classes/helpers (`jsweb/response.py`) and there is an 18-entry `HTTP_STATUS_CODES` dict, but no `status` constants module and no per-route default status. Note the recurring `status=` vs `status_code=` mismatch: `sample-app/views.py` and `examples/example_api.py` call `json(..., status=201)`, which the real `json()` helper does not accept. |
| 27 | **TestClient** | Missing | No test client shipped. `Tests/conftest.py` imports a non-existent `App` from `jsweb` and its `client` fixture just returns the app; tests hand-roll ASGI scopes (e.g. `Tests/test_features.py`). No `dependency_overrides`-style testing story either (see #9). |
| 28 | **Lifespan / startup-shutdown events** | Missing | Lifespan scopes are ignored (see #17); no `@app.on_event`, no lifespan context manager, no startup/shutdown hooks. DB/template/auth init happens eagerly in `JsWebApp.__init__` / CLI instead. |
| 29 | **Routers** (`APIRouter`: prefix, tags, dependencies, `include_router`, nesting) | Partial | `Blueprint` (`jsweb/blueprints.py`) gives name + `url_prefix` + per-blueprint static files, registered via `app.register_blueprint`. Missing vs `APIRouter`: tags/dependencies/responses at router level, nested inclusion, including the same router twice under different prefixes, `include_in_schema`. Endpoint names are namespaced (`blueprint.endpoint`), which is Flask-like and fine. |
| 30 | **Async + sync handlers** | Partial | Both run (`asyncio.iscoroutinefunction` check in `jsweb/app.py`), but sync handlers are called **directly on the event loop**, not in a threadpool as FastAPI/Starlette do — one slow sync handler (or the sync SQLAlchemy session, sync static-file reads) stalls every concurrent request. |
| 31 | **Streaming responses / FileResponse** | Missing | `Response.__call__` always sends one body chunk (`jsweb/response.py`); no `StreamingResponse`, no `FileResponse` (static serving reads the whole file into memory, `jsweb/static.py`), no range-request support. Only the *request* side can stream (`Request.stream()`). |
| 32 | **Server-Sent Events** | Missing | No SSE helper; would need #31 first. |
| 33 | **Templates** (Jinja2) | Have | `render(req, template, context)` with autoescape, `url_for` + CSRF token injected, AJAX partial-template fallback (`jsweb/response.py`); admin has its own isolated Jinja env. Caveats: global template env (one app per process), a second duplicate implementation in `jsweb/template.py`, and `app.filter(...)` registrations are stored but never applied to the env. Beyond FastAPI (which needs Starlette `Jinja2Templates` wiring). |
| 34 | **Static files** | Have | `StaticFilesMiddleware` + `serve_static` (`jsweb/middleware.py`, `jsweb/static.py`) with directory-traversal guard and per-blueprint statics. Caveats: whole-file reads on the event loop, no ETag/Last-Modified/cache headers, no range requests, no `html=True` SPA fallback. |
| 35 | **Sessions & cookies** | Partial | Cookie set/delete with `max_age/expires/path/domain/secure/httponly/samesite` (`Response.set_cookie/delete_cookie`) — comparable to Starlette. But "session" is only a signed user-id cookie (`jsweb/auth.py`): no general `request.session` dict, no server-side/Redis session store, `login_user` does not set `secure=True`, and CSRF cookie is `secure=False` hard-coded in `jsweb/app.py`. |
| 36 | **Admin panel** *(beyond FastAPI)* | Have | Auto CRUD admin generated from SQLAlchemy models: `Admin.register(model)` creates list/add/edit/delete routes behind `admin_required`, with its own templates/static (`jsweb/admin/views.py`). Limits: every column becomes a `StringField` (no type-aware widgets/validation), integer primary keys only, no search/filter/pagination/sorting, no per-model permissions, loads all records. Still a real differentiator FastAPI does not have. |
| 37 | **CLI scaffolding** *(beyond FastAPI)* | Have | `jsweb new/run/db/create-admin` (`jsweb/cli.py`, `create_project`, QR-code LAN access, `--reload` via uvicorn in `jsweb/server.py`). Limits: fixed project layout only (no API-only template), `run` assumes `config.py` + `app.py` in cwd, no `routes`/`openapi`/`test`/`shell` commands. |
| 38 | **Migrations / ORM** *(beyond FastAPI)* | Partial | SQLAlchemy `ModelBase` with `create/update/save/delete/to_dict` and scoped session (`jsweb/database.py`); Alembic via `jsweb db prepare/upgrade` with change preview (`jsweb/cli.py`). Missing: `downgrade` (promised in README, not implemented), history/stamp/current, async engine/session (sync ORM blocks the loop, see #30), and the DB stack is a hard dependency even for API-only apps. |
| 39 | **Caching** | Missing | No response/data cache (in-memory or Redis). Only `never_cache` header decorator (`jsweb/security.py`) — the opposite of a cache. No ETag/conditional-request support. |
| 40 | **Rate limiting** | Missing | No limiter middleware/decorator. |
| 41 | **Metrics / health / readiness** | Missing | No built-in `/health`, `/metrics`, request-id, or tracing. `examples/example_api.py` hand-rolls a `/health` route, which is the current state of the art. Logging config exists (`jsweb/logging_config.py`) but no structured/access-log or observability hooks. |
| 42 | **Return-value handling** (return dict/list/model → JSON) | Partial | Returning `str` → HTML works; returning a **dict raises `TypeError`** in `_asgi_app_handler`, although the README's headline example returns `{"status": "online", ...}`. `json()`/`html()`/`redirect()` helpers exist; optional orjson fast path in `jsweb/response.py`. No JSON encoder for datetime/UUID/Decimal/dataclass/Pydantic models. |
| 43 | **Method shortcut decorators** (`@app.get/post/put/delete`, `status_code=`, `tags=` on the route) | Missing | Only `@app.route(path, methods=[...])` / `@bp.route(...)`. Route metadata lives in separate `@api_*` decorators instead of on the route decorator. |
| 44 | **CSRF + security headers** *(beyond FastAPI)* | Partial | `CSRFMiddleware` is wired in by default (double-submit cookie, header or body token, `secrets.compare_digest`). Problems: it applies to **all** mutating requests including JSON APIs (no exemption mechanism — this fights Bearer/API-key clients and Swagger "try it out"), token cookie is not `Secure`, and `SecurityHeadersMiddleware` exists but is never added to the stack. |
| 45 | **HTML forms & validators** *(beyond FastAPI)* | Partial | Field types (string/password/hidden/int/textarea/bool/select/radio/file), label/HTML rendering, validators (`DataRequired/Email/Length/EqualTo/File*`). Limits: field objects are class attributes shared/mutated across form instances (state leaks between requests), no CSRF field integration in the form itself, no `FloatField/DateField/DecimalField`, errors are plain strings. |
| 46 | **Zero-config AJAX / SPA feel** *(beyond FastAPI)* | Partial | `HTMLResponse` injects `jsweb.js` into full pages and `render()` serves `partials/` templates for `X-Requested-With: XMLHttpRequest`. No documented JS API, no hx-style attributes/partials protocol, script is injected into every full HTML response with no opt-out. Promising differentiator, currently thin. |
| 47 | **Settings / config** (typed settings, env validation) | Partial | `JsWebApp(config=...)` requires a config object/module; CLI `load_config()` overlays `JSWEB_*` env vars with basic type coercion (`jsweb/cli.py`). No typed/validated settings model, no `.env` loading, config attributes are accessed ad-hoc via `getattr`/`hasattr` throughout. |
| 48 | **Path-operation metadata** (tags, summary, description, deprecated, responses) | Partial | Available via `@api_operation/@api_tags/@api_response/@api_security` (`jsweb/docs/decorators.py`) and docstring extraction, but separate from the route decorator (see #43), and subject to the OpenAPI gaps in #11. |

## Correctness blockers found during the audit

These are not parity gaps but bugs that make existing features fail; they
should be fixed before building on top of them:

1. `@api_body` validation failure path crashes: `JSONResponse(..., status=400)`
   vs the real `status_code` parameter (`jsweb/docs/auto_validation.py`), and
   the same `status=` mistake in `sample-app/views.py` and
   `examples/example_api.py`.
2. README's basic example returns a `dict`, which `JsWebApp` rejects with
   `TypeError` (only `str` is auto-converted).
3. `Request.json()` returns `{}` for invalid JSON instead of signalling an
   error, so malformed bodies surface as confusing DTO validation failures.
4. `validate_request_body` always `await`s the handler — sync handlers break
   when combined with `@api_body`.
5. `jsweb/dto/core.py` imports from itself (dead, broken); `FieldInfoRegistry`
   in `jsweb/dto/decorators.py` is an empty stub; `ValidationMiddleware` is a
   no-op whose docstring uses a non-existent `app.add_middleware`.
6. `Tests/conftest.py` imports non-existent `App`; there is no working shared
   test-client fixture.
7. OpenAPI: only the first method per route is documented; global registry
   contaminates subsequent apps/tests; Swagger/ReDoc hard-code
   `/openapi.json`; `uuid` path params get no schema type.
8. `SecurityHeadersMiddleware` and `app.filter(...)` template filters are
   defined but never wired in.
9. CSRF protection cannot be exempted per-route, which blocks token-based
   API clients; session/CSRF cookies are not `Secure`.
10. Admin form fields are all `StringField` and form field instances are
    shared class attributes (cross-request state leakage).

## Top 8 gaps (in impact order)

1. **No dependency injection / signature introspection** (#8–#10, #1–#5).
   This is FastAPI's core; without it there are no typed params, no
   `Depends`, no yield-cleanup, no test overrides.
2. **No runtime API security** (#13–#16). OAuth2/JWT/API-key/Basic/Bearer are
   OpenAPI decoration only — a user who trusts the docs ships an open API.
3. **No exception handling** (#25) and broken validation-error path (#6):
   errors are hard-coded or crash; no `HTTPException`, no 422 contract.
4. **No CORS** (#21) and no way to add middleware (#24) — cross-origin
   frontends cannot use a JsWeb API at all today.
5. **No WebSockets / lifespan** (#17, #28): non-HTTP scopes are dropped, so
   realtime features and clean startup/shutdown are impossible.
6. **No response models / return serialization** (#7, #42): secrets are not
   filtered, dict returns crash despite the README.
7. **No TestClient** (#27): users cannot test apps the FastAPI way; the
   repo's own conftest is broken.
8. **No streaming/background/SSE** (#18, #31, #32) and sync work blocking the
   event loop (#30, #38): large files, long jobs, and live updates have no
   supported path.

## Prioritised plan to parity — and beyond

### Phase 3 — Core API parity (the FastAPI contract)

Goal: a FastAPI user can write a typed API in JsWeb without dropping to
`req.*` dicts.

1. Signature introspection engine: parse handler annotations once at route
   registration; inject path/query/header/cookie/body params with
   `Path/Query/Header/Cookie/Body` markers, defaults, constraints, enums,
   list params; 422 with FastAPI-shaped `detail` errors.
2. Dependency injection: `Depends`, sub-dependencies, router/app-level
   dependencies, yield dependencies with teardown, `dependency_overrides`.
3. Exception system: `HTTPException`, `@app.exception_handler`, default
   404/405 (with `Allow`)/422/500 handlers, handler exceptions caught.
4. Return serialization + response models: dict/list/model returns, field
   filtering, `response_model_exclude_unset/none`, datetime/UUID/Decimal
   encoder; fix the `status=` bugs and invalid-JSON handling.
5. Routing ergonomics: `@app.get/post/...` shortcuts with `status_code`,
   `tags`, `summary`, `deprecated`, `responses`; `APIRouter`-grade
   blueprints (tags/dependencies/nesting) while keeping the `Blueprint` name.
6. Middleware registration (`add_middleware`, `@app.middleware("http")`) +
   built-in **CORS, GZip, TrustedHost**; wire `SecurityHeadersMiddleware`;
   per-route CSRF exemption for token APIs.
7. Lifespan protocol support + startup/shutdown hooks; sync handlers (and
   sync DB calls) offloaded to a threadpool.
8. `TestClient` (httpx/ASGI-transport based) + fix `Tests/conftest.py`;
   OpenAPI generated from the new signatures automatically (all methods,
   `$ref` components, per-app registry, configurable spec URL in UIs).

### Phase 4 — Security, realtime, and async completeness

1. Runtime security: `HTTPBasic`, `HTTPBearer`, `APIKeyHeader/Query/Cookie`,
   OAuth2 password + authorization-code flows with scopes, JWT
   encode/decode/verify helpers — all as dependencies (Phase 3) that also
   emit correct OpenAPI schemes automatically.
2. WebSockets: `WebSocket` class, `@app.websocket` / blueprint websockets,
   accept/send/receive/close, dependency injection for sockets, broadcast
   helper.
3. Background tasks (`BackgroundTasks` param, post-response execution),
   `StreamingResponse`, `FileResponse` with range/ETag support, SSE helper.
4. Async database option: async SQLAlchemy engine/session as a yield
   dependency; keep sync `ModelBase` for full-stack apps but stop blocking
   the loop by default.
5. Sessions done properly: `request.session` dict, signed-cookie and
   server-side (Redis) backends, `Secure` cookie defaults behind HTTPS.
6. Status-code constants module; request-id + structured access logging.

### Phase 5 — Production extras and rich features beyond FastAPI

Parity is the floor; these are where JsWeb can be *better* than FastAPI for
full-stack Python developers:

1. **Caching**: response cache + `@cache` decorator, in-memory and Redis
   backends, ETag/conditional requests, cache invalidation hooks.
2. **Rate limiting**: per-IP/per-user/per-route limits as middleware and as a
   dependency, Redis-backed option, standard `X-RateLimit-*` headers.
3. **Observability**: built-in `/health` + `/ready`, Prometheus `/metrics`,
   OpenTelemetry tracing hooks, admin-visible request stats.
4. **Admin v2**: type-aware widgets/validation, search/filter/sort/pagination,
   per-model permissions, inline relations, audit log, custom actions —
   a Django-admin-class panel FastAPI simply does not offer.
5. **Forms/AJAX v2**: per-instance fields, CSRF-integrated forms, more field
   types, a documented htmx-style partials protocol building on the existing
   zero-config AJAX, form-to-DTO bridge so one model drives API + HTML form.
6. **CLI v2**: API-only and full-stack project templates, `jsweb routes`,
   `jsweb openapi` (export spec / generate client), `jsweb shell`,
   `jsweb test`, `db downgrade/history/stamp`, `create-admin` hardening.
7. **Jobs & scheduling**: built-in task queue interface (in-process for dev,
   Redis/RQ-style for prod) and cron-style scheduled tasks, integrated with
   background tasks from Phase 4.
8. **Realtime extras**: WebSocket rooms/presence, SSE channels, and an
   admin live-activity view on top of Phase 4 sockets.
9. **Typed settings**: Pydantic-backed settings with `.env` support and
   startup validation, replacing ad-hoc `getattr(config, ...)`.
10. **OpenAPI extras**: self-hosted Swagger/ReDoc assets (offline mode),
    Scalar/RapiDoc already started — finish it; spec linting in CI;
    generated TypeScript/Python clients from the spec.

## Bottom line

- **Today**: 7 Have / 20 Partial / 21 Missing out of 48 audited features.
  JsWeb is a credible Flask-style full-stack framework (templates, forms,
  admin, CLI, migrations, session auth, static files, uploads) with a
  documentation-grade OpenAPI/DTO layer.
- **Not yet**: a FastAPI replacement. Typed parameter injection, dependency
  injection, runtime API security, exception handling, CORS, WebSockets,
  lifespan, streaming, and a test client are absent, and a few advertised
  paths (dict returns, `status=` examples, JWT in the example API,
  `db downgrade` in the README) do not work as written.
- **Path**: Phase 3 builds the FastAPI contract (signatures + DI + errors +
  middleware + lifespan + TestClient), Phase 4 adds security/realtime/async
  completeness, Phase 5 turns JsWeb's existing full-stack extras (admin,
  forms, AJAX, CLI) plus caching/rate-limiting/metrics into advantages
  FastAPI does not have.

## Phase 3 update (2026-12-23, uncommitted)

Core API parity implemented with precompiled handler plans
(`jsweb/plan.py`): signature analysis once at registration, cached
Pydantic TypeAdapters, flat extractor tuples per request, legacy
`(req, **path_params)` routes keep the fast path (~73k req/s /hello).

Now **Have**: typed path/query/header/cookie/body params with markers +
422s (#1-6), response models + return serialization (#7, #42), DI with
sub/yield dependencies + overrides (#8-10), signature-driven OpenAPI for
all methods (#11), CORS/GZip/TrustedHost + `add_middleware` +
`@app.middleware("http")` (#21-24), exception system (#25), status
constants + route `status_code=` (#26), TestClient (#27), lifespan +
startup/shutdown (#28), sync handlers/deps in threadpool (#30), method
shortcuts (#43), per-route/config CSRF exemption + security headers
wired in (#44). Same-path multi-method static routes fixed.

Security hardening: CSRF on by default for cookie routes, exempt only
explicit `csrf_exempt` routes / `CSRF_EXEMPT_PATHS` / Authorization-header
API clients; security headers (nosniff, DENY, Referrer-Policy, HSTS only
on https) on by default for SECRET_KEY apps; request body size limit
(413, `MAX_REQUEST_BODY_SIZE` config); strict JSON errors (422, no silent
`{}`); 500s never leak stack traces/internals; CSRF token comparison is
constant-time (`secrets.compare_digest`); password hashing verified
Werkzeug scrypt (strong, salted).

Benchmarks (in-process ASGI, median): plain /hello 73,356 vs FastAPI
15,259; typed path+query 34,670 vs 9,390; POST Pydantic validation
39,014 vs 8,869; DI 49,835 vs 10,356 req/s. Tests: 151 passed,
29 skipped.

Remaining for Phase 4: runtime OAuth2/JWT/API-key/Basic/Bearer (#13-16),
WebSockets (#17), background tasks (#18), streaming/FileResponse/SSE
(#31-32), sessions (#35). Phase 5: cache, rate limiting, metrics,
admin/forms/CLI v2, jobs, typed settings.

## Update 2026-12-23 (Phase 4 + 5)
Runtime security (HTTPBasic/Bearer, APIKey header/query/cookie, OAuth2PasswordBearer + scopes, stdlib HS256 JWT), WebSockets with DI/typed params + TestClient support, BackgroundTasks injection, Streaming/File/SSE responses, signed-cookie sessions (`jsweb_session`), cache (memory LRU/TTL + Redis extra, `@cache`, ETag/304), rate limiting (429 + Retry-After), request-id/access-log/healthz are now implemented and tested (250 passed, 29 skipped). Remaining known gaps: OAuth2PasswordRequestForm helper, SSE heartbeat, cache stampede protection, multi-worker rate-limit/cache state without Redis, client generation, typed settings.
