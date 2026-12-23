"""
Pure domain helpers for enterprise identity (LDAP/SAML/RBAC/audit export) and tenancy showback.
"""

import base64
import binascii
import csv
import io
import xml.etree.ElementTree as ET
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from urllib.parse import urlencode
from uuid import UUID

from virtbyte_backend.domain.permissions import PERMISSION_CATALOG

__all__ = [
    "PERMISSION_CATALOG",
    "BillingRates",
    "BillingWindow",
    "MembershipAccess",
    "ObjectAcl",
    "SamlAssertion",
    "ShowbackLine",
    "ShowbackReport",
    "UsagePoint",
    "build_saml_login_url",
    "compute_showback",
    "escape_ldap_filter",
    "evaluate_object_access",
    "parse_saml_response",
    "serialize_audit_csv",
]

GIB: Final[int] = 1 << 30
MAX_SAML_BYTES: Final[int] = 256 << 10
SAML_NS = {
    "samlp": "urn:oasis:names:tc:SAML:2.0:protocol",
    "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
}
_FORMULA_PREFIXES: Final[tuple[str, ...]] = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True, slots=True)
class SamlAssertion:
    """
    Validated identity claims extracted from a SAML 2.0 response XML assertion.
    """

    issuer: str
    subject: str
    display_name: str
    groups: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UsagePoint:
    """
    Timestamped resource metering sample fed into showback calculations.
    """

    sampled_at: datetime
    running_vcpus: int
    memory_bytes: int
    storage_bytes: int
    backup_bytes: int


@dataclass(frozen=True, slots=True)
class ShowbackLine:
    """
    One metered resource dimension and its computed showback cost in cents.
    """

    resource: str
    quantity_hours: float
    unit: str
    rate_cents: int
    cost_cents: int


@dataclass(frozen=True, slots=True)
class ShowbackReport:
    """
    Complete showback/chargeback report for one project over a time window.
    """

    project_id: UUID
    currency: str
    window_hours: float
    lines: tuple[ShowbackLine, ...]
    total_cents: int


@dataclass(frozen=True, slots=True)
class BillingRates:
    """
    Currency and per-resource hourly pricing in cents.
    """

    currency: str
    vcpu_hour_cents: int
    memory_gib_hour_cents: int
    storage_gib_hour_cents: int
    backup_gib_hour_cents: int


@dataclass(frozen=True, slots=True)
class BillingWindow:
    """
    Inclusive start and exclusive end of the metering window.
    """

    since: datetime
    until: datetime


@dataclass(frozen=True, slots=True)
class MembershipAccess:
    """
    Membership permissions and visibility of the target resource.
    """

    is_platform_admin: bool
    permissions: Collection[str]
    is_owner: bool = False
    resource_scope: str = "all"


@dataclass(frozen=True, slots=True)
class ObjectAcl:
    """
    Permissions granted directly or through an object's ACL role.
    """

    custom_role_permissions: Collection[str]
    direct_permissions: Collection[str]


def escape_ldap_filter(value: str) -> str:
    """
    Escape RFC 4515 special characters in user-supplied LDAP filter values.

    :param value: untrusted filter attribute value (for example username).
    """
    escaped: list[str] = []
    for ch in value:
        if ch in ("\\", "*", "(", ")", "\x00"):
            escaped.append(f"\\{ord(ch):02x}")
        else:
            escaped.append(ch)

    return "".join(escaped)


def build_saml_login_url(sso_url: str, *, entity_id: str, acs_url: str, request_id: str) -> str:
    """
    Build a SAML 2.0 AuthnRequest redirect URL using HTTP-Redirect binding.

    :param sso_url: IdP SSO endpoint URL.
    :param entity_id: Service Provider EntityID.
    :param acs_url: Assertion Consumer Service callback URL.
    :param request_id: unique AuthnRequest identifier.
    :return: A SAML 2.0 AuthnRequest redirect URL using HTTP-Redirect binding.
    """
    authn = (
        f'<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol"'
        f' ID="_{request_id}" Version="2.0" AssertionConsumerServiceURL="{acs_url}">'
        f'<saml:Issuer xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">{entity_id}</saml:Issuer>'
        "</samlp:AuthnRequest>"
    )
    encoded = base64.b64encode(authn.encode("utf-8")).decode("ascii")
    sep = "&" if "?" in sso_url else "?"
    return f"{sso_url}{sep}{urlencode({'SAMLRequest': encoded})}"


def parse_saml_response(saml_response_b64: str, *, expected_issuer: str, now: datetime) -> SamlAssertion:
    """
    Decode and validate a base64 SAML 2.0 Response XML assertion without DTD expansion.

    :param saml_response_b64: base64-encoded SAMLResponse payload.
    :param expected_issuer: trusted IdP EntityID configured for this provider.
    :param now: current UTC timestamp for condition window checks.
    :raises ValueError: if malformed, contains DTD/entities, issuer mismatches, or expired.
    """
    try:
        raw_bytes = base64.b64decode(saml_response_b64.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as error:
        raise ValueError("invalid base64 SAMLResponse") from error

    if not raw_bytes or len(raw_bytes) > MAX_SAML_BYTES:
        raise ValueError("SAMLResponse size out of bounds")

    raw_xml = raw_bytes.decode("utf-8", errors="strict")
    upper = raw_xml.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValueError("DTD and entity declarations are forbidden in SAML XML")

    root = ET.fromstring(raw_xml)  # noqa: S314 - DTD and ENTITY declarations are rejected above
    assertion = _first_child(root, "saml:Assertion", "Assertion")
    if assertion is None:
        raise ValueError("missing SAML Assertion element")

    issuer_el = _first_child(assertion, "saml:Issuer", "Issuer")
    issuer = (issuer_el.text or "").strip() if issuer_el is not None else ""
    if issuer != expected_issuer:
        raise ValueError("SAML assertion issuer does not match configured IdP")

    conditions = _first_child(assertion, "saml:Conditions", "Conditions")
    if conditions is not None:
        _check_conditions(conditions, now)

    name_el = _first_child(assertion, "saml:Subject/saml:NameID", "Subject/NameID")
    subject = (name_el.text or "").strip() if name_el is not None else ""
    if not subject:
        raise ValueError("missing SAML Subject NameID")

    display_name, groups = _extract_attributes(assertion, subject)
    return SamlAssertion(issuer=issuer, subject=subject, display_name=display_name, groups=tuple(groups))


def evaluate_object_access(required_permission: str, membership: MembershipAccess, acl: ObjectAcl) -> bool:
    """
    Decide whether an actor holds a capability on a resource.

    :param required_permission: capability string being checked.
    :param membership: effective project permissions, ownership and visibility scope.
    :param acl: permissions granted by object ACL entries.
    """
    if membership.is_platform_admin:
        return True

    has_object_acl = required_permission in acl.custom_role_permissions or required_permission in acl.direct_permissions
    if has_object_acl:
        return True

    if membership.resource_scope == "own" and not membership.is_owner:
        return False

    return required_permission in membership.permissions


def serialize_audit_csv(rows: Sequence[dict[str, object]]) -> str:
    """
    Serialize chronological audit records as RFC 4180 CSV with spreadsheet formula sanitization.

    :param rows: normalized audit dicts containing ``timestamp``, ``source``, ``actor``, ``action``,
        ``project_id``, ``details``.
    """
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["timestamp", "source", "actor", "action", "project_id", "details"])

    for row in rows:
        writer.writerow(
            [
                _safe_csv_cell(str(row.get("timestamp", ""))),
                _safe_csv_cell(str(row.get("source", ""))),
                _safe_csv_cell(str(row.get("actor", ""))),
                _safe_csv_cell(str(row.get("action", ""))),
                _safe_csv_cell(str(row.get("project_id") or "")),
                _safe_csv_cell(str(row.get("details") or "")),
            ]
        )

    return buf.getvalue()


def compute_showback(
    project_id: UUID, samples: Sequence[UsagePoint], window: BillingWindow, rates: BillingRates
) -> ShowbackReport:
    """
    Compute resource-hour showback totals over a metering window.

    :param project_id: tenant project id.
    :param samples: chronological usage samples overlapping or within the window.
    :param window: requested reporting interval.
    :param rates: billing currency and unit costs.
    :return: Resource-hour showback totals over a metering window.
    """
    window_hours = max(0.0, (window.until - window.since).total_seconds() / 3600.0)
    if not samples or window_hours <= 0.0:
        empty_lines = (
            ShowbackLine("vcpu", 0.0, "vcpu-hours", rates.vcpu_hour_cents, 0),
            ShowbackLine("memory", 0.0, "gib-hours", rates.memory_gib_hour_cents, 0),
            ShowbackLine("storage", 0.0, "gib-hours", rates.storage_gib_hour_cents, 0),
            ShowbackLine("backup", 0.0, "gib-hours", rates.backup_gib_hour_cents, 0),
        )
        return ShowbackReport(project_id, rates.currency, round(window_hours, 4), empty_lines, 0)

    ordered = sorted(samples, key=lambda item: item.sampled_at)
    avg_vcpus = sum(s.running_vcpus for s in ordered) / len(ordered)
    avg_mem_gib = (sum(s.memory_bytes for s in ordered) / len(ordered)) / GIB
    avg_storage_gib = (sum(s.storage_bytes for s in ordered) / len(ordered)) / GIB
    avg_backup_gib = (sum(s.backup_bytes for s in ordered) / len(ordered)) / GIB

    vcpu_hrs = round(avg_vcpus * window_hours, 4)
    mem_hrs = round(avg_mem_gib * window_hours, 4)
    storage_hrs = round(avg_storage_gib * window_hours, 4)
    backup_hrs = round(avg_backup_gib * window_hours, 4)

    lines = (
        ShowbackLine("vcpu", vcpu_hrs, "vcpu-hours", rates.vcpu_hour_cents, round(vcpu_hrs * rates.vcpu_hour_cents)),
        ShowbackLine(
            "memory", mem_hrs, "gib-hours", rates.memory_gib_hour_cents, round(mem_hrs * rates.memory_gib_hour_cents)
        ),
        ShowbackLine(
            "storage",
            storage_hrs,
            "gib-hours",
            rates.storage_gib_hour_cents,
            round(storage_hrs * rates.storage_gib_hour_cents),
        ),
        ShowbackLine(
            "backup",
            backup_hrs,
            "gib-hours",
            rates.backup_gib_hour_cents,
            round(backup_hrs * rates.backup_gib_hour_cents),
        ),
    )
    total = sum(line.cost_cents for line in lines)
    return ShowbackReport(project_id, rates.currency, round(window_hours, 4), lines, total)


def _first_child(element: ET.Element, *tags: str) -> ET.Element | None:
    """
    Return the first matching child element using explicit ``is not None`` checks.

    :param element: parent XML element.
    :param tags: namespace-prefixed or plain XML paths in preference order.
    :return: The first matching child element using explicit ``is not None`` checks.
    """
    for tag in tags:
        found = element.find(tag, SAML_NS)
        if found is not None:
            return found

    return None


def _check_conditions(conditions: ET.Element, now: datetime) -> None:
    """
    Validate ``NotBefore`` and ``NotOnOrAfter`` timestamps on a SAML Conditions node.

    :param conditions: parsed XML element.
    :param now: current UTC timestamp.
    """
    not_before = conditions.attrib.get("NotBefore")
    if not_before:
        nb_dt = datetime.fromisoformat(not_before)
        if now < nb_dt:
            raise ValueError("SAML assertion is not yet valid")

    not_after = conditions.attrib.get("NotOnOrAfter")
    if not_after:
        na_dt = datetime.fromisoformat(not_after)
        if now >= na_dt:
            raise ValueError("SAML assertion has expired")


def _extract_attributes(assertion: ET.Element, default_name: str) -> tuple[str, list[str]]:
    """
    Pull ``displayName`` and group attributes out of a SAML Assertion element.

    :param assertion: parsed Assertion element.
    :param default_name: fallback display name when attribute is absent.
    """
    display_name = default_name
    groups: list[str] = []
    for attr in assertion.findall(".//saml:Attribute", SAML_NS) + assertion.findall(".//Attribute"):
        name = attr.attrib.get("Name", "")
        values = [(v.text or "").strip() for v in attr if (v.text or "").strip()]
        if not values:
            continue

        if name in ("displayName", "cn", "name", "email"):
            display_name = values[0]
        elif name in ("groups", "memberOf", "role"):
            groups.extend(values)

    return display_name, groups


def _safe_csv_cell(value: str) -> str:
    """
    Neutralize leading CSV formula characters to prevent spreadsheet injection on export.

    :param value: cell text.
    """
    if value and value[0] in _FORMULA_PREFIXES:
        return "'" + value

    return value
