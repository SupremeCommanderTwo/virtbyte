"""
Request and response models of the clusters API.
"""

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.schemas.pagination import ForwardPage, Identified

__all__ = ["ClusterCreate", "ClusterPage", "ClusterView"]


class ClusterView(Identified):
    """
    A cluster: one inventory and placement boundary, not an HA group.
    """

    name: str
    node_count: int
    reporting_count: int


class ClusterPage(ForwardPage[ClusterView]):
    """
    A page of clusters; ``next_after`` is the cursor of the following page.
    """


class ClusterCreate(BaseModel):
    """
    The request to create a cluster.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
