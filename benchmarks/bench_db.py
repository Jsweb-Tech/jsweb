"""In-process DB concurrency benchmark: sync-blocking vs async sessions.

    python benchmarks/bench_db.py [--requests 500] [--concurrency 50] [--rounds 3]

Methodology / honesty notes
---------------------------
* No HTTP server: each "request" is a coroutine doing one point SELECT
  (``WHERE id = ?``) against a temp-file SQLite database (WAL mode,
  1,000 rows), driven with ``asyncio.gather`` + a semaphore. Numbers are
  therefore bounded by SQLite + driver, not by JsWeb routing.
* ``sync-blocking`` runs the SQLAlchemy sync session directly in the
  event-loop thread -- exactly what a handler using ``ModelBase`` /
  ``db_session`` does today. It blocks the loop for every query, so
  concurrency cannot overlap anything. (A fresh ``Session()`` per request
  is used instead of the thread-local ``db_session`` scoped session,
  which all asyncio tasks on one thread would otherwise share.)
* ``sync-threadpool`` runs the same sync query via ``run_in_executor``
  (20 threads) -- the usual workaround for sync ORM in an async app.
* ``async`` uses ``jsweb.database.get_async_session()`` (aiosqlite),
  including its commit-on-clean-exit.
* SQLite is a local, single-writer database with very low latency, so it
  understates the async advantage you would see against a network
  database (PostgreSQL/MySQL), where each query waits on the network.
  The second scenario therefore *simulates* 5 ms of DB/network latency
  (``time.sleep`` vs ``asyncio.sleep``) to show the event-loop-blocking
  effect in isolation. That scenario measures no real database at all;
  treat it as an illustration of the concurrency model, not a DB result.
* Requires the db extra + aiosqlite: pip install "jsweb[db]" aiosqlite
"""

from __future__ import annotations

import argparse
import contextlib
import asyncio
import os
import statistics
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select, text

from jsweb import database
from jsweb.database import Column, Integer, ModelBase, String


class BenchItem(ModelBase):
    __tablename__ = "bench_items"

    id = Column(Integer, primary_key=True)
    name = Column(String(50))


ROWS = 1000
SIMULATED_LATENCY_S = 0.005


def _sync_query(i):
    session = database.Session()
    try:
        return session.execute(
            select(BenchItem.name).where(BenchItem.id == (i % ROWS) + 1)
        ).scalar_one()
    finally:
        session.close()


async def _async_query(i):
    async with database.get_async_session() as session:
        result = await session.execute(
            select(BenchItem.name).where(BenchItem.id == (i % ROWS) + 1)
        )
        return result.scalar_one()


async def _run_concurrent(fn, requests, concurrency):
    semaphore = asyncio.Semaphore(concurrency)

    async def one(i):
        async with semaphore:
            return await fn(i)

    start = time.perf_counter()
    await asyncio.gather(*(one(i) for i in range(requests)))
    return time.perf_counter() - start


async def _bench(fn, requests, concurrency, rounds):
    await _run_concurrent(fn, min(requests, 50), concurrency)  # warm up
    times = [
        await _run_concurrent(fn, requests, concurrency) for _ in range(rounds)
    ]
    return requests / statistics.median(times)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=500)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()

    fd, path = tempfile.mkstemp(suffix="-bench.db")
    os.close(fd)
    executor = ThreadPoolExecutor(max_workers=20)
    try:
        sync_engine = database.init_db(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False},
            pool_size=20,
            max_overflow=20,
        )
        with sync_engine.begin() as conn:
            conn.execute(text("PRAGMA journal_mode=WAL"))
            conn.execute(text("PRAGMA synchronous=NORMAL"))
        BenchItem.__table__.create(bind=sync_engine, checkfirst=True)
        with sync_engine.begin() as conn:
            conn.execute(
                BenchItem.__table__.insert(),
                [{"id": i + 1, "name": f"item-{i + 1}"} for i in range(ROWS)],
            )
        database.init_async_db(
            f"sqlite+aiosqlite:///{path}", pool_size=20, max_overflow=20
        )

        loop = asyncio.get_running_loop()

        async def sync_blocking(i):
            return _sync_query(i)  # blocks the event loop, like ModelBase today

        async def sync_threadpool(i):
            return await loop.run_in_executor(executor, _sync_query, i)

        print(
            f"SQLite point SELECT, {args.requests} requests, "
            f"concurrency={args.concurrency}, median of {args.rounds} rounds"
        )
        for name, fn in [
            ("sync-blocking (in event loop)", sync_blocking),
            ("sync-threadpool (20 threads)  ", sync_threadpool),
            ("async (aiosqlite)             ", _async_query),
        ]:
            rps = await _bench(fn, args.requests, args.concurrency, args.rounds)
            print(f"  {name}: {rps:,.0f} req/s")

        async def sim_sync_blocking(i):
            time.sleep(SIMULATED_LATENCY_S)

        async def sim_sync_threadpool(i):
            await loop.run_in_executor(
                executor, time.sleep, SIMULATED_LATENCY_S
            )

        async def sim_async(i):
            await asyncio.sleep(SIMULATED_LATENCY_S)

        print(
            f"Simulated {SIMULATED_LATENCY_S * 1000:.0f} ms DB/network latency "
            f"(no real DB; illustrates loop blocking), "
            f"{args.requests} requests, concurrency={args.concurrency}"
        )
        for name, fn in [
            ("sync-blocking (in event loop)", sim_sync_blocking),
            ("sync-threadpool (20 threads)  ", sim_sync_threadpool),
            ("async                         ", sim_async),
        ]:
            rps = await _bench(fn, args.requests, args.concurrency, args.rounds)
            print(f"  {name}: {rps:,.0f} req/s")
    finally:
        await database.dispose_async_db()
        database.dispose_db()
        executor.shutdown(wait=True)
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path + suffix)


if __name__ == "__main__":
    asyncio.run(main())
