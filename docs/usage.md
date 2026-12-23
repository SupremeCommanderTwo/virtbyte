# Using Virtbyte

Start with the guide that matches your environment and workflow. Virtbyte manages
KVM/QEMU hosts through enrolled agents. Project access and enabled host capabilities
determine which operations are available.

## Install and configure

- [Single-host Docker setup](runbooks/docker.md)
- [Containerized production deployment](runbooks/deploy-containers.md)
- [Native systemd deployment](runbooks/deploy-plain-os.md)
- [Kubernetes deployment](runbooks/deploy-kubernetes.md)
- [Operations, configuration, updates and recovery](runbooks/operations.md)
- [Release artifacts and publication](runbooks/releases.md)
- [Cluster and host enrollment](runbooks/enrollment.md)
- [Identity, projects and roles](runbooks/identity.md)

## Manage workloads

- [Discover and inspect virtual machines](runbooks/inventory.md)
- [Adopt VMs, use power actions and manage durable tasks](runbooks/lifecycle.md)
- [Provision VMs, configure cloud-init and select disks](runbooks/provisioning.md)
- [Manage VM hardware, force-stop and delete](runbooks/management.md)
- [Storage pools, images and templates](runbooks/images.md)
- [Console access](runbooks/console.md)
- [Browser-backed installation media](runbooks/browser-media.md)
- [Snapshots](runbooks/snapshots.md)

## Operate and troubleshoot

- [Host registration and operator recovery](runbooks/discovery.md)
- [Monitoring and metrics](runbooks/monitoring.md)
- [Terraform provider](../tools/terraform-provider-virtbyte/README.md)

For contributor setup and verification, see the [development guide](development.md)
and [testing runbook](runbooks/testing.md).
