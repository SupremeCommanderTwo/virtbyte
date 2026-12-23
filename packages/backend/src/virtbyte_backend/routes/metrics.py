"""
Prometheus metrics endpoint.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from prometheus_client.exposition import CONTENT_TYPE_PLAIN_0_0_4

from virtbyte_backend.dependencies import get_metrics_exporter, require_metrics_access
from virtbyte_backend.services.metrics import MetricsExporter

__all__ = ["router"]

router = APIRouter(tags=["metrics"])


@router.get("/metrics", include_in_schema=False, dependencies=[Depends(require_metrics_access)])
async def metrics(exporter: Annotated[MetricsExporter, Depends(get_metrics_exporter)]) -> Response:
    """
    Return metrics in Prometheus text format.

    :param exporter: shared bounded metrics exporter.
    :return: Metrics in Prometheus text format.
    """
    return Response(await exporter.scrape(), media_type=CONTENT_TYPE_PLAIN_0_0_4, headers={"Cache-Control": "no-store"})
