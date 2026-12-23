"""Background tasks: run work after the response has been sent.

FastAPI/Starlette-style usage (once ``app.py``/``plan.py`` inject it)::

    @app.post("/signup", csrf_exempt=True)
    async def signup(background_tasks: BackgroundTasks):
        background_tasks.add_task(send_welcome_email, user.email)
        return {"ok": True}          # response is sent first

Until that injection is wired, a handler can build one manually and
attach it to a streaming/file/SSE response (``StreamingResponse(...,
background=tasks)`` runs it after the last chunk), or simply
``await tasks.run()`` itself.

Semantics: tasks run sequentially, in the order added.  Async callables
are awaited; sync callables run in the threadpool so they never block
the event loop.  A task that raises is logged (``jsweb.background``)
and the remaining tasks still run -- a background failure never turns
into a failed response.
"""

from __future__ import annotations

import asyncio
import inspect
import logging

__all__ = ["BackgroundTask", "BackgroundTasks"]

logger = logging.getLogger(__name__)


class BackgroundTask:
    """One deferred call: ``BackgroundTask(func, *args, **kwargs)``."""

    __slots__ = ("func", "args", "kwargs")

    def __init__(self, func, *args, **kwargs):
        if not callable(func):
            raise TypeError("BackgroundTask func must be callable")
        self.func = func
        self.args = args
        self.kwargs = kwargs

    async def run(self) -> None:
        if inspect.iscoroutinefunction(self.func):
            await self.func(*self.args, **self.kwargs)
            return
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, lambda: self.func(*self.args, **self.kwargs)
        )
        # Callable instances with async __call__ are not recognised by
        # iscoroutinefunction; if the threadpool call produced a
        # coroutine, await it here rather than dropping it.
        if inspect.isawaitable(result):
            await result

    __call__ = run

    def __repr__(self):  # pragma: no cover - debugging aid
        name = getattr(self.func, "__name__", repr(self.func))
        return f"BackgroundTask({name})"


class BackgroundTasks:
    """An ordered collection of :class:`BackgroundTask`."""

    def __init__(self, tasks=None):
        self.tasks = list(tasks or [])

    def add_task(self, func, *args, **kwargs) -> None:
        """Schedule ``func(*args, **kwargs)`` to run after the response."""
        self.tasks.append(BackgroundTask(func, *args, **kwargs))

    async def run(self) -> None:
        """Run every task in order; log and swallow per-task failures."""
        for task in self.tasks:
            try:
                await task.run()
            except Exception:
                logger.exception(
                    "Background task %r failed",
                    getattr(task.func, "__name__", task.func),
                )

    __call__ = run

    def __len__(self):
        return len(self.tasks)

    def __iter__(self):
        return iter(self.tasks)

    def __bool__(self):
        return bool(self.tasks)

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"BackgroundTasks({self.tasks!r})"

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type, handler):
        # Lets plan.py build a TypeAdapter for a
        # `background_tasks: BackgroundTasks` handler parameter without
        # crashing; the plan must still special-case injection.
        from pydantic_core import core_schema

        return core_schema.any_schema()
