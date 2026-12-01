"""Normalize request paths for bounded metrics and safe logs."""

from starlette.routing import Match
from starlette.types import Scope


def normalized_route_path(scope: Scope) -> str:
    """Return the matched route template or a fixed label for unmatched paths."""
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path.startswith("/"):
        return route_path

    # HTTP middleware runs before Starlette has attached ``scope['route']``.
    # Resolve against registered routes so metrics still use route templates.
    app = scope.get("app")
    routes = getattr(getattr(app, "router", None), "routes", ())
    partial_route_path = None
    for candidate in routes:
        matcher = getattr(candidate, "matches", None)
        candidate_path = getattr(candidate, "path", None)
        if not callable(matcher) or not isinstance(candidate_path, str):
            continue
        try:
            match, _child_scope = matcher(scope)
        except Exception:
            continue
        if match == Match.FULL and candidate_path.startswith("/"):
            return candidate_path
        if (
            match == Match.PARTIAL
            and partial_route_path is None
            and candidate_path.startswith("/")
        ):
            partial_route_path = candidate_path

    if partial_route_path is not None:
        return partial_route_path
    return "unmatched"
