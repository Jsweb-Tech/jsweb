from __future__ import annotations

import re
import uuid
from collections.abc import Callable


class NotFound(Exception):
    """Raised when a route is not found for a given path."""

    pass


class MethodNotAllowed(Exception):
    """Raised when a request method is not allowed for a matched route."""

    def __init__(self, message="", allowed_methods=None):
        super().__init__(message)
        self.allowed_methods = list(allowed_methods or [])


def _int_converter(value: str) -> int | None:
    """
    Converts a string to an integer. Handles negative numbers with validation.

    Args:
        value (str): The string to convert.

    Returns:
        Optional[int]: The converted integer, or None if conversion fails or out of range.
    """
    # Prevent excessive length inputs (DoS protection)
    if len(value) > 15:
        return None

    try:
        if value.startswith("-") and value[1:].isdigit():
            result = int(value)
        elif value.isdigit():
            result = int(value)
        else:
            return None

        # Validate range to prevent overflow (32-bit signed integer range)
        if abs(result) > 2147483647:  # 2^31 - 1
            return None

        return result
    except (ValueError, OverflowError):
        return None


def _float_converter(value: str) -> float | None:
    """
    Converts a string to a float.

    Args:
        value (str): The string to convert.

    Returns:
        Optional[float]: The converted float, or None if conversion fails.
    """
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _uuid_converter(value: str) -> uuid.UUID | None:
    """
    Converts a string to a UUID.

    Args:
        value (str): The string to convert.

    Returns:
        Optional[uuid.UUID]: The converted UUID, or None if conversion fails.
    """
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _str_converter(value: str) -> str | None:
    """
    A converter for string parameters with length validation.

    Args:
        value (str): The string to validate.

    Returns:
        Optional[str]: The string if valid, None if too long.
    """
    # Limit string parameter length to prevent DoS
    if len(value) > 1000:
        return None
    return value


def _path_converter(value: str) -> str | None:
    """
    A converter for path parameters with length validation.
    Can include slashes.

    Args:
        value (str): The path string to validate.

    Returns:
        Optional[str]: The path if valid, None if too long.
    """
    # Limit path parameter length to prevent DoS
    if len(value) > 2000:
        return None
    return value


def _normalize_path(path: str) -> str:
    """Accept FastAPI ``{uid}`` / ``{uid:int}`` and bare ``<uid>`` syntax,
    normalising everything to JsWeb ``<type:name>`` converters."""
    path = re.sub(
        r"\{(\w+)(?::(\w+))?\}", lambda m: f"<{m.group(2) or 'str'}:{m.group(1)}>", path
    )
    path = re.sub(r"<(\w+)>", r"<str:\1>", path)
    return path


class Route:
    """
    Represents a single route, mapping a URL path to a handler function.

    It compiles the path into a regular expression for efficient matching of
    dynamic segments and handles parameter type conversion.

    Attributes:
        path (str): The URL path pattern (e.g., '/users/<int:user_id>').
        handler (Callable): The view function to execute for this route.
        methods (List[str]): A list of allowed HTTP methods (e.g., ['GET', 'POST']).
        endpoint (str): A unique name for the route, used for URL generation.
        is_static (bool): A flag indicating if the route has dynamic parameters.
    """

    __slots__ = (
        "path",
        "handler",
        "methods",
        "endpoint",
        "converters",
        "is_static",
        "regex",
        "param_names",
        "plan",
        "status_code",
        "response_model",
        "tags",
        "summary",
        "description",
        "dependencies",
        "csrf_exempt",
        "include_in_schema",
        "deprecated",
    )

    TYPE_CONVERTERS = {
        "str": (_str_converter, r"[^/]+"),
        "int": (_int_converter, r"-?\d+"),
        "float": (_float_converter, r"-?\d+(\.\d+)?"),
        "uuid": (
            _uuid_converter,
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        ),
        "path": (_path_converter, r".+?"),
    }

    def __init__(
        self,
        path: str,
        handler: Callable,
        methods: list[str],
        endpoint: str,
        *,
        status_code: int = 200,
        response_model=None,
        tags=None,
        summary=None,
        description=None,
        dependencies=None,
        csrf_exempt: bool = False,
        include_in_schema: bool = True,
        deprecated: bool = False,
    ):
        self.path = _normalize_path(path)
        self.handler = handler
        self.methods = [m.upper() for m in methods]
        self.endpoint = endpoint
        self.status_code = status_code
        self.response_model = response_model
        self.tags = list(tags or [])
        self.summary = summary
        self.description = description
        self.dependencies = list(dependencies or [])
        self.csrf_exempt = csrf_exempt
        self.include_in_schema = include_in_schema
        self.deprecated = deprecated
        self.converters = {}
        self.is_static = "<" not in self.path
        if not self.is_static:
            self.regex, self.param_names = self._compile_path()
        else:
            self.regex = None
            self.param_names = []
        # Compile the handler plan NOW (registration), never per request.
        from .plan import compile_plan

        self.plan = compile_plan(handler, self.param_names)

    def _compile_path(self):
        """
        Compiles the path string into a regular expression for matching.

        It extracts parameter names and their types, storing the appropriate
        converters and building a regex that captures the dynamic parts of the URL.

        Returns:
            (re.Pattern, List[str]): A tuple containing the compiled regex and a
                                     list of parameter names.
        """
        param_defs = re.findall(r"<(\w+):(\w+)>", self.path)
        regex_path = "^" + self.path + "$"
        param_names = []

        for type_name, param_name in param_defs:
            converter, regex_part = self.TYPE_CONVERTERS.get(
                type_name, self.TYPE_CONVERTERS["str"]
            )
            regex_path = regex_path.replace(
                f"<{type_name}:{param_name}>", f"(?P<{param_name}>{regex_part})"
            )
            self.converters[param_name] = converter
            param_names.append(param_name)

        return re.compile(regex_path), param_names

    def match(self, path: str) -> dict[str, any] | None:
        """
        Matches the given path against the route and extracts parameters.

        For static routes, it performs a simple string comparison. For dynamic routes,
        it uses the pre-compiled regex and applies type converters to the captured values.

        Args:
            path (str): The request path to match.

        Returns:
            Optional[Dict[str, any]]: A dictionary of matched parameters if the path
                                      matches, otherwise None.
        """
        if self.is_static:
            return {} if path == self.path else None

        match = self.regex.match(path)
        if not match:
            return None

        params = match.groupdict()
        try:
            for name, value in params.items():
                params[name] = self.converters[name](value)
            return params
        except (ValueError, TypeError):
            return None


class Router:
    """
    Manages a collection of routes and resolves incoming requests to the correct handler.

    It provides methods for adding routes, a decorator for registering view functions,
    and functionality for reverse URL generation (`url_for`).
    """

    def __init__(self):
        self.static_routes: dict[str, list[Route]] = {}
        self.dynamic_routes: list[Route] = []
        self.endpoints: dict[str, Route] = {}
        # Dynamic routes indexed by their first static path segment, so
        # resolve() only scans routes that can match. Routes whose first
        # segment is dynamic go in the wildcard bucket. Each entry keeps
        # its registration order so overlapping routes match in exactly
        # the same order as the old linear scan.
        self._dynamic_by_segment: dict[str, list[tuple[int, Route]]] = {}
        self._dynamic_wildcard: list[tuple[int, Route]] = []
        self._route_counter = 0
        # Bumped on every route add/remove; lets the app cache the
        # OpenAPI schema and invalidate it exactly when routes change.
        self.generation = 0

    @staticmethod
    def _first_segment(path: str) -> str:
        parts = path.split("/", 2)
        if path.startswith("/"):
            return parts[1] if len(parts) > 1 else ""
        return parts[0]

    def add_route(
        self,
        path: str,
        handler: Callable,
        methods: list[str] | None = None,
        endpoint: str | None = None,
        **options,
    ):
        """
        Adds a new route to the router.

        Args:
            path (str): The URL path pattern.
            handler (Callable): The view function.
            methods (Optional[List[str]]): A list of allowed HTTP methods. Defaults to ['GET'].
            endpoint (Optional[str]): A unique name for the route. Defaults to the handler's name.

        Raises:
            ValueError: If the endpoint name is already registered.
        """
        if methods is None:
            methods = ["GET"]

        if endpoint is None:
            endpoint = handler.__name__

        if endpoint in self.endpoints:
            raise ValueError(f'Endpoint "{endpoint}" is already registered.')

        route = Route(path, handler, methods, endpoint, **options)

        if route.is_static:
            # Same path may be registered for several methods.
            self.static_routes.setdefault(route.path, []).append(route)
        else:
            self.dynamic_routes.append(route)
            entry = (self._route_counter, route)
            segment = self._first_segment(route.path)
            if "<" in segment:
                self._dynamic_wildcard.append(entry)
            else:
                self._dynamic_by_segment.setdefault(segment, []).append(entry)
        self._route_counter += 1

        self.endpoints[endpoint] = route
        self.generation += 1

    def remove_route(self, endpoint: str) -> bool:
        """Remove a route by endpoint name. Returns True if removed."""
        route = self.endpoints.pop(endpoint, None)
        if route is None:
            return False
        if route.is_static:
            routes = self.static_routes.get(route.path, [])
            if route in routes:
                routes.remove(route)
            if not routes:
                self.static_routes.pop(route.path, None)
        else:
            if route in self.dynamic_routes:
                self.dynamic_routes.remove(route)
            for bucket in list(self._dynamic_by_segment.values()) + [
                self._dynamic_wildcard
            ]:
                bucket[:] = [e for e in bucket if e[1] is not route]
        self.generation += 1
        return True

    def route(
        self,
        path: str,
        methods: list[str] | None = None,
        endpoint: str | None = None,
        **options,
    ):
        """
        A decorator to register a view function for a given URL path.

        Example:
            @router.route('/users/<int:user_id>')
            def get_user(req, user_id):
                ...

        Args:
            path (str): The URL path pattern.
            methods (Optional[List[str]]): A list of allowed HTTP methods.
            endpoint (Optional[str]): A unique name for the route.

        Returns:
            Callable: The decorator.
        """

        def decorator(handler):
            self.add_route(path, handler, methods, endpoint, **options)
            return handler

        return decorator

    def resolve(self, path: str, method: str) -> (Callable, dict[str, any]):
        """
        Finds the handler and parameters for a given path and HTTP method.

        It prioritizes static routes for performance.

        Args:
            path (str): The request path.
            method (str): The HTTP request method.

        Returns:
            (Callable, Dict[str, any]): A tuple containing the matched handler and a
                                         dictionary of URL parameters.

        Raises:
            NotFound: If no route matches the path.
            MethodNotAllowed: If a route matches but not for the given method.
        """
        route, params = self.resolve_route(path, method)
        return route.handler, params

    def resolve_route(self, path: str, method: str):
        """Like resolve() but returns the Route object (plan + options)."""
        routes = self.static_routes.get(path)
        if routes is not None:
            for route in routes:
                if method in route.methods:
                    return route, {}
            allowed = [m for route in routes for m in route.methods]
            raise MethodNotAllowed(
                f"Method {method} not allowed for path {path}.",
                allowed_methods=sorted(set(allowed)),
            )

        # Candidates: routes bucketed under this path's first segment plus
        # wildcard-first-segment routes, merged in registration order.
        allowed: list[str] = []
        bucket = self._dynamic_by_segment.get(self._first_segment(path), ())
        wildcard = self._dynamic_wildcard
        i = j = 0
        while i < len(bucket) or j < len(wildcard):
            if j >= len(wildcard) or (
                i < len(bucket) and bucket[i][0] < wildcard[j][0]
            ):
                route = bucket[i][1]
                i += 1
            else:
                route = wildcard[j][1]
                j += 1
            params = route.match(path)
            if params is not None:
                if method in route.methods:
                    return route, params
                allowed.extend(route.methods)
        if allowed:
            raise MethodNotAllowed(
                f"Method {method} not allowed for path {path}.",
                allowed_methods=sorted(set(allowed)),
            )
        raise NotFound(f"No route found for {path}")

    def url_for(self, endpoint: str, **params) -> str:
        """
        Generates a URL for a given endpoint and parameters.

        Args:
            endpoint (str): The name of the endpoint to generate a URL for.
            **params: The values for the dynamic parameters in the URL.

        Returns:
            str: The generated URL path.

        Raises:
            ValueError: If the endpoint is not found or a required parameter is missing.
        """
        if endpoint not in self.endpoints:
            raise ValueError(f"No route found for endpoint '{endpoint}'.")

        route = self.endpoints[endpoint]
        path = route.path

        if route.is_static:
            return path

        for param_name in route.param_names:
            if param_name not in params:
                raise ValueError(
                    f"Missing parameter '{param_name}' for endpoint '{endpoint}'."
                )

            for type_name in Route.TYPE_CONVERTERS.keys():
                pattern = f"<{type_name}:{param_name}>"
                if pattern in path:
                    path = path.replace(pattern, str(params[param_name]))
                    break

        return path
