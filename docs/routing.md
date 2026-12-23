# Routing

Routes map a URL + HTTP method to a handler function. JsWeb supports two handler
styles, and you can mix them in the same app:

=== "Typed (recommended for APIs)"

    ```python
    from jsweb import JsWebApp

    app = JsWebApp()

    @app.get("/users/{uid}")
    async def get_user(uid: int, q: str = "x"):
        return {"id": uid, "q": q}
    ```

    Parameters are parsed and validated from the signature, and the route appears in
    the OpenAPI schema automatically.

=== "Classic (full-stack)"

    ```python
    @app.route("/users/<int:uid>")
    async def get_user(req, uid):
        return {"id": uid, "path": req.path}
    ```

    The handler receives the `Request` object plus path parameters — handy for
    templates, forms and sessions. See [Templating](templating.md) and [Forms](forms.md).

## HTTP methods

```python
@app.get("/items")
async def list_items(): ...

@app.post("/items", status_code=201, csrf_exempt=True)
async def create_item(item: Item): ...

@app.put("/items/{item_id}", csrf_exempt=True)
async def replace_item(item_id: int, item: Item): ...

@app.patch("/items/{item_id}", csrf_exempt=True)
async def update_item(item_id: int, item: Item): ...

@app.delete("/items/{item_id}", status_code=204, csrf_exempt=True)
async def delete_item(item_id: int):
    return None
```

`head` and `options` shortcuts exist too. For several methods on one handler use
`@app.route(path, methods=["GET", "POST"])`. A request with a wrong method gets a
`405` with an `Allow` header (cookie-authenticated state-changing requests without
a CSRF token get `403` first — see below); an unknown path gets `404 {"detail": "Not Found"}`.

!!! warning "State-changing API routes need `csrf_exempt=True`"
    `POST`/`PUT`/`PATCH`/`DELETE` routes are CSRF-protected by default (cookie-based
    protection). Stateless APIs should pass `csrf_exempt=True`; requests with an
    `Authorization` header are exempt automatically. See
    [Security](security.md#csrf-protection).

## Path parameters

Declare them in the path and type them in the signature:

```python
@app.get("/users/{uid}/posts/{post_id}")
async def get_post(uid: int, post_id: int):
    return {"uid": uid, "post_id": post_id}
```

- The annotation drives conversion: `uid: int` rejects `/users/nope` with `422`.
- Supported annotations include `int`, `float`, `str`, `bool`, `UUID`, enums and
  `Optional[...]`; see [Validation](validation.md).
- Classic converter syntax also works: `/users/<int:uid>`, `<float:x>`, `<uuid:id>`,
  `<path:rest>` (matches slashes, for catch-all routes).

```python
@app.get("/files/{rest:path}")
async def serve_file(rest: str):
    return {"path": rest}
```

!!! tip "Order matters for overlapping routes"
    Routes are matched in registration order within their bucket, so register
    `/users/me` **before** `/users/{uid}` if both exist.

## Query, header and cookie parameters

Any typed parameter that is not in the path is read from the query string by default.
Use markers to read from elsewhere or to document the parameter:

```python
from typing import Annotated

from jsweb import Cookie, Header, Query

@app.get("/search")
async def search(
    q: str,                                            # required query param
    limit: int = 10,                                   # optional, with default
    tags: Annotated[list[str], Query()] = [],          # ?tags=a&tags=b
    x_token: str = Header(default="none"),             # X-Token header
    session: str = Cookie(default="anon"),             # session cookie
):
    return {"q": q, "limit": limit, "tags": tags}
```

Header names are matched case-insensitively with underscores converted to hyphens
(`x_token` → `X-Token`); use `Header(alias="X-Custom-Name")` to override. Full details
in [Validation](validation.md).

## Route options

```python
@app.get(
    "/users/{uid}",
    tags=["users"],                 # group in /docs
    summary="Get one user",         # shown in /docs (docstring works too)
    response_model=UserOut,         # filter/validate the response
    status_code=200,
    dependencies=[Depends(require_token)],   # side-effect dependencies
    deprecated=False,
    include_in_schema=True,
)
async def get_user(uid: int):
    """Get a user by id."""
    ...
```

| Option | Purpose |
|---|---|
| `status_code` | Success status (default `200`) |
| `response_model` | Pydantic model used to filter/serialize the return value |
| `tags`, `summary`, `description` | OpenAPI documentation |
| `dependencies` | `Depends(...)` list run before the handler (auth checks etc.) |
| `csrf_exempt` | Skip cookie-CSRF for stateless API routes |
| `include_in_schema` | Hide the route from `/docs` when `False` |
| `deprecated` | Mark deprecated in the OpenAPI schema |

## Errors with `HTTPException`

```python
from jsweb import HTTPException

@app.get("/items/{item_id}")
async def get_item(item_id: int):
    item = find_item(item_id)
    if item is None:
        raise HTTPException(404, "Item not found")
    return item
# → 404 {"detail": "Item not found"}
```

Custom exception handlers:

```python
@app.exception_handler(ValueError)
async def handle_value_error(req, exc):
    from jsweb import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=400)
```

Unhandled exceptions return a generic `500 {"detail": "Internal Server Error"}` —
tracebacks and internals are never leaked to clients.

## Organizing routes: blueprints

For larger apps, group routes into [blueprints](blueprints.md) (JsWeb's router modules)
and register them on the app:

```python
from jsweb import Blueprint, JsWebApp

users_bp = Blueprint("users", url_prefix="/users")

@users_bp.get("/{uid}")
async def get_user(uid: int):
    return {"id": uid}

app = JsWebApp()
app.register_blueprint(users_bp)   # alias: app.include_router(users_bp)
```

## Health check

Register the built-in health endpoint for load balancers and orchestrators:

```python
from jsweb.observability import add_health_route

add_health_route(app)   # GET /healthz
```

```bash
curl http://127.0.0.1:8000/healthz
# → {"status": "ok"}
```

See [Deployment](deployment.md) for how to use it in production.
