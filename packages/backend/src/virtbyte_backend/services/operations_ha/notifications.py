"""
Signed webhook and SMTP email delivery for threshold alarms.
"""

import asyncio
import hashlib
import hmac
import json
import smtplib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import TYPE_CHECKING, Final
from uuid import UUID

import httpx

from virtbyte_backend.models import AlarmRule

if TYPE_CHECKING:
    from virtbyte_backend.settings import BackendSettings

__all__ = ["AlarmNotification", "AlertDeliveryConfig", "dispatch_alarm_notifications", "sign_webhook_payload"]

MAX_WEBHOOK_ATTEMPTS: Final[int] = 2


@dataclass(frozen=True, slots=True)
class AlertDeliveryConfig:
    """
    SMTP and webhook signing settings for alarm delivery.
    """

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "virtbyte@localhost"
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    smtp_timeout_seconds: float = 10.0
    webhook_signing_secret: str | None = None
    transport: httpx.AsyncBaseTransport | None = None
    smtp_sender: Callable[[EmailMessage, AlertDeliveryConfig], None] | None = None

    @classmethod
    def from_settings(
        cls,
        settings: BackendSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> AlertDeliveryConfig:
        """
        Build an ``AlertDeliveryConfig`` from runtime ``BackendSettings``.

        :param settings: backend settings carrying SMTP and webhook secret options.
        :param transport: optional HTTPX transport override for offline tests.
        :return: An ``AlertDeliveryConfig`` from runtime ``BackendSettings``.
        """
        return cls(
            smtp_host=settings.smtp_host,
            smtp_port=settings.smtp_port,
            smtp_username=settings.smtp_username,
            smtp_password=settings.smtp_password,
            smtp_from=settings.smtp_from,
            smtp_use_tls=settings.smtp_use_tls,
            smtp_use_ssl=settings.smtp_use_ssl,
            smtp_timeout_seconds=settings.smtp_timeout_seconds,
            webhook_signing_secret=settings.webhook_signing_secret,
            transport=transport,
        )


@dataclass(frozen=True, slots=True)
class AlarmNotification:
    """
    Triggered metric, affected resource, correlation ID and notification timestamp.
    """

    event_id: UUID
    target_kind: str
    target_id: UUID
    observed: float
    triggered_at: datetime
    event_type: str = "alarm.firing"


def sign_webhook_payload(secret: str, timestamp: int, body: bytes) -> str:
    """
    Compute ``X-Virtbyte-Signature-256`` over ``f"{timestamp}.{body}"``.

    :param secret: shared HMAC signing key.
    :param timestamp: Unix epoch seconds timestamp header.
    :param body: UTF-8 JSON webhook payload bytes.
    :return: ``X-Virtbyte-Signature-256`` over ``f"{timestamp}.{body}"``.
    """
    signed = f"{timestamp}.".encode("ascii") + body
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


async def dispatch_alarm_notifications(
    rule: AlarmRule, notification: AlarmNotification, config: AlertDeliveryConfig
) -> str:
    """
    Deliver configured signed webhooks and SMTP notifications.

    :param rule: triggered alarm rule.
    :param notification: triggering observation and event identity.
    :param config: delivery configuration.
    """
    statuses: list[str] = []
    if rule.webhook_url:
        statuses.append(await _deliver_webhook(rule, rule.webhook_url, notification, config))

    if rule.notify_email:
        statuses.append(await _deliver_email(rule, rule.notify_email, notification, config))

    return ",".join(statuses) if statuses else "none"


async def _deliver_webhook(
    rule: AlarmRule, webhook_url: str, notification: AlarmNotification, config: AlertDeliveryConfig
) -> str:
    """
    Send a JSON webhook POST with bounded retries and optional HMAC-SHA256 signature.

    :param rule: alarm rule configuration.
    :param webhook_url: destination webhook URL.
    :param notification: triggering observation and event identity.
    :param config: alert delivery configuration.
    """
    ts = int(notification.triggered_at.timestamp())
    payload = {
        "event_id": str(notification.event_id),
        "event_type": notification.event_type,
        "rule": rule.name,
        "rule_id": str(rule.id),
        "target_kind": notification.target_kind,
        "target_id": str(notification.target_id),
        "metric": rule.metric,
        "operator": rule.operator,
        "value": notification.observed,
        "threshold": rule.threshold,
        "triggered_at": notification.triggered_at.isoformat(),
    }
    raw_body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Virtbyte-Event": notification.event_type,
        "X-Virtbyte-Event-Id": str(notification.event_id),
        "X-Virtbyte-Timestamp": str(ts),
    }

    secret = rule.webhook_secret or config.webhook_signing_secret
    if secret:
        headers["X-Virtbyte-Signature-256"] = sign_webhook_payload(secret, ts, raw_body)

    for attempt in range(MAX_WEBHOOK_ATTEMPTS):
        try:
            async with httpx.AsyncClient(transport=config.transport, timeout=3.0) as client:
                resp = await client.post(webhook_url, content=raw_body, headers=headers)
                resp.raise_for_status()

            return "webhook:sent"
        except httpx.HTTPError:
            if attempt + 1 < MAX_WEBHOOK_ATTEMPTS:
                await asyncio.sleep(0.05)

    return "webhook:failed"


async def _deliver_email(
    rule: AlarmRule, recipient: str, notification: AlarmNotification, config: AlertDeliveryConfig
) -> str:
    """
    Send an alert email via SMTP or mark queued when SMTP is unconfigured.

    :param rule: alarm rule configuration.
    :param recipient: target email address.
    :param notification: triggering observation and event identity.
    :param config: alert delivery configuration.
    """
    if not config.smtp_host:
        return f"email:queued:{recipient}"

    msg = EmailMessage()
    msg["Subject"] = f"[Virtbyte Alert] {rule.name} ({rule.metric} {rule.operator} {rule.threshold:.2f})"
    msg["From"] = config.smtp_from
    msg["To"] = recipient
    msg.set_content(
        "\n".join(
            [
                f"Alarm rule: {rule.name}",
                f"Target: {rule.target_kind} ({rule.target_id or 'any'})",
                f"Condition: {rule.metric} {rule.operator} {rule.threshold:.2f}",
                f"Observed value: {notification.observed:.2f}",
                f"Triggered at: {notification.triggered_at.isoformat()}",
            ]
        )
    )

    sender = config.smtp_sender or _send_smtp_blocking
    try:
        await asyncio.to_thread(sender, msg, config)
        return "email:sent"
    except OSError, smtplib.SMTPException:
        return "email:failed"


def _send_smtp_blocking(message: EmailMessage, config: AlertDeliveryConfig) -> None:
    """
    Blocking SMTP send run inside a worker thread.

    :param message: composed MIME message.
    :param config: SMTP connection parameters.
    """
    smtp_host = config.smtp_host
    if smtp_host is None:
        return

    if config.smtp_use_ssl:
        with smtplib.SMTP_SSL(smtp_host, config.smtp_port, timeout=config.smtp_timeout_seconds) as smtp:
            if config.smtp_username and config.smtp_password:
                smtp.login(config.smtp_username, config.smtp_password)

            smtp.send_message(message)

        return

    with smtplib.SMTP(smtp_host, config.smtp_port, timeout=config.smtp_timeout_seconds) as smtp:
        if config.smtp_use_tls:
            smtp.starttls()

        if config.smtp_username and config.smtp_password:
            smtp.login(config.smtp_username, config.smtp_password)

        smtp.send_message(message)
