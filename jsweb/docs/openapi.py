"""Signature-driven OpenAPI generation from compiled handler plans.

Unlike the legacy registry path, this reads the plan compiled at route
registration, so typed params, body models, response models, tags and
status codes appear correctly — for *every* method on a route.
"""

from __future__ import annotations

import re


def _openapi_path(path: str) -> str:
    return re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", path)


def _schema(annotation):
    if annotation is None:
        return {"type": "string"}
    from ..plan import _adapter

    try:
        return _adapter(annotation).json_schema()
    except Exception:
        return {"type": "string"}


def build_openapi(app, title=None, version=None, description=""):
    paths = {}
    components = {"schemas": {}}

    def collect(schema):
        """Hoist $defs into components and rewrite refs."""
        if isinstance(schema, dict):
            defs = schema.pop("$defs", None)
            if defs:
                for name, sub in defs.items():
                    components["schemas"].setdefault(name, collect(sub))
            return {k: collect(v) for k, v in schema.items()}
        if isinstance(schema, list):
            return [collect(v) for v in schema]
        if isinstance(schema, str) and schema.startswith("#/$defs/"):
            return "#/components/schemas/" + schema.rsplit("/", 1)[-1]
        return schema

    for route in app.router.endpoints.values():
        if not route.include_in_schema:
            continue
        plan = route.plan
        operation = {}
        summary = route.summary
        if summary is None and route.handler.__doc__:
            summary = route.handler.__doc__.strip().split("\n")[0]
        if summary:
            operation["summary"] = summary
        if route.description:
            operation["description"] = route.description
        elif route.handler.__doc__:
            operation["description"] = route.handler.__doc__.strip()
        if route.tags:
            operation["tags"] = route.tags
        operation["operationId"] = route.endpoint
        if route.deprecated:
            operation["deprecated"] = True
        if plan.openapi_params:
            operation["parameters"] = [
                {**p, "schema": collect(dict(p["schema"]))}
                for p in plan.openapi_params
            ]
        if plan.openapi_body is not None:
            body = dict(plan.openapi_body)
            content = {}
            for ctype, spec in body["content"].items():
                content[ctype] = {"schema": collect(dict(spec["schema"]))}
            body["content"] = content
            operation["requestBody"] = body

        responses = {}
        resp_schema = None
        if route.response_model is not None:
            resp_schema = collect(_schema(route.response_model))
        elif plan.return_annotation is not None:
            ann = plan.return_annotation
            if ann not in (str, bytes) and not (
                isinstance(ann, type) and ann.__name__.endswith("Response")
            ):
                resp_schema = collect(_schema(ann))
        ok = {"description": "Successful Response"}
        if resp_schema is not None:
            ok["content"] = {"application/json": {"schema": resp_schema}}
        responses[str(route.status_code)] = ok
        if plan.openapi_params or plan.openapi_body is not None:
            responses["422"] = {"description": "Validation Error"}
        operation["responses"] = responses
        from ..security_deps import collect_openapi_security

        schemes, requirements = collect_openapi_security(plan)
        if schemes:
            components.setdefault("securitySchemes", {}).update(schemes)
        if requirements:
            operation["security"] = requirements

        path_item = paths.setdefault(_openapi_path(route.path), {})
        for method in route.methods:
            path_item[method.lower()] = operation

    spec = {
        "openapi": "3.0.3",
        "info": {
            "title": title or getattr(app, "title", "JsWeb API"),
            "version": version or getattr(app, "version", "1.0.0"),
        },
        "paths": paths,
    }
    if description:
        spec["info"]["description"] = description
    if components["schemas"] or components.get("securitySchemes"):
        spec["components"] = components
    return spec
