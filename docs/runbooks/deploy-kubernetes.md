# Kubernetes Deployment (Helm)

Virtbyte ships a production Helm chart at [deploy/helm/virtbyte](../../deploy/helm/virtbyte/Chart.yaml) supporting three Kubernetes topologies.

Validate and package the chart locally across all three variants with:

```bash
bash tools/validate_helm.sh --package dist/charts
```

| Variant | Layout | Notes |
| --- | --- | --- |
| **3A. K8s Control Plane + External `systemd` Agents** *(Default)* | Backend + Nginx frontend + Postgres in K8s; KVM hypervisors run native `systemd` `virtbyte-agent` | Cleanest separation; works on managed K8s (EKS/GKE/AKS/k3s) over L3/VPN |
| **3B. Converged K8s + `DaemonSet` Agents** | Enable `agentDaemonSet.enabled=true` | Schedules `virtbyte-agent` onto labeled KVM K8s nodes (`virtbyte.io/hypervisor=true`) |
| **3C. Multi-Replica HA** | `backend.replicaCount >= 2`, `pdb.enabled=true`, `RWX` PVC | Automatic `ClusterHaService` leader leases (`collector`, `task_engine`) + shared CSRF/console secrets |

Image validation runs in `container` sandbox mode (`VIRTBYTE_IMAGE_SANDBOX_MODE=container`), using
`prlimit`, Landlock, and seccomp-bpf without needing unprivileged user namespaces inside restricted pods.

## 1. Create PKI Secret

```bash
uv run python tools/pki_bootstrap.py \
  --out ./k8s-pki \
  --enrollment-host virtbyte.example.com

kubectl create namespace virtbyte
kubectl -n virtbyte create secret generic virtbyte-pki \
  --from-file=node-ca.crt=./k8s-pki/node-ca.crt \
  --from-file=agent-client-ca.crt=./k8s-pki/agent-client-ca.crt \
  --from-file=issuer.crt=./k8s-pki/issuer.crt \
  --from-file=issuer.key=./k8s-pki/issuer.key \
  --from-file=backend.crt=./k8s-pki/backend.crt \
  --from-file=backend.key=./k8s-pki/backend.key \
  --from-file=enrollment.crt=./k8s-pki/enrollment.crt \
  --from-file=enrollment.key=./k8s-pki/enrollment.key
```

Move `./k8s-pki/node-ca.key` offline after creating the secret.

## 2. Install Variant 3A (Bundled Postgres + cert-manager + External Agents)

```bash
helm upgrade --install virtbyte deploy/helm/virtbyte \
  --namespace virtbyte \
  --set backend.publicOrigin=https://virtbyte.example.com \
  --set oidc.issuer=https://idp.example.com/realms/virtbyte \
  --set oidc.clientId=virtbyte \
  --set oidc.clientSecret="$OIDC_SECRET" \
  --set ingress.hosts[0].host=virtbyte.example.com \
  --set ingress.tls[0].hosts[0]=virtbyte.example.com \
  --set ingress.certManagerClusterIssuer=letsencrypt-prod \
  --set pki.enrollmentPublicUrl=https://enroll.virtbyte.example.com:8444
```

On external KVM hosts, install `virtbyte-agent` ([deploy-plain-os.md](deploy-plain-os.md)) and enroll against `enrollmentService` (`8444`).

## 3. External PostgreSQL Override

Disable the bundled StatefulSet and supply an existing database secret (`POSTGRES_PASSWORD`):

```bash
helm upgrade --install virtbyte deploy/helm/virtbyte \
  --namespace virtbyte \
  --set postgresql.enabled=false \
  --set externalDatabase.host=pg.internal \
  --set externalDatabase.existingSecret=virtbyte-external-db
```

## 4. Converged Hypervisors (Variant 3B `DaemonSet`)

Label KVM worker nodes (`kubectl label node kvm01 virtbyte.io/hypervisor=true`) and enable the DaemonSet:

```bash
helm upgrade --install virtbyte deploy/helm/virtbyte \
  --namespace virtbyte \
  --set agentDaemonSet.enabled=true \
  --set agentDaemonSet.allowVmActions=true \
  --set agentDaemonSet.allowConsole=true
```

For SELinux enforcing worker nodes, install [virtbyte-libvirt-peer.cil](../../deploy/selinux/virtbyte-libvirt-peer.cil) on the host OS.

## 5. Multi-Replica HA (Variant 3C)

```bash
helm upgrade --install virtbyte deploy/helm/virtbyte \
  --namespace virtbyte \
  --set backend.replicaCount=2 \
  --set pdb.enabled=true \
  --set imageStorage.accessModes[0]=ReadWriteMany \
  --set imageStorage.storageClassName=cephfs
```

The chart automatically shares `CSRF_SECRET` and `CONSOLE_SECRET` across backend pods and mounts
the PVC at `/var/lib/virtbyte/image-volume` so `VIRTBYTE_IMAGE_DIR=/var/lib/virtbyte/image-volume/store`
retains strict `0700` directory ownership under `fsGroup: 10001`.
