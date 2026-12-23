# Virtbyte Terraform Provider (`tools/terraform-provider-virtbyte`)

Go client SDK, resource schemas, and CLI entrypoint for managing Virtbyte resources over Bearer API tokens (`/api/v1/`).

## Supported Resources

- `virtbyte_vm` (provision, task poll, delete)
- `virtbyte_network` (host virtual networks, VLANs, bridges)
- `virtbyte_host_bond` (Linux LACP / active-backup link aggregation bonds)
- `virtbyte_floating_ip` (allocate, bind/unbind to VM, release)
- `virtbyte_security_group` (create, apply nwfilter to host, delete)
- `virtbyte_snapshot` (snapshot lifecycle)

## Build & Verify

```bash
cd tools/terraform-provider-virtbyte
go test -v ./...
go build ./...
```
