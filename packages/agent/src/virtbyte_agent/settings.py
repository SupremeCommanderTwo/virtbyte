"""
Agent configuration.
"""

from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

__all__ = ["AgentSettings"]


class AgentSettings(BaseSettings):
    """
    Agent configuration, read from ``VIRTBYTE_AGENT_*`` environment variables.

    The identity comes either from ``state_dir`` (written by ``enroll``) or from the
    three manual TLS files; mixing both is refused so one identity is never half-used.
    """

    model_config = SettingsConfigDict(env_prefix="VIRTBYTE_AGENT_")

    libvirt_uri: str = "qemu:///system"
    host: str = "127.0.0.1"
    port: int = 8443
    state_dir: Path | None = None
    tls_cert: Path | None = None
    tls_key: Path | None = None
    tls_client_ca: Path | None = None

    # Changing guests is opt-in: the agent then also needs libvirt write access.
    allow_vm_actions: bool = False
    command_concurrency: int = Field(default=4, ge=1, le=32)
    http_keep_alive_seconds: int = Field(default=60, ge=5, le=300)
    shutdown_wait_seconds: float = Field(default=30.0, gt=0, le=300)
    long_command_timeout_seconds: float = Field(default=900.0, gt=0, le=3600)
    # Provisioning is a second opt-in, limited to resources the operator names here.
    allow_provisioning: bool = False
    # Each is a separate opt-in on top of guest actions and provisioning.
    allow_force_stop: bool = False
    allow_console: bool = False
    allow_browser_iso: bool = False
    browser_iso_max_sessions: int = Field(default=8, ge=1, le=64)
    browser_iso_chunk_kib: int = Field(default=256, ge=64, le=1024)
    browser_iso_cache_mib: int = Field(default=32, ge=0, le=128)
    browser_iso_buffer_frames: int = Field(default=4, ge=1, le=8)
    browser_iso_read_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    browser_iso_idle_timeout_seconds: float = Field(default=600.0, gt=0, le=3600)
    console_fd_broker_dir: Path | None = None
    console_prefer_libvirt_fd: bool = False
    allow_snapshots: bool = False
    allow_backups: bool = False
    backup_dir: Path | None = None
    allow_storage_admin: bool = False
    ova_dir: Path | None = None
    allow_online_ops: bool = False
    allow_host_lifecycle: bool = False
    allow_live_migration: bool = False
    allow_fault_tolerance: bool = False
    allow_guest_agent: bool = False
    allow_host_devices: bool = False
    allow_network_admin: bool = False
    allow_vm_deletion: bool = False
    allow_retained_cleanup: bool = False

    # Disable only for development on hosts without KVM: guests are then emulated.
    require_kvm: bool = True
    approved_storage_pools: Annotated[list[UUID], NoDecode] = Field(default_factory=list)
    approved_networks: Annotated[list[UUID], NoDecode] = Field(default_factory=list)

    # Where the command journal lives; ``<state_dir>/operations`` if unset.
    operation_state_dir: Path | None = None
    # The node's identity; read from the state directory when enrolled.
    node_id: UUID | None = None

    @field_validator("approved_storage_pools", "approved_networks", mode="before")
    @classmethod
    def _split_commas(cls, value: object) -> object:
        """
        Accept ``UUID,UUID`` in the environment as well as a list.

        :param value: what the environment or the caller gave.
        """
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value
