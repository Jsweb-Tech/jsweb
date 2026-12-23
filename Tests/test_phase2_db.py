"""Phase 2 tests: optional DB (jsweb[db] extra) + async SQLAlchemy helpers.

The no-DB tests must pass even without SQLAlchemy installed; the DB tests
skip when sqlalchemy/aiosqlite are missing.
"""

import asyncio
import contextlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def _clean_db_state():
    """Isolate tests from the module-global sync/async engine state."""
    from jsweb import database

    database.dispose_db()
    with contextlib.suppress(Exception):
        asyncio.run(database.dispose_async_db())
    yield
    database.dispose_db()
    with contextlib.suppress(Exception):
        asyncio.run(database.dispose_async_db())


def _call_app(app, path="/hello", method="GET"):
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": [(b"host", b"test")],
        "client": ("test", 1234),
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def _make_app(config=None):
    from jsweb.app import JsWebApp
    from jsweb.response import JSONResponse

    if config is None:

        class Config:
            pass

        config = Config()

    app = JsWebApp(config)

    @app.route("/hello")
    async def hello(req):
        return JSONResponse({"msg": "hello"})

    return app


_models = {}


def _sync_model():
    if "sync" not in _models:
        from jsweb.database import Column, Integer, ModelBase, String

        class Phase2Item(ModelBase):
            __tablename__ = "phase2_items"

            id = Column(Integer, primary_key=True)
            name = Column(String(50))

        _models["sync"] = Phase2Item
    return _models["sync"]


def _async_model():
    if "async" not in _models:
        from jsweb.database import AsyncModelBase, Column, Integer, String

        class Phase2AsyncItem(AsyncModelBase):
            __tablename__ = "phase2_async_items"

            id = Column(Integer, primary_key=True)
            name = Column(String(50))

        _models["async"] = Phase2AsyncItem
    return _models["async"]


# ---------------------------------------------------------------------------
# No-DB behaviour
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_no_db_app_request_does_not_touch_db(monkeypatch):
    """Without init_db(), DBSessionMiddleware must not commit/rollback/remove."""
    from jsweb import database

    assert not database.is_db_configured()
    spy = MagicMock(name="db_session_spy")
    # If the middleware (incorrectly) engaged, it would use this object.
    monkeypatch.setattr(database, "db_session", spy, raising=False)

    sent = _call_app(_make_app())

    assert sent[0]["status"] == 200
    spy.commit.assert_not_called()
    spy.rollback.assert_not_called()
    spy.remove.assert_not_called()
    assert not database.is_db_configured()


@pytest.mark.unit
def test_import_and_serve_without_sqlalchemy_and_clear_db_error():
    """Simulate a core-only install (no sqlalchemy/alembic) in a subprocess.

    `import jsweb`, a minimal app + JSON route, the CLI and the admin
    package must all work; touching the DB must raise an ImportError
    telling the user to install jsweb[db].
    """
    script = textwrap.dedent(
        """
        import asyncio
        import sys


        class Blocker:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in ("sqlalchemy", "alembic"):
                    raise ModuleNotFoundError(f"No module named {name!r}")
                return None


        sys.meta_path.insert(0, Blocker())
        for mod in [m for m in sys.modules if m.split(".")[0] in ("sqlalchemy", "alembic")]:
            del sys.modules[mod]

        import jsweb
        import jsweb.admin
        import jsweb.cli
        import jsweb.database as database
        from jsweb import JsWebApp
        from jsweb.response import JSONResponse


        class Config:
            SECRET_KEY = "test"


        app = JsWebApp(Config())


        @app.route("/hello")
        async def hello(req):
            return JSONResponse({"msg": "hello"})


        async def call():
            scope = {
                "type": "http", "method": "GET", "path": "/hello",
                "query_string": b"", "headers": [(b"host", b"test")],
                "client": ("test", 1234),
            }
            sent = []

            async def receive():
                return {"type": "http.request", "body": b""}

            async def send(message):
                sent.append(message)

            await app(scope, receive, send)
            return sent


        sent = asyncio.run(call())
        assert sent[0]["status"] == 200, sent
        assert "sqlalchemy" not in sys.modules
        assert "alembic" not in sys.modules
        print("SERVE_OK")

        for label, fn in [
            ("ModelBase", lambda: database.ModelBase),
            ("init_db", lambda: database.init_db("sqlite:///:memory:")),
            ("init_async_db",
             lambda: database.init_async_db("sqlite+aiosqlite:///:memory:")),
            ("cli_alembic", lambda: jsweb.cli._alembic()),
        ]:
            try:
                fn()
            except ImportError as e:
                assert "jsweb[db]" in str(e), (label, e)
                print(f"CLEAR_ERROR_OK {label}")
            else:
                raise AssertionError(f"{label} did not raise")
        """
    )
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SERVE_OK" in result.stdout
    assert result.stdout.count("CLEAR_ERROR_OK") == 4


@pytest.mark.unit
def test_pyproject_db_is_optional_extra():
    tomllib = pytest.importorskip("tomllib")
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    core = " ".join(data["project"]["dependencies"]).lower()
    assert "sqlalchemy" not in core
    assert "alembic" not in core
    db_extra = " ".join(data["project"]["optional-dependencies"]["db"]).lower()
    assert "sqlalchemy" in db_extra
    assert "alembic" in db_extra


# ---------------------------------------------------------------------------
# Sync DB (behaviour preserved when configured)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_db_session_middleware_commits_when_db_configured(tmp_path):
    pytest.importorskip("sqlalchemy")
    from jsweb import database
    from jsweb.response import JSONResponse

    Item = _sync_model()
    database.init_db(f"sqlite:///{tmp_path / 'sync.db'}")
    Item.__table__.create(bind=database.get_engine(), checkfirst=True)
    assert database.is_db_configured()

    app = _make_app()

    @app.route("/make")
    async def make(req):
        Item.create(name="made-in-handler")  # save() adds; middleware commits
        return JSONResponse({"ok": True})

    sent = _call_app(app, "/make")
    assert sent[0]["status"] == 200

    names = [row.name for row in database.db_session.query(Item).all()]
    assert names == ["made-in-handler"]


@pytest.mark.unit
def test_db_session_middleware_rolls_back_on_error_status(tmp_path):
    pytest.importorskip("sqlalchemy")
    from jsweb import database
    from jsweb.response import JSONResponse

    Item = _sync_model()
    database.init_db(f"sqlite:///{tmp_path / 'sync.db'}")
    Item.__table__.create(bind=database.get_engine(), checkfirst=True)

    app = _make_app()

    @app.route("/fail")
    async def fail(req):
        Item.create(name="should-rollback")
        return JSONResponse({"error": "nope"}, status_code=500)

    sent = _call_app(app, "/fail")
    assert sent[0]["status"] == 500
    assert database.db_session.query(Item).all() == []


@pytest.mark.unit
def test_app_config_database_url_initialises_sync_db(tmp_path):
    pytest.importorskip("sqlalchemy")
    from jsweb import database

    class Config:
        DATABASE_URL = f"sqlite:///{tmp_path / 'from-config.db'}"

    assert not database.is_db_configured()
    _make_app(Config())
    assert database.is_db_configured()


# ---------------------------------------------------------------------------
# Async DB
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_async_session_crud_with_aiosqlite(tmp_path):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("aiosqlite")
    from sqlalchemy import select

    from jsweb import database

    Item = _async_model()

    async def scenario():
        engine = database.init_async_db(
            f"sqlite+aiosqlite:///{tmp_path / 'async.db'}"
        )
        assert database.is_async_db_configured()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Item.__table__.create(
                        sync_conn, checkfirst=True
                    )
                )

            # Create (commit happens on clean exit of get_async_session)
            async with database.get_async_session() as session:
                item = await Item.create(session, name="async-one")
                item_id = item.id
            assert item_id is not None

            # Read + update
            async with database.get_async_session() as session:
                rows = (await session.execute(select(Item))).scalars().all()
                assert [r.name for r in rows] == ["async-one"]
                rows[0].name = "async-updated"

            async with database.get_async_session() as session:
                row = await session.get(Item, item_id)
                assert row.name == "async-updated"
                assert row.to_dict()["name"] == "async-updated"
                # Delete
                await row.delete(session)

            async with database.get_async_session() as session:
                assert (await session.execute(select(Item))).scalars().all() == []

            # Rollback on exception inside the block
            with pytest.raises(ValueError):
                async with database.get_async_session() as session:
                    session.add(Item(name="ghost"))
                    await session.flush()
                    raise ValueError("boom")

            async with database.get_async_session() as session:
                assert (await session.execute(select(Item))).scalars().all() == []
        finally:
            await database.dispose_async_db()
        assert not database.is_async_db_configured()

    asyncio.run(scenario())


@pytest.mark.unit
def test_async_session_before_init_raises():
    from jsweb import database

    async def scenario():
        with pytest.raises(RuntimeError, match="init_async_db"):
            async with database.get_async_session():
                pass

    asyncio.run(scenario())


@pytest.mark.unit
def test_init_async_db_rejects_sync_url():
    pytest.importorskip("sqlalchemy")
    from jsweb import database

    with pytest.raises(ValueError, match="aiosqlite"):
        database.init_async_db("sqlite:///app.db")
    assert not database.is_async_db_configured()


@pytest.mark.unit
def test_app_config_async_database_url_initialises_async_db(tmp_path):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("aiosqlite")
    from jsweb import database

    class Config:
        DATABASE_URL = f"sqlite+aiosqlite:///{tmp_path / 'async-config.db'}"

    assert not database.is_async_db_configured()
    _make_app(Config())
    assert database.is_async_db_configured()
    assert not database.is_db_configured()  # sync middleware stays disengaged
