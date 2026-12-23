"""
Pure domain unit tests for Proactive HA, DPM, KMS AES-GCM wrapping, and Federation quorum.
"""

import base64
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag

from virtbyte_backend.domain.kms_federation import (
    FederationSiteSnapshot,
    evaluate_federation_quorum,
    generate_wrapped_dek,
    unwrap_dek_b64,
)
from virtbyte_backend.domain.proactive_dpm import (
    DpmHostInput,
    DpmPolicy,
    DpmVmLoad,
    HealthSignalInput,
    compute_dpm_recommendations,
    evaluate_proactive_signal,
)

GIB = 1 << 30


def test_evaluate_proactive_signal_modes_and_guards() -> None:
    """
    Verify Proactive HA signal decisions across disabled, maintenance, warning, and critical states.
    """
    nid = uuid4()
    disabled = evaluate_proactive_signal(
        HealthSignalInput(nid, "kvm-1", "agent_smart", "critical", "NVMe bad", False),
        proactive_ha_enabled=False,
        proactive_ha_mode="evacuate",
    )
    assert (disabled.action, disabled.should_quarantine, disabled.should_evacuate) == ("none", False, False)

    maint = evaluate_proactive_signal(
        HealthSignalInput(nid, "kvm-1", "agent_smart", "critical", "NVMe bad", True),
        proactive_ha_enabled=True,
        proactive_ha_mode="evacuate",
    )
    assert maint.action == "none"

    warn = evaluate_proactive_signal(
        HealthSignalInput(nid, "kvm-1", "agent_memory", "warning", "ECC correctable spikes", False),
        proactive_ha_enabled=True,
        proactive_ha_mode="evacuate",
    )
    assert (warn.action, warn.should_quarantine, warn.should_evacuate) == ("quarantined", True, False)

    crit = evaluate_proactive_signal(
        HealthSignalInput(nid, "kvm-1", "agent_smart", "critical", "Read errors", False),
        proactive_ha_enabled=True,
        proactive_ha_mode="evacuate",
    )
    assert (crit.action, crit.should_quarantine, crit.should_evacuate) == ("evacuated", True, True)


def test_compute_dpm_recommendations_standby_and_wake_paths() -> None:
    """
    Verify DPM emits ``enter_standby`` under low utilization and ``wake_host`` when load exceeds high threshold.
    """
    n1, n2 = uuid4(), uuid4()
    low_hosts = [
        DpmHostInput(n1, "kvm-1", "active", True, False, 16, 4, 64 * GIB, 8 * GIB),
        DpmHostInput(n2, "kvm-2", "active", True, False, 16, 2, 64 * GIB, 4 * GIB),
    ]
    vms = [
        DpmVmLoad(uuid4(), n1, 4, 8 * GIB),
        DpmVmLoad(uuid4(), n2, 2, 4 * GIB),
    ]
    load_low, recs_low = compute_dpm_recommendations(low_hosts, vms, DpmPolicy(1, 30, 75))
    assert load_low < 30 and len(recs_low) == 1
    assert recs_low[0].action == "enter_standby"
    assert recs_low[0].node_id == n2 and recs_low[0].migrations_planned == 1

    high_hosts = [
        DpmHostInput(n1, "kvm-1", "active", True, False, 16, 14, 64 * GIB, 52 * GIB),
        DpmHostInput(n2, "kvm-2", "standby", True, False, 16, 0, 64 * GIB, 0),
    ]
    load_high, recs_high = compute_dpm_recommendations(high_hosts, [], DpmPolicy(1, 25, 75))
    assert load_high > 75 and len(recs_high) == 1
    assert recs_high[0].action == "wake_host" and recs_high[0].node_id == n2


def test_kms_dek_aes_gcm_roundtrip_and_federation_quorum() -> None:
    """
    Verify AES-256-GCM envelope key wrapping round-trip and split-brain federation quorum verdicts.
    """
    wrapped, fp = generate_wrapped_dek("cluster-kek-2026")
    raw_b64 = unwrap_dek_b64(wrapped, "cluster-kek-2026")
    assert len(base64.b64decode(raw_b64)) == 32 and len(fp) == 64

    with pytest.raises(InvalidTag):
        unwrap_dek_b64(wrapped, "wrong-master-key")

    healthy = evaluate_federation_quorum(
        [
            FederationSiteSnapshot("us-east", "primary", "ONLINE", 0, 2, 10),
            FederationSiteSnapshot("eu-west", "secondary", "ONLINE", 12, 1, 5),
            FederationSiteSnapshot("witness-1", "witness", "ONLINE", 0, 0, 0),
        ]
    )
    assert (healthy.has_quorum, healthy.healthy_replication, healthy.total_clusters, healthy.total_vms) == (
        True,
        True,
        3,
        15,
    )

    split = evaluate_federation_quorum(
        [
            FederationSiteSnapshot("us-east", "primary", "OFFLINE", 0, 2, 10),
            FederationSiteSnapshot("eu-west", "secondary", "ONLINE", 120, 1, 5),
            FederationSiteSnapshot("witness-1", "witness", "ONLINE", 0, 0, 0),
        ]
    )
    assert split.has_quorum is False and split.healthy_replication is False
