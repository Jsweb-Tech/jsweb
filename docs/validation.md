# Validation

JsWeb validates requests from your type hints. Declare what you expect; invalid input
is rejected with a `422` before your handler runs, and the same declarations generate
the OpenAPI schema.

## Typed parameters

```python
from typing import Annotated, Optional

from jsweb import Cookie, Header, JsWebApp, Query

app = JsWebApp()


@app.get("/users/{uid}")
async def get_user(
    uid: int,                                   # path
    q: str = "x",                               # query, optional
    verbose: bool = False,                      # query: ?verbose=true
    x_token: str = Header(default="none"),      # header
    session: str = Cookie(default="anon"),      # cookie
):
    return {"id": uid, "q": q, "verbose": verbose}
```

Rules of thumb:

- A parameter named in the path (`{uid}`) comes from the path.
- Other scalar parameters come from the query string.
- `Header(...)`, `Cookie(...)`, `Query(...)`, `Path(...)`, `Body(...)` markers pin the
  location explicitly and can carry `alias=`, `description=`, `example=`, `deprecated=`.
- No default = required. Missing or unparsable values → `422`.
- `list[str]` collects repeated values: `?tags=a&tags=b`.
- `Annotated[...]` style is equivalent and reads better with markers:

```python
@app.get("/search")
async def search(
    tags: Annotated[list[str], Query()] = [],
    limit: Annotated[int, Query()] = 10,
):
    return {"tags": tags, "limit": limit}
```

## Request bodies with Pydantic models

A parameter annotated with a Pydantic `BaseModel` (or a dataclass) is parsed from the
JSON body:

```python
from pydantic import BaseModel, Field


class ItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    price: float = Field(gt=0)
    tags: list[str] = []


@app.post("/items", status_code=201, csrf_exempt=True)
async def create_item(item: ItemIn):
    return item
```

```bash
curl -X POST http://127.0.0.1:8000/items -H "Content-Type: application/json" \
  -d '{"name": "pen", "price": -1}'
# → 422 {"detail": [{"loc": ["body", "price"], "msg": "...", "type": "..."}]}
```

Use Pydantic `Field(...)` constraints (`gt`, `min_length`, `pattern`, …), validators
and nested models exactly as you would in FastAPI — see also
[DTOs & data models](dto-models.md).

Raw bodies are available when you don't want a model:

```python
from jsweb import Body

@app.post("/echo", csrf_exempt=True)
async def echo(payload: dict = Body()):
    return payload
```

Invalid JSON is a `422`, never silently treated as an empty body. Oversized bodies are
rejected with `413` (configurable via `MAX_REQUEST_BODY_SIZE`, see
[Configuration](configuration.md)).

## Response models

`response_model` filters and validates what leaves your API — internal fields never
leak, even if your handler returns them:

```python
class ItemOut(BaseModel):
    name: str
    price: float


@app.get("/item", response_model=ItemOut)
async def get_item():
    return {"name": "pen", "price": 1.5, "cost_price": 0.4}   # cost_price is stripped
# → {"name": "pen", "price": 1.5}
```

Return values are serialized automatically: dicts, lists, Pydantic models, dataclasses
and scalars become JSON; strings become HTML; `None` with `status_code=204` becomes an
empty response. Explicit response objects always pass through unchanged
([Response types](response-types.md)).

## The 422 error shape

Validation failures use the FastAPI-compatible shape, so existing clients and tooling
keep working:

```json
{
  "detail": [
    {"loc": ["path", "uid"], "msg": "Input should be a valid integer", "type": "int_parsing"},
    {"loc": ["query", "q"], "msg": "Field required", "type": "missing"}
  ]
}
```

`loc` tells you where the bad value came from (`path`, `query`, `header`, `cookie`,
`body`), which makes client-side error mapping straightforward.

## Errors you raise yourself

```python
from jsweb import HTTPException, status

@app.get("/items/{item_id}")
async def get_item(item_id: int):
    if item_id not in ITEMS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found")
    return ITEMS[item_id]
```

`HTTPException(status_code, detail, headers=None)` renders as
`{"detail": ...}` with your status and headers. `jsweb.status` provides
`HTTP_201_CREATED`-style constants.

!!! tip "Validate at the boundary, trust inside"
    Put constraints in models and signatures, not in handler code. By the time your
    handler runs, every parameter already has the declared type and satisfies the
    declared constraints.
