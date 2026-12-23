"""
Typed libvirt installation CD-ROM lookup and SCSI capability detection.
"""

from typing import Final

from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices.controller import ScsiController
from libvirtpy.xml.domain.devices.disk import Disk

from virtbyte_agent.domain.hardware import ISO_TARGET

__all__ = ["AFFECT_CONFIG", "AFFECT_LIVE", "MODIFY_FORCE", "has_scsi_controller", "installation_drive"]

AFFECT_LIVE: Final = 1
AFFECT_CONFIG: Final = 2
MODIFY_FORCE: Final = 4


def installation_drive(domain: Domain) -> Disk | None:
    """
    Find only the reserved installation CD-ROM, leaving cloud-init and foreign media untouched.

    :param domain: Current typed libvirt definition.
    :return: Installation device or None.
    """
    disks = domain.devices.disks if domain.devices else []
    return next((disk for disk in disks if disk.target and disk.target.dev == ISO_TARGET), None)


def has_scsi_controller(domain: Domain) -> bool:
    """
    Test whether a guest has a SCSI bus for live optical drive attachment.

    :param domain: Current typed libvirt definition.
    """
    controllers = domain.devices.controllers if domain.devices else []
    return any(isinstance(controller, ScsiController) for controller in controllers)
