"""
Backend configuration.
"""

from pathlib import Path
from typing import Final, Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from virtbyte_contracts import VirtbyteError

__all__ = ["BackendSettings", "ConfigurationError", "is_loopback_host"]

LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
SESSION_LIFETIME_SECONDS: Final[int] = 8 * 3600
MIN_SUSPECT_SECONDS: Final[int] = 10
MAX_OFFLINE_SECONDS: Final[int] = 86_400


class ConfigurationError(VirtbyteError):
    """
    The configuration is incomplete or unsafe, so the backend refuses to start.
    """


class BackendSettings(BaseSettings):
    """
    Backend configuration, read from ``VIRTBYTE_*`` environment variables.

    OIDC is explicit and fails closed: partial OIDC settings never fall back to
    the local operator mode.
    """

    model_config = SettingsConfigDict(env_prefix="VIRTBYTE_")

    database_url: str = "postgresql+asyncpg://virtbyte:virtbyte-dev@127.0.0.1/virtbyte"
    auth_mode: Literal["local", "oidc"] = "local"
    local_require_login: bool = False
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_display_name: str = "Single Sign-On"
    oidc_preset: Literal["generic", "keycloak", "adfs"] = "generic"
    oidc_scopes: str = "openid profile"
    oidc_resource: str | None = None
    oidc_ca_file: Path | None = None
    oidc_admin_groups: str = ""
    public_origin: str = "http://localhost:8000"
    # Where the browser API listens. Anything but loopback needs OIDC.
    http_host: str = "127.0.0.1"
    http_port: int = Field(default=8000, ge=1, le=65535)
    # The built frontend, served by the backend so cookies and sockets stay same-origin.
    frontend_dir: Path | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    # Reverse proxies whose ``X-Forwarded-*`` headers are believed (comma separated).
    trusted_proxies: str = "127.0.0.1"

    # Prometheus scraping: unset disables ``/metrics``. The file holds a random token.
    metrics_token_file: Path | None = None
    metrics_allowed_hosts: str = "localhost,127.0.0.1,::1"
    # An orchestrator mounted the token read-only: its owner and read bits are then
    # not ours to judge, but a file anyone can write is still refused.
    metrics_token_mounted: bool = False
    # Signs CSRF proofs. Set it when several replicas serve one browser; otherwise
    # each process uses its own random key.
    csrf_secret: str | None = None
    # Signs console grants for multi-process backend redemption. When unset, grants stay process-local.
    console_secret: str | None = None
    # Transient browser-backed optical media; limits apply per backend process.
    virtual_media_enabled: bool = True
    virtual_media_max_sessions: int = Field(default=8, ge=1, le=128)
    virtual_media_session_rate_mib: int = Field(default=10, ge=1, le=1024)
    virtual_media_total_rate_mib: int = Field(default=50, ge=1, le=4096)
    virtual_media_buffer_frames: int = Field(default=4, ge=1, le=8)
    virtual_media_session_seconds: int = Field(default=14400, ge=60, le=86400)
    # Envelope key for stored S3 backup target credentials. Uses a deterministic dev fallback when unset.
    backup_encryption_key: str | None = None

    # Enrollment: all of these are set together, or none of them.
    node_issuer_cert: Path | None = None
    node_issuer_key: Path | None = None
    agent_client_ca: Path | None = None
    enrollment_cert: Path | None = None
    enrollment_key: Path | None = None
    enrollment_host: str = "127.0.0.1"
    enrollment_port: int = 8444
    enrollment_local_url: str = "https://127.0.0.1:8444"
    enrollment_public_url: str | None = None
    agent_local_url: str = "https://127.0.0.1:8443"

    # Polling the agents: the identity the backend presents and the CA it trusts.
    node_ca: Path | None = None
    agent_client_cert: Path | None = None
    agent_client_key: Path | None = None
    collector_interval_seconds: float = 10.0
    collector_timeout_seconds: float = 10.0
    command_timeout_seconds: float = Field(default=60.0, gt=0, le=3600)
    collector_concurrency: int = 16
    agent_rpc_connections: int = Field(default=16, ge=2, le=128)
    agent_bulk_connections: int = Field(default=4, ge=1, le=32)
    agent_keep_alive_seconds: float = Field(default=45.0, gt=0, le=300)
    agent_connect_timeout_seconds: float = Field(default=3.0, gt=0, le=60)
    agent_pool_timeout_seconds: float = Field(default=3.0, gt=0, le=60)

    # Image bytes live here (absolute, private). Unset disables image uploads.
    image_dir: Path | None = None
    image_sandbox_mode: Literal["auto", "bwrap", "container"] = "auto"
    qemu_img_path: Path = Path("/usr/bin/qemu-img")
    bubblewrap_path: Path = Path("/usr/bin/bwrap")
    prlimit_path: Path = Path("/usr/bin/prlimit")
    image_tool_timeout_seconds: float = Field(default=300.0, gt=0, le=3600)

    # Refuse to place VMs on nodes that do not report KVM. Disable only for
    # development hosts whose agents run with ``REQUIRE_KVM=false``.
    provision_requires_kvm: bool = True

    # How often the task engine looks for due tasks, besides when woken.
    task_interval_seconds: float = Field(default=1.0, gt=0, le=3600)
    task_concurrency: int = Field(default=16, ge=1, le=128)
    task_node_concurrency: int = Field(default=4, ge=1, le=32)

    # Connectivity thresholds, measured from backend receipt time.
    node_suspect_seconds: int = 30
    node_offline_seconds: int = 60

    # How long infrastructure events are kept.
    event_retention_days: int = Field(default=30, ge=1, le=3650)

    # Alert delivery: optional SMTP server and fallback HMAC secret for webhooks.
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "virtbyte@localhost"
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    smtp_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    webhook_signing_secret: str | None = None

    @property
    def enrollment_configured(self) -> bool:
        """
        Whether guided enrollment is enabled (the whole group is set).
        """
        return self.node_issuer_cert is not None

    @property
    def collector_configured(self) -> bool:
        """
        Whether the backend can authenticate to agents (the whole group is set).
        """
        return self.node_ca is not None

    @property
    def cookie_secure(self) -> bool:
        """
        Whether cookies carry the ``Secure`` attribute (an HTTPS public origin).
        """
        return urlsplit(self.public_origin).scheme == "https"

    @model_validator(mode="after")
    def _check_consistency(self) -> BackendSettings:
        """
        Refuse partial OIDC settings and non-loopback public origins.

        :raises ValueError: if the settings are incomplete or unsafe.
        """
        origin = urlsplit(self.public_origin)
        if origin.scheme not in ("http", "https") or origin.path not in ("", "/"):
            raise ValueError("public_origin must be a bare http(s) origin")

        self._check_exposure(origin.scheme, origin.hostname)

        if self.auth_mode == "oidc":
            self._check_oidc()

        self._check_groups()
        self._check_freshness()
        self._check_backup_key()
        return self

    def _check_backup_key(self) -> None:
        """
        Reject an empty backup encryption key when configured.

        :raises ValueError: if ``backup_encryption_key`` is blank whitespace.
        """
        if self.backup_encryption_key is not None and not self.backup_encryption_key.strip():
            raise ValueError("backup_encryption_key must not be blank")

    def _check_exposure(self, scheme: str, host: str | None) -> None:
        """
        Allow a reachable origin or bind address only with real authentication.

        The local operator has platform authority with no login, so it is limited to
        loopback. A reachable deployment needs OIDC and an HTTPS public origin (TLS is
        terminated by a reverse proxy in front of the backend).

        :param scheme: the public origin's scheme.
        :param host: the public origin's host.
        :raises ValueError: if the exposure is unsafe.
        """
        exposed = not is_loopback_host(host) or not is_loopback_host(self.http_host)
        if not exposed:
            return

        if self.auth_mode != "oidc":
            raise ValueError("a reachable backend needs auth_mode=oidc")

        if not is_loopback_host(host) and scheme != "https":
            raise ValueError("a non-loopback public_origin must use https")

    def _check_groups(self) -> None:
        """
        Require each group of related files to be set completely or not at all.

        :raises ValueError: if a group is partly configured.
        """
        enrollment = [
            self.node_issuer_cert,
            self.node_issuer_key,
            self.agent_client_ca,
            self.enrollment_cert,
            self.enrollment_key,
        ]
        polling = [self.node_ca, self.agent_client_cert, self.agent_client_key]
        for group in (enrollment, polling):
            if any(group) and not all(group):
                raise ValueError("partial enrollment or polling TLS configuration")

    def _check_freshness(self) -> None:
        """
        Reject thresholds that invert the connectivity states.

        :raises ValueError: unless ``10 <= suspect < offline <= 86400`` seconds.
        """
        suspect, offline = self.node_suspect_seconds, self.node_offline_seconds
        bad_range = suspect < MIN_SUSPECT_SECONDS or offline <= suspect or offline > MAX_OFFLINE_SECONDS
        if bad_range:
            raise ValueError("node freshness needs 10 <= suspect < offline <= 86400")

    def _check_oidc(self) -> None:
        """
        Require the issuer and client id, and HTTPS unless the issuer is loopback.

        :raises ValueError: if OIDC is selected but incomplete or insecure.
        """
        if not self.oidc_issuer or not self.oidc_client_id:
            raise ValueError("oidc mode needs oidc_issuer and oidc_client_id")

        issuer = urlsplit(self.oidc_issuer)
        if issuer.scheme == "https":
            return

        if issuer.scheme != "http" or not is_loopback_host(issuer.hostname):
            raise ValueError("the OIDC issuer must use https (http only on loopback)")

        if self.oidc_ca_file is not None and not self.oidc_ca_file.is_file():
            raise ValueError("oidc_ca_file must point to an existing PEM file")


def is_loopback_host(host: str | None) -> bool:
    """
    Tell whether ``host`` names this machine.

    :param host: a host name or address without port, or ``None``.
    """
    return host in LOOPBACK_HOSTS
