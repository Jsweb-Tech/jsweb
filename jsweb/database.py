"""Database support for JsWeb (optional).

Importing this module does **not** import SQLAlchemy. The ORM objects
(``ModelBase``, ``db_session``, ``Column``, ...) are built lazily on first
access (PEP 562 module ``__getattr__``), so a JsWeb app that never touches
the database runs fine without the ``jsweb[db]`` extra installed::

    pip install jsweb          # no SQLAlchemy, no Alembic
    pip install "jsweb[db]"    # SQLAlchemy 2 + Alembic, sync and async

Sync usage (unchanged from earlier releases)::

    from jsweb.database import ModelBase, Column, Integer, String, init_db

    init_db("sqlite:///app.db")

    class User(ModelBase):
        __tablename__ = "users"
        id = Column(Integer, primary_key=True)
        name = Column(String(80))

Async usage (SQLAlchemy 2 asyncio; needs an async driver such as
``aiosqlite`` for SQLite or ``asyncpg`` for PostgreSQL)::

    from jsweb.database import init_async_db, get_async_session, dispose_async_db

    init_async_db("sqlite+aiosqlite:///app.db")

    async def handler(req):
        async with get_async_session() as session:
            result = await session.execute(select(User))
            ...

    await dispose_async_db()  # on shutdown

``ModelBase``/``Base`` metadata is shared between the sync and async
engines, so the same model classes work with both (just don't call the
sync ``ModelBase.save()`` from async code; use ``AsyncModelBase`` or
``session.add(...)`` directly).
"""

from __future__ import annotations

import contextlib
import logging

logger = logging.getLogger(__name__)

_MISSING_EXTRA_MSG = (
    "JsWeb database support requires SQLAlchemy, which is not installed. "
    'Install the database extra: pip install "jsweb[db]"'
)

# Names that require SQLAlchemy and are therefore built lazily on access.
_LAZY_NAMES = frozenset(
    {
        "Session",
        "db_session",
        "Base",
        "ModelBase",
        "AsyncModelBase",
        "Column",
        "Integer",
        "String",
        "Float",
        "Boolean",
        "DateTime",
        "Text",
        "ForeignKey",
        "UniqueConstraint",
        "relationship",
    }
)

_loaded = False
_engine = None
_async_engine = None
_async_session_factory = None


class DatabaseError(Exception):
    """Custom exception raised for database operation failures."""

    pass


def _require_sqlalchemy():
    """Import SQLAlchemy or raise a clear error naming the extra to install."""
    try:
        import sqlalchemy
    except ImportError as exc:
        raise ImportError(_MISSING_EXTRA_MSG) from exc
    return sqlalchemy


def _load_sync():
    """Build the sync ORM objects (Session, db_session, Base, ModelBase...).

    Runs at most once, on first database use. Raises ImportError with
    install instructions when SQLAlchemy is absent.
    """
    global _loaded
    if _loaded:
        return
    _require_sqlalchemy()

    from sqlalchemy import (  # noqa: F401  (re-exported via module globals)
        Boolean,
        Column,
        DateTime,
        Float,
        ForeignKey,
        Integer,
        String,
        Text,
        UniqueConstraint,
    )
    from sqlalchemy.exc import IntegrityError, SQLAlchemyError
    from sqlalchemy.inspection import inspect
    from sqlalchemy.orm import (
        declarative_base,
        relationship,
        scoped_session,
        sessionmaker,
    )

    Session = sessionmaker(expire_on_commit=False)
    db_session = scoped_session(Session)

    Base = declarative_base()
    Base.query = db_session.query_property()

    def _handle_db_error(e):
        db_session.rollback()
        if isinstance(e, IntegrityError):
            raise DatabaseError(f"Constraint failed: {e.orig}") from e
        raise DatabaseError(f"Database operation failed: {e}") from e

    class ModelBase(Base):
        """Abstract base model with sync convenience methods.

        Inherit from this class to give your models helper methods like
        ``save()``, ``delete()``, ``update()``, and ``create()``. The actual
        commit is typically managed by ``DBSessionMiddleware`` at the end of
        the request-response cycle (when a sync DB is configured).
        """

        __abstract__ = True

        @classmethod
        def create(cls, **kwargs):
            """Create and save a new model instance in a single step."""
            instance = cls(**kwargs)
            instance.save()
            return instance

        def update(self, **kwargs):
            """Update attributes of the model instance and save the changes."""
            for key, value in kwargs.items():
                setattr(self, key, value)
            self.save()

        def save(self):
            """Add the object to the sync session (commit is external)."""
            try:
                db_session.add(self)
            except SQLAlchemyError as e:
                _handle_db_error(e)

        def delete(self):
            """Mark the object for deletion in the sync session."""
            try:
                db_session.delete(self)
            except SQLAlchemyError as e:
                _handle_db_error(e)

        def to_dict(self):
            """Return a dict of the model's column values."""
            return {
                c.key: getattr(self, c.key)
                for c in inspect(self).mapper.column_attrs
            }

    class AsyncModelBase(Base):
        """Abstract base model with async convenience methods.

        Same shared metadata as ``ModelBase``; methods take the
        ``AsyncSession`` explicitly::

            async with get_async_session() as session:
                user = await User.create(session, name="Ada")
        """

        __abstract__ = True

        @classmethod
        async def create(cls, session, **kwargs):
            """Create, add and flush a new instance; returns it."""
            instance = cls(**kwargs)
            await instance.save(session)
            return instance

        async def save(self, session):
            """Add the object to ``session`` and flush (commit is external,
            normally handled by ``get_async_session`` on clean exit)."""
            session.add(self)
            await session.flush()

        async def delete(self, session):
            """Mark the object for deletion in ``session`` and flush."""
            await session.delete(self)
            await session.flush()

        def to_dict(self):
            """Return a dict of the model's column values."""
            return {
                c.key: getattr(self, c.key)
                for c in inspect(self).mapper.column_attrs
            }

    globals().update(
        Session=Session,
        db_session=db_session,
        Base=Base,
        ModelBase=ModelBase,
        AsyncModelBase=AsyncModelBase,
        Column=Column,
        Integer=Integer,
        String=String,
        Float=Float,
        Boolean=Boolean,
        DateTime=DateTime,
        Text=Text,
        ForeignKey=ForeignKey,
        UniqueConstraint=UniqueConstraint,
        relationship=relationship,
        _handle_db_error=_handle_db_error,
    )
    _loaded = True


def __getattr__(name):
    # PEP 562: only reached for names not already in module globals, i.e.
    # the lazy SQLAlchemy-backed objects above.
    if name in _LAZY_NAMES:
        _load_sync()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | _LAZY_NAMES | set(__all__))


# ---------------------------------------------------------------------------
# Configuration state (cheap checks that never import SQLAlchemy)
# ---------------------------------------------------------------------------


def is_db_configured():
    """True once ``init_db()`` has configured a sync engine.

    ``DBSessionMiddleware`` uses this to stay completely out of the way
    (no SQLAlchemy import, no commit/rollback/remove) for apps that do
    not use a database.
    """
    return _engine is not None


def is_async_db_configured():
    """True once ``init_async_db()`` has configured an async engine."""
    return _async_engine is not None


# ---------------------------------------------------------------------------
# Sync API
# ---------------------------------------------------------------------------


def init_db(database_url, echo=False, **engine_kwargs):
    """Initialise the sync database engine and session factory.

    Call once at application startup (``JsWebApp`` does this automatically
    when the config defines ``DATABASE_URL``; the CLI does too).

    Args:
        database_url: SQLAlchemy connection string, e.g.
            ``"sqlite:///app.db"``.
        echo: If True, the engine logs all statements.
        **engine_kwargs: Passed through to ``sqlalchemy.create_engine``
            (e.g. ``pool_size``, ``pool_pre_ping``, ``connect_args``).

    Returns:
        The created ``sqlalchemy.engine.Engine``.

    Raises:
        ImportError: If SQLAlchemy is not installed (install ``jsweb[db]``).
    """
    global _engine
    _load_sync()
    from sqlalchemy import create_engine

    _engine = create_engine(database_url, echo=echo, **engine_kwargs)
    globals()["Session"].configure(bind=_engine)
    globals()["Base"].metadata.bind = _engine
    return _engine


def get_engine():
    """Return the sync engine, or raise if ``init_db()`` was never called."""
    if _engine is None:
        raise RuntimeError("Database engine is not initialized. Call init_db() first.")
    return _engine


def dispose_db():
    """Remove the sync session and dispose the sync engine, if configured.

    After this call ``is_db_configured()`` is False again and
    ``DBSessionMiddleware`` disengages. Safe to call when no DB is set up.
    """
    global _engine
    if _engine is None:
        return
    try:
        globals()["db_session"].remove()
    finally:
        _engine.dispose()
        _engine = None


# ---------------------------------------------------------------------------
# Async API (SQLAlchemy 2 asyncio)
# ---------------------------------------------------------------------------

_ASYNC_DRIVER_HINTS = {
    "sqlite": "sqlite+aiosqlite:///...  (pip install aiosqlite)",
    "postgresql": "postgresql+asyncpg://...  (pip install asyncpg)",
    "mysql": "mysql+aiomysql://...  (pip install aiomysql)",
}


def init_async_db(
    database_url,
    echo=False,
    pool_size=None,
    max_overflow=None,
    pool_timeout=None,
    pool_recycle=None,
    pool_pre_ping=None,
    **engine_kwargs,
):
    """Initialise the async database engine and session factory.

    Call once at application startup. The URL must use an async driver,
    e.g. ``"sqlite+aiosqlite:///app.db"`` or
    ``"postgresql+asyncpg://user:pass@host/db"``.

    Args:
        database_url: SQLAlchemy async connection string.
        echo: If True, the engine logs all statements.
        pool_size, max_overflow, pool_timeout, pool_recycle, pool_pre_ping:
            Connection-pool options, forwarded to ``create_async_engine``
            only when set (so SQLite's default pool, which rejects some of
            them, is left alone unless you opt in).
        **engine_kwargs: Any other ``create_async_engine`` keyword
            (e.g. ``connect_args``).

    Returns:
        The created ``sqlalchemy.ext.asyncio.AsyncEngine``.

    Raises:
        ImportError: If SQLAlchemy is not installed (install ``jsweb[db]``),
            is older than 2.0, or the named async driver is missing.
        ValueError: If the URL has no async driver (``sqlite://`` instead
            of ``sqlite+aiosqlite://``).
    """
    global _async_engine, _async_session_factory
    sqlalchemy = _require_sqlalchemy()
    major = int(sqlalchemy.__version__.split(".")[0])
    if major < 2:
        raise ImportError(
            "JsWeb async database support requires SQLAlchemy >= 2.0 "
            f"(found {sqlalchemy.__version__}). "
            'Upgrade with: pip install "jsweb[db]"'
        )

    scheme = database_url.split("://", 1)[0] if "://" in database_url else ""
    dialect, _, driver = scheme.partition("+")
    if not driver:
        hint = _ASYNC_DRIVER_HINTS.get(dialect, f"{dialect}+<async-driver>://...")
        raise ValueError(
            f"init_async_db() needs an async driver in the URL, got "
            f"{scheme!r}. Use e.g. {hint}, or init_db() for a sync URL."
        )
    if driver == "aiosqlite":
        try:
            import aiosqlite  # noqa: F401
        except ImportError as exc:
            raise ImportError(
                "The sqlite+aiosqlite:// URL needs the aiosqlite driver: "
                "pip install aiosqlite"
            ) from exc

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from sqlalchemy.ext.asyncio import create_async_engine

    pool_options = {
        "pool_size": pool_size,
        "max_overflow": max_overflow,
        "pool_timeout": pool_timeout,
        "pool_recycle": pool_recycle,
        "pool_pre_ping": pool_pre_ping,
    }
    for key, value in pool_options.items():
        if value is not None:
            engine_kwargs.setdefault(key, value)

    if _async_engine is not None:
        logger.warning(
            "init_async_db() called again without dispose_async_db(); "
            "the previous async engine's pool is left undisposed."
        )
    _async_engine = create_async_engine(database_url, echo=echo, **engine_kwargs)
    _async_session_factory = async_sessionmaker(
        bind=_async_engine, class_=AsyncSession, expire_on_commit=False
    )
    return _async_engine


def get_async_engine():
    """Return the async engine, or raise if ``init_async_db()`` was never called."""
    if _async_engine is None:
        raise RuntimeError(
            "Async database engine is not initialized. "
            "Call init_async_db() first."
        )
    return _async_engine


@contextlib.asynccontextmanager
async def get_async_session(*, commit=True):
    """Yield an ``AsyncSession`` for use inside a handler.

    Commits on clean exit (unless ``commit=False``, for read-only
    handlers), rolls back if the block raises, and always closes the
    session -- mirroring ``DBSessionMiddleware`` for the sync API::

        async def handler(req):
            async with get_async_session() as session:
                session.add(User(name="Ada"))
            return JSONResponse({"ok": True})

    You may also ``await session.commit()`` yourself inside the block;
    the exit commit is then a no-op.
    """
    if _async_session_factory is None:
        raise RuntimeError(
            "Async database is not initialized. Call init_async_db() first "
            '(requires: pip install "jsweb[db]" plus an async driver '
            "such as aiosqlite)."
        )
    async with _async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        else:
            if commit:
                await session.commit()


async def dispose_async_db():
    """Dispose the async engine's connection pool and clear async state.

    Call on shutdown (and before re-calling ``init_async_db()``). Safe to
    call when no async DB is set up.
    """
    global _async_engine, _async_session_factory
    if _async_engine is None:
        return
    try:
        await _async_engine.dispose()
    finally:
        _async_engine = None
        _async_session_factory = None


__all__ = [
    # Sync
    "init_db",
    "get_engine",
    "dispose_db",
    "is_db_configured",
    "db_session",
    "ModelBase",
    "Base",
    "DatabaseError",
    # Async
    "init_async_db",
    "get_async_engine",
    "get_async_session",
    "dispose_async_db",
    "is_async_db_configured",
    "AsyncModelBase",
    # Column types / helpers (lazy, require jsweb[db])
    "Integer",
    "String",
    "Float",
    "Boolean",
    "DateTime",
    "Text",
    "Column",
    "ForeignKey",
    "relationship",
    "UniqueConstraint",
]
