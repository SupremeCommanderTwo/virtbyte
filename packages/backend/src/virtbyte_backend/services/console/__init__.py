"""
Console grants: temporary, single-use, bound to one actor and one browser.
"""

from virtbyte_backend.services.console.service import CONNECT_WINDOW, MAX_LIFETIME, ConsoleService
from virtbyte_backend.services.console.tokens import ConsoleAgentPort, ConsoleTarget, Granted

__all__ = [
    "CONNECT_WINDOW",
    "MAX_LIFETIME",
    "ConsoleAgentPort",
    "ConsoleService",
    "ConsoleTarget",
    "Granted",
]
