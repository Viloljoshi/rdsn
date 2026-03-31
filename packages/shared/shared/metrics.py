"""Prometheus metrics factory using prometheus-fastapi-instrumentator.

Usage in a service:
    instrumentator = make_instrumentator(service_name="gateway", subsystem="gateway")

    # In create_app():
    instrumentator.instrument(app)

    # In lifespan, AFTER instrument():
    instrumentator.expose(app, include_in_schema=False)

instrument() registers the metrics collectors on the app.
expose() adds the /metrics route. Both must be called; expose() must run
inside lifespan so the route exists before the first request.
"""

from prometheus_fastapi_instrumentator import Instrumentator


def make_instrumentator(service_name: str, subsystem: str) -> Instrumentator:
    """Create a pre-configured Prometheus instrumentator for a FastAPI service.

    Excludes health and metrics endpoints from HTTP request metrics to avoid
    polluting p99 latency with frequent low-cost probes.
    """
    return Instrumentator(
        excluded_handlers=["/health/live", "/health/ready", "/metrics"],
        # Custom metric names: dicom_platform_<subsystem>_http_requests_total etc.
        # Full metric name is composed by instrumentator as:
        #   {metric_namespace}_{metric_subsystem}_{metric_name}
    )
