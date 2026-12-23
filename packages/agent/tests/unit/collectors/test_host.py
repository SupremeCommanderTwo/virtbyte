"""
The host collector, against the machine the tests run on.
"""

from virtbyte_agent.collectors.host import collect_host


def test_the_host_observation_describes_this_machine() -> None:
    host = collect_host()

    assert host.logical_cpus >= 1
    assert host.memory_total_bytes > 0
    assert host.memory_available_bytes <= host.memory_total_bytes
    assert host.hostname
    assert host.architecture
    assert all(fs.available_bytes <= fs.total_bytes for fs in host.filesystems)
    assert len(host.filesystems) <= 256
