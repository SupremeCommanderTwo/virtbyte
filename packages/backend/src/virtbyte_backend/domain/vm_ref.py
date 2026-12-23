"""
Project-scoped identity of a managed VM.
"""

from dataclasses import dataclass
from uuid import UUID

__all__ = ["VmRef"]


@dataclass(frozen=True, slots=True)
class VmRef:
    """
    The project and VM identifiers required for a tenant-scoped lookup.
    """

    project_id: UUID
    vm_id: UUID
