# Database

JsWeb's database support is **optional** and built on
[SQLAlchemy 2.0](https://www.sqlalchemy.org/) with [Alembic](https://alembic.sqlalchemy.org/)
migrations. Install it only if you need it — API-only apps never import SQLAlchemy:

```bash
pip install "jsweb[db]"
# plus an async driver if you use the async API:
pip install aiosqlite     # SQLite
pip install asyncpg       # PostgreSQL
```

You can use the **async** API (recommended for APIs), the **sync** API (classic
full-stack style), or both in one app.

## Async database (recommended)

Initialize once at startup with an **async-driver URL**, then use
`get_async_session()` inside handlers. It commits on clean exit, rolls back on
exception, and always closes the session:

```python title="main.py"
from sqlalchemy import select

from jsweb import JsWebApp
from jsweb.database import get_async_session, init_async_db

from models import User

app = JsWebApp()


@app.on_startup
async def startup():
    init_async_db("sqlite+aiosqlite:///app.db")
    # PostgreSQL: "postgresql+asyncpg://user:pass@host/dbname"


@app.get("/users/{uid}")
async def get_user(uid: int):
    async with get_async_session(commit=False) as session:   # read-only
        user = await session.get(User, uid)
        if user is None:
            raise HTTPException(404, "User not found")
        return {"id": user.id, "username": user.username}


@app.post("/users", status_code=201, csrf_exempt=True)
async def create_user(payload: UserIn):
    async with get_async_session() as session:               # commits on exit
        user = User(username=payload.username, email=payload.email)
        session.add(user)
        await session.flush()
        return {"id": user.id, "username": user.username}
```

Querying uses standard SQLAlchemy 2.0 style:

```python
async with get_async_session(commit=False) as session:
    result = await session.execute(
        select(User).where(User.username == "ada").order_by(User.id).limit(10)
    )
    users = result.scalars().all()
```

Pool tuning is forwarded to `create_async_engine`:
`init_async_db(url, pool_size=10, max_overflow=20, pool_pre_ping=True)`.
Call `await dispose_async_db()` on shutdown to close the pool cleanly.

!!! warning "Async URL needs an async driver"
    `init_async_db("sqlite:///app.db")` raises `ValueError` — the URL must name an
    async driver (`sqlite+aiosqlite://`, `postgresql+asyncpg://`, `mysql+aiomysql://`).
    Use `init_db()` for sync URLs.

!!! tip "As a dependency"
    Wrap the session in a `yield` dependency to share it across handlers — see
    [Dependency injection](dependency-injection.md#yield-dependencies-setup--cleanup).

## Defining models

Models inherit from `ModelBase` and work with both the sync and async APIs:

```python title="models.py"
from datetime import datetime

from jsweb.database import Boolean, Column, DateTime, Integer, ModelBase, String, Text


class User(ModelBase):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(80), unique=True, nullable=False)
    email = Column(String(120), unique=True, nullable=False)
    active = Column(Boolean, default=True)
    bio = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<User {self.username}>"
```

Common column types: `Integer`, `String(n)`, `Text`, `Boolean`, `Float`, `DateTime`,
`Date`, `JSON`, `Enum`. Common options: `primary_key=True`, `unique=True`,
`nullable=False`, `default=...`, `index=True`.

Relationships use standard SQLAlchemy:

```python
from jsweb.database import ForeignKey, relationship


class Author(ModelBase):
    __tablename__ = "authors"
    id = Column(Integer, primary_key=True)
    name = Column(String(100))
    books = relationship("Book", back_populates="author")


class Book(ModelBase):
    __tablename__ = "books"
    id = Column(Integer, primary_key=True)
    title = Column(String(200))
    author_id = Column(Integer, ForeignKey("authors.id"))
    author = relationship("Author", back_populates="books")
```

## Sync database (classic full-stack)

In a scaffolded project, set `DATABASE_URL` in `config.py` and JsWeb initializes the
right engine for you (async driver in the URL → async engine, otherwise sync):

```python title="config.py"
DATABASE_URL = "sqlite:///app.db"
```

Then models get a Flask-SQLAlchemy-style query interface:

```python
user = User.query.get(1)                                  # Optional[User]
users = User.query.all()                                  # list[User]
ada = User.query.filter_by(username="ada").first()
admins = User.query.filter(User.active == True).all()     # noqa: E712

new_user = User.create(username="john", email="john@example.com")
new_user.update(email="john@new.example.com")
new_user.delete()
```

| Method | Returns |
|---|---|
| `Model.create(**kwargs)` | the created instance |
| `instance.save()` / `.update(**kwargs)` / `.delete()` | `None` |
| `Model.query.get(id)` / `.first()` | instance or `None` |
| `Model.query.all()` | `list[Model]` |
| `Model.query.filter_by(...)` / `.filter(...)` | query builder (`.order_by()`, `.limit()`, `.offset()`, `.count()`) |

!!! warning "Sync queries block the event loop"
    In `async def` handlers, prefer the async API. Sync model calls are fine in sync
    (`def`) handlers, which JsWeb runs in a threadpool.

## Migrations

With `jsweb[db]` installed, manage schema changes with the CLI (Alembic under the hood):

```bash
jsweb db prepare -m "add users table"   # autogenerate a migration from your models
jsweb db upgrade                        # apply migrations
jsweb db downgrade                      # revert the last migration
```

Always review autogenerated migrations before applying them — especially column
renames and type changes, which autogeneration can misread as drop + add.

## Supported databases

| Database | Sync URL | Async URL |
|---|---|---|
| SQLite | `sqlite:///app.db` | `sqlite+aiosqlite:///app.db` |
| PostgreSQL | `postgresql://user:pass@host/db` | `postgresql+asyncpg://user:pass@host/db` |
| MySQL / MariaDB | `mysql://user:pass@host/db` | `mysql+aiomysql://user:pass@host/db` |

## Best practices

- One session per request; let `get_async_session()` commit/roll back for you.
- `commit=False` for read-only handlers.
- Never build SQL by string interpolation — use SQLAlchemy expressions/parameters.
- Return Pydantic `response_model`s from handlers, not ORM objects, so your API shape
  is explicit and internal columns don't leak ([Validation](validation.md)).
- In production, size the pool for your worker count: total connections ≈
  workers × (`pool_size` + `max_overflow`) must stay under your database's limit.
