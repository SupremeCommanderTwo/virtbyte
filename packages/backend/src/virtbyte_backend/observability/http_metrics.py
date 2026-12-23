"""
HTTP request metrics with bounded label sets.

Labels are the method (a fixed list), the router's route template and a status class,
never a raw path, query, identifier or arbitrary method. Counters belong to one
process and reset on restart, so use Prometheus rates.
"""

import time
from typing import Final

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = ["HttpMetrics", "MetricsMiddleware"]

METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
BUCKETS: Final[tuple[float, ...]] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
UNMATCHED: Final[str] = "unmatched"


class HttpMetrics:
    """
    The request instruments and the registry that exposes them.
    """

    def __init__(self) -> None:
        """
        Create the instruments on a registry of their own.
        """
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "virtbyte_http_requests",
            "Responses produced, including early authentication rejections.",
            ["method", "route", "status_class"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "virtbyte_http_response_duration_seconds",
            "Time until response headers; excludes body transfer.",
            ["method", "route"],
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.abandoned = Counter(
            "virtbyte_http_abandoned_requests",
            "Requests dropped before a response was observed.",
            ["method", "route"],
            registry=self.registry,
        )
        self.in_flight = Gauge("virtbyte_http_in_flight", "Requests awaiting response headers.", registry=self.registry)


class MetricsMiddleware:
    """
    A pure ASGI middleware, so WebSocket and lifespan traffic pass untouched.
    """

    def __init__(self, app: ASGIApp, metrics: HttpMetrics) -> None:
        """
        Wrap an application.

        :param app: the next ASGI application.
        :param metrics: where to record.
        """
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        Serve one connection, measuring it if it is an HTTP request.

        :param scope: the connection scope.
        :param receive: the ASGI receive channel.
        :param send: the ASGI send channel.
        """
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        method = scope["method"] if scope["method"] in METHODS else "OTHER"
        started = time.perf_counter()
        responded = False
        self._metrics.in_flight.inc()

        async def observe(message: Message) -> None:
            """
            Record the response when its headers go out.

            :param message: the ASGI message being sent.
            """
            nonlocal responded
            if message["type"] == "http.response.start" and not responded:
                responded = True
                self._record(scope, method, message["status"], started)

            await send(message)

        try:
            await self._app(scope, receive, observe)
        finally:
            self._metrics.in_flight.dec()
            if not responded:
                self._metrics.abandoned.labels(method, _route(scope)).inc()

    def _record(self, scope: Scope, method: str, status: int, started: float) -> None:
        """
        Count a response and time it.

        :param scope: the connection scope, whose route is known by now.
        :param method: the bounded method label.
        :param status: the HTTP status code.
        :param started: when the request began, from ``perf_counter``.
        """
        route = _route(scope)
        self._metrics.requests.labels(method, route, f"{status // 100}xx").inc()
        self._metrics.duration.labels(method, route).observe(time.perf_counter() - started)


def _route(scope: Scope) -> str:
    """
    Return the matched route template, or ``unmatched``.

    :param scope: the connection scope.
    :return: The matched route template, or ``unmatched``.
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    return template if isinstance(template, str) else UNMATCHED
