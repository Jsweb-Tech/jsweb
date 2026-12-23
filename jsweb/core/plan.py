"""Precompiled handler plans: signature analysis happens ONCE, at route
registration.  Per request the dispatcher only walks a flat tuple of
extractor records and calls cached validators — no ``inspect``, no
``get_type_hints``, no model construction.

Fast path: a legacy handler ``async def h(req, uid)`` (request + unannotated
path params only) compiles to a plan flagged ``is_fast`` and is invoked
exactly as before, ``handler(req, **path_params)``, so plain routes keep
their full speed.  Typed/DI routes pay only for the extractors they use.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json as _json
import types
import typing

from .params import Body, Cookie, Depends, Header, Path, Query, RequestValidationError
from .request import Request

__all__ = ["HandlerPlan", "compile_plan", "compile_dependency"]

_MISSING = inspect.Parameter.empty
_MARKERS = (Query, Header, Cookie, Path, Body)

# ---------------------------------------------------------------------------
# Cached validators.  Pydantic TypeAdapters are expensive to build, so each
# distinct annotation gets exactly one, shared by every route that uses it.
# ---------------------------------------------------------------------------
_adapter_cache: dict = {}


def _adapter(annotation):
    try:
        adapter = _adapter_cache.get(annotation)
    except TypeError:  # unhashable annotation
        adapter = None
    if adapter is None:
        from pydantic import TypeAdapter

        adapter = TypeAdapter(annotation)
        try:
            _adapter_cache[annotation] = adapter
        except TypeError:
            pass
    return adapter


def _is_model(annotation) -> bool:
    try:
        from pydantic import BaseModel

        return isinstance(annotation, type) and issubclass(annotation, BaseModel)
    except Exception:
        return False


def _is_dataclass(annotation) -> bool:
    return isinstance(annotation, type) and dataclasses.is_dataclass(annotation)


# Plain scalar converters: faster than a TypeAdapter round-trip and exact
# for the overwhelmingly common query/path types.
def _to_bool(value):
    if isinstance(value, bool):
        return value
    low = value.lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    raise ValueError("value is not a valid boolean")


_SCALARS = {int: int, float: float, str: str, bool: _to_bool}


def _unwrap_annotated(annotation):
    """Return (base_annotation, metadata_tuple)."""
    if typing.get_origin(annotation) is not None and hasattr(
        annotation, "__metadata__"
    ):
        args = typing.get_args(annotation)
        return args[0], args[1:]
    # Python 3.10 wraps a None default as Optional[Annotated[...]], so the
    # marker hides one level down; unwrap that too (keeping Optional so
    # validation still accepts None).
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = typing.get_args(annotation)
        non_none = [a for a in args if a is not type(None)]  # noqa: E721
        if len(non_none) == 1 and hasattr(non_none[0], "__metadata__"):
            inner, metadata = _unwrap_annotated(non_none[0])
            return inner | None, metadata
    return annotation, ()


def _is_list_type(annotation) -> bool:
    if typing.get_origin(annotation) in (list, set, frozenset, tuple):
        return True
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return any(_is_list_type(a) for a in typing.get_args(annotation))
    return False


class _Extractor:
    __slots__ = (
        "name",
        "source",
        "key",
        "annotation",
        "converter",
        "adapter",
        "required",
        "default",
        "is_list",
        "is_model",
        "marker",
    )

    def __init__(self, name, source, key, annotation, required, default, marker=None):
        self.name = name
        self.source = source  # path|query|header|cookie|body|request
        self.key = key  # lookup key (alias / header name)
        self.annotation = annotation
        self.required = required
        self.default = default
        self.marker = marker
        self.is_list = _is_list_type(annotation)
        self.is_model = _is_model(annotation) or _is_dataclass(annotation)
        self.converter = _SCALARS.get(annotation)
        self.adapter = None
        if self.converter is None and annotation is not None:
            # Build the validator now (registration), never per request.
            self.adapter = _adapter(annotation)

    def convert(self, raw):
        if self.converter is not None:
            return self.converter(raw)
        return self.adapter.validate_python(raw)


class _Dependency:
    __slots__ = (
        "name",
        "callable",
        "plan",
        "use_cache",
        "is_async_gen",
        "is_gen",
        "is_async",
        "annotation",
    )

    def __init__(self, name, dependency, use_cache, path_names, annotation=None):
        self.name = name
        self.callable = dependency
        self.use_cache = use_cache
        self.annotation = annotation
        self.is_async_gen = inspect.isasyncgenfunction(dependency)
        self.is_gen = inspect.isgeneratorfunction(dependency)
        # noqa B004: need the unbound type.__call__ for iscoroutinefunction,
        # callable() cannot answer that.
        self.is_async = inspect.iscoroutinefunction(
            dependency
        ) or inspect.iscoroutinefunction(
            getattr(type(dependency), "__call__", None)  # noqa: B004
        )
        self.plan = _compile_callable(dependency, path_names, is_dependency=True)


_dep_plan_cache: dict = {}


def compile_dependency(dependency, path_names=frozenset()):
    """Compile (and cache) a dependency callable's plan."""
    key = (dependency, frozenset(path_names))
    dep = _dep_plan_cache.get(key)
    if dep is None:
        dep = _Dependency("", dependency, True, path_names)
        _dep_plan_cache[key] = dep
    return dep


class HandlerPlan:
    __slots__ = (
        "handler",
        "is_async",
        "is_fast",
        "wants_request",
        "extractors",
        "dependencies",
        "has_body",
        "openapi_params",
        "openapi_body",
        "return_annotation",
        "has_kwargs",
    )

    def __init__(self, handler):
        self.handler = handler
        self.is_async = inspect.iscoroutinefunction(
            handler
        ) or inspect.iscoroutinefunction(
            getattr(type(handler), "__call__", None)  # noqa: B004
        )
        self.is_fast = False
        self.wants_request = False
        self.extractors = ()
        self.dependencies = ()
        self.has_body = False
        self.openapi_params = []
        self.openapi_body = None
        self.return_annotation = None
        self.has_kwargs = False


def _type_hints(func):
    try:
        return typing.get_type_hints(func, include_extras=True)
    except Exception:
        pass
    # Callable instances (e.g. security schemes): hints live on __call__.
    call = getattr(type(func), "__call__", None)  # noqa: B004
    if call is not None:
        try:
            return typing.get_type_hints(call, include_extras=True)
        except Exception:
            pass
    return getattr(func, "__annotations__", {}) or {}


def _compile_callable(func, path_names, is_dependency=False):
    """Analyse one callable signature into extractors + dependencies."""
    plan = HandlerPlan(func)
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        plan.is_fast = True
        plan.wants_request = True
        return plan
    hints = _type_hints(func)
    plan.return_annotation = hints.get("return")

    params = [
        p
        for p in sig.parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    ]
    has_kwargs = any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values())

    extractors = []
    dependencies = []
    legacy = not is_dependency
    for index, param in enumerate(params):
        name = param.name
        annotation = hints.get(name, param.annotation)
        if annotation is _MISSING:
            annotation = None
        base, metadata = _unwrap_annotated(annotation) if annotation else (None, ())
        marker = None
        depends = None
        for meta in metadata:
            if isinstance(meta, Depends):
                depends = meta
            elif isinstance(meta, _MARKERS):
                marker = meta
        default = param.default

        if isinstance(default, Depends):
            depends = default
            default = _MISSING
        elif isinstance(default, _MARKERS):
            marker = default
            default = marker.default if marker.default is not ... else _MISSING

        # BackgroundTasks / WebSocket injection by annotation or name.
        base_name = getattr(base, "__name__", None)
        if base_name == "BackgroundTasks" or name == "background_tasks":
            legacy = False
            extractors.append(_Extractor(name, "background", name, None, True, None))
            continue
        if (
            base_name == "WebSocket"
            or name in ("websocket", "ws")
            and base_name in (None, "WebSocket")
        ):
            legacy = False
            extractors.append(_Extractor(name, "websocket", name, None, True, None))
            continue

        # Request injection: first param named req/request, or annotated.
        if base is Request or (
            index == 0 and name in ("req", "request") and base is None
        ):
            plan.wants_request = True
            extractors.append(_Extractor(name, "request", name, None, True, None))
            continue

        if depends is not None:
            legacy = False
            dependencies.append(
                _Dependency(
                    name,
                    depends.dependency,
                    depends.use_cache,
                    path_names,
                    annotation=base,
                )
            )
            continue

        if annotation is not None or marker is not None:
            legacy = False

        # Decide source.
        if marker is not None:
            source = marker.location
        elif name in path_names:
            source = "path"
        elif base is not None and (
            _is_model(base)
            or _is_dataclass(base)
            or typing.get_origin(base) in (dict, list)
            or base in (dict, list)
        ):
            source = "body"
        else:
            source = "query"

        if source == "path" and name not in path_names and not is_dependency:
            # Path() marker for a name not in the URL: treat as query.
            source = "query"

        key = name
        if marker is not None and marker.alias:
            key = marker.alias
        elif source == "header":
            key = name.replace("_", "-").lower()

        required = default is _MISSING
        if source == "path":
            required = True
        extractors.append(
            _Extractor(
                name, source, key, base, required, None if required else default, marker
            )
        )

    if has_kwargs:
        legacy = False
        plan.has_kwargs = True  # type: ignore[attr-defined]
    else:
        plan.has_kwargs = False  # type: ignore[attr-defined]

    plan.extractors = tuple(extractors)
    plan.dependencies = tuple(dependencies)
    plan.has_body = any(e.source == "body" for e in extractors) or any(
        d.plan.has_body for d in dependencies
    )

    # Legacy fast path: (req, *unannotated path params) and nothing else.
    if (
        legacy
        and plan.wants_request
        and not dependencies
        and all(e.source in ("request", "path") for e in extractors)
    ):
        plan.is_fast = True

    _build_openapi(plan)
    return plan


def _schema_for(annotation):
    if annotation is None:
        return {"type": "string"}
    try:
        return _adapter(annotation).json_schema()
    except Exception:
        return {"type": "string"}


def _build_openapi(plan):
    params = []
    for ext in plan.extractors:
        if ext.source in ("request", "background", "websocket"):
            continue
        if ext.source == "body":
            plan.openapi_body = {
                "required": ext.required,
                "content": {
                    "application/json": {"schema": _schema_for(ext.annotation)}
                },
            }
            continue
        entry = {
            "name": ext.key,
            "in": ext.source,
            "required": ext.required,
            "schema": _schema_for(ext.annotation),
        }
        if ext.marker is not None and ext.marker.description:
            entry["description"] = ext.marker.description
        params.append(entry)
    for dep in plan.dependencies:
        params.extend(dep.plan.openapi_params)
        if plan.openapi_body is None and dep.plan.openapi_body is not None:
            plan.openapi_body = dep.plan.openapi_body
    plan.openapi_params = params


def compile_plan(handler, path_names=()):
    return _compile_callable(handler, frozenset(path_names))


# ---------------------------------------------------------------------------
# Runtime execution
# ---------------------------------------------------------------------------


async def _resolve_dependency(dep, req, path_params, cache, cleanups, errors):
    original = dep.callable
    overrides = getattr(req.app, "dependency_overrides", None) if req.app else None
    target = dep
    if overrides and original in overrides:
        replacement = overrides[original]
        if replacement is not original:
            target = compile_dependency(replacement, frozenset(path_params))
            target = _Dependency(
                dep.name, replacement, dep.use_cache, frozenset(path_params)
            )
            target.plan = compile_dependency(replacement, frozenset(path_params)).plan
            target.is_async_gen = inspect.isasyncgenfunction(replacement)
            target.is_gen = inspect.isgeneratorfunction(replacement)
            target.is_async = inspect.iscoroutinefunction(replacement)

    cache_key = original
    if dep.use_cache and cache_key in cache:
        return cache[cache_key]

    kwargs = await _build_kwargs(target.plan, req, path_params, cache, cleanups, errors)
    if errors:
        return None

    func = target.callable
    if target.is_async_gen:
        agen = func(**kwargs)
        value = await agen.__anext__()
        cleanups.append(agen)
    elif target.is_gen:
        gen = func(**kwargs)
        value = next(gen)
        cleanups.append(gen)
    elif target.is_async:
        value = await func(**kwargs)
    elif getattr(func, "_jsweb_inline", False) or getattr(
        type(func), "_jsweb_inline", False
    ):
        # Cheap non-blocking callables (security schemes) run inline:
        # a threadpool hop per request would cost more than the work.
        value = func(**kwargs)
    else:
        # Sync dependencies run in the threadpool, never blocking the loop.
        loop = asyncio.get_running_loop()
        value = await loop.run_in_executor(None, lambda: func(**kwargs))

    if dep.use_cache:
        cache[cache_key] = value
    return value


async def _build_kwargs(plan, req, path_params, cache, cleanups, errors):
    kwargs = {}
    body_bytes = None
    body_parsed = _MISSING

    for ext in plan.extractors:
        source = ext.source
        if source in ("request", "websocket"):
            kwargs[ext.name] = req
            continue
        if source == "background":
            scope = getattr(req, "scope", {}) or {}
            tasks = scope.get("jsweb.background_tasks")
            if tasks is None:
                from ..realtime.background import BackgroundTasks

                tasks = BackgroundTasks()
                scope["jsweb.background_tasks"] = tasks
            kwargs[ext.name] = tasks
            continue
        if source == "path":
            raw = path_params.get(ext.name, _MISSING)
        elif source == "query":
            multi = req.query_multi
            values = multi.get(ext.key)
            if values is None:
                raw = _MISSING
            elif ext.is_list:
                raw = values
            else:
                raw = values[0]
        elif source == "header":
            raw = req.headers.get(ext.key, _MISSING)
        elif source == "cookie":
            raw = req.cookies.get(ext.key, _MISSING)
        else:  # body
            if body_bytes is None:
                body_bytes = await req.body()
            if not body_bytes:
                raw = _MISSING
            elif ext.is_model and ext.adapter is not None:
                try:
                    kwargs[ext.name] = ext.adapter.validate_json(body_bytes)
                except Exception as exc:
                    errors.extend(_pydantic_errors(exc, ("body",)))
                continue
            else:
                if body_parsed is _MISSING:
                    try:
                        body_parsed = _json.loads(body_bytes)
                    except Exception:
                        errors.append(
                            {
                                "loc": ["body"],
                                "msg": "Invalid JSON",
                                "type": "json_invalid",
                            }
                        )
                        body_parsed = None
                raw = body_parsed
                if isinstance(raw, dict) and ext.name in raw and ext.marker is not None:
                    raw = raw[ext.name]

        if raw is _MISSING:
            if ext.required:
                errors.append(
                    {
                        "loc": [source, ext.key],
                        "msg": "Field required",
                        "type": "missing",
                    }
                )
            else:
                kwargs[ext.name] = ext.default
            continue

        if ext.annotation is None:
            kwargs[ext.name] = raw
            continue
        try:
            kwargs[ext.name] = ext.convert(raw)
        except Exception as exc:
            errors.extend(_convert_errors(exc, source, ext.key))

    for dep in plan.dependencies:
        value = await _resolve_dependency(
            dep, req, path_params, cache, cleanups, errors
        )
        if not errors:
            kwargs[dep.name] = value

    if getattr(plan, "has_kwargs", False):
        for key, value in path_params.items():
            kwargs.setdefault(key, value)
    return kwargs


def _pydantic_errors(exc, prefix):
    errors_fn = getattr(exc, "errors", None)
    if callable(errors_fn):
        out = []
        for err in errors_fn():
            out.append(
                {
                    "loc": list(prefix) + [str(p) for p in err.get("loc", ())],
                    "msg": err.get("msg", "validation error"),
                    "type": err.get("type", "value_error"),
                }
            )
        return out
    return [{"loc": list(prefix), "msg": str(exc), "type": "value_error"}]


def _convert_errors(exc, source, key):
    if hasattr(exc, "errors"):
        return _pydantic_errors(exc, (source,))
    return [
        {
            "loc": [source, key],
            "msg": str(exc) or "validation error",
            "type": "value_error",
        }
    ]


async def run_plan(plan, req, path_params):
    """Execute a compiled plan; returns the handler's raw return value."""
    if plan.is_fast:
        if plan.is_async:
            return await plan.handler(req, **path_params)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: plan.handler(req, **path_params)
        )

    cache: dict = {}
    cleanups: list = []
    errors: list = []
    try:
        kwargs = await _build_kwargs(plan, req, path_params, cache, cleanups, errors)
        if errors:
            raise RequestValidationError(errors)
        if plan.is_async:
            return await plan.handler(**kwargs)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: plan.handler(**kwargs))
    finally:
        # Yield-dependency teardown, reverse order, always runs.
        for gen in reversed(cleanups):
            try:
                if inspect.isasyncgen(gen):
                    try:
                        await gen.__anext__()
                    except StopAsyncIteration:
                        pass
                else:
                    try:
                        next(gen)
                    except StopIteration:
                        pass
            except Exception:
                pass
