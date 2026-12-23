package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

func TestTerraformProviderClientResourceCRUD(t *testing.T) {
	var polls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer vb_test_secret" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/networking/networks":
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(VirtualNetwork{ID: "net-1", NodeID: "node-1", Name: "corp-net", ForwardMode: "nat", State: "ACTIVE"})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/networking/bonds":
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(HostBond{ID: "bond-1", NodeID: "node-1", Name: "bond0", Mode: "802.3ad", Members: []string{"eth0", "eth1"}, State: "ACTIVE"})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/projects/proj-1/ip-allocations":
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(IpAllocation{ID: "alloc-1", VirtualNetworkID: "net-1", IPAddress: "203.0.113.10", IsFloating: true})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/projects/proj-1/ip-allocations/alloc-1/floating":
			vm := "vm-1"
			_ = json.NewEncoder(w).Encode(IpAllocation{ID: "alloc-1", VirtualNetworkID: "net-1", IPAddress: "203.0.113.10", IsFloating: true, BoundVmID: &vm})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/projects/proj-1/security-groups":
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(SecurityGroup{ID: "sg-1", Name: "ssh"})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/projects/proj-1/security-groups/sg-1/apply/node-1":
			w.WriteHeader(http.StatusOK)
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/projects/proj-1/vms/provision":
			if r.Header.Get("Idempotency-Key") == "" {
				t.Fatal("missing Idempotency-Key header on provision")
			}
			w.WriteHeader(http.StatusAccepted)
			_ = json.NewEncoder(w).Encode(TaskAccepted{TaskID: "task-1", VmID: "vm-1", TaskURL: "/api/v1/projects/proj-1/tasks/task-1"})
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/projects/proj-1/tasks/task-1":
			status := "RUNNING"
			if polls.Add(1) >= 2 {
				status = "SUCCEEDED"
			}
			_ = json.NewEncoder(w).Encode(TaskView{ID: "task-1", Status: status})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/projects/proj-1/vms/vm-1/snapshots":
			w.WriteHeader(http.StatusAccepted)
			_ = json.NewEncoder(w).Encode(TaskAccepted{TaskID: "task-2", VmID: "vm-1", TaskURL: "/api/v1/projects/proj-1/tasks/task-2"})
		case r.Method == http.MethodDelete:
			w.WriteHeader(http.StatusNoContent)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	ctx := context.Background()
	client := NewClient(srv.URL, "vb_test_secret")

	net, err := client.CreateVirtualNetwork(ctx, map[string]any{"node_id": "node-1", "name": "corp-net"})
	if err != nil || net.ID != "net-1" {
		t.Fatalf("CreateVirtualNetwork failed: %v", err)
	}
	bond, err := client.CreateHostBond(ctx, map[string]any{"node_id": "node-1", "name": "bond0", "mode": "802.3ad", "members": []string{"eth0", "eth1"}})
	if err != nil || bond.ID != "bond-1" {
		t.Fatalf("CreateHostBond failed: %v", err)
	}
	fip, err := client.AllocateFloatingIP(ctx, "proj-1", "net-1", nil)
	if err != nil || fip.IPAddress != "203.0.113.10" {
		t.Fatalf("AllocateFloatingIP failed: %v", err)
	}
	vmID := "vm-1"
	bound, err := client.BindFloatingIP(ctx, "proj-1", fip.ID, &vmID)
	if err != nil || bound.BoundVmID == nil || *bound.BoundVmID != "vm-1" {
		t.Fatalf("BindFloatingIP failed: %v", err)
	}
	sg, err := client.CreateSecurityGroup(ctx, "proj-1", "ssh", []SecurityRule{{Direction: "in", Action: "accept", Protocol: "tcp"}})
	if err != nil || sg.ID != "sg-1" {
		t.Fatalf("CreateSecurityGroup failed: %v", err)
	}
	if err := client.ApplySecurityGroup(ctx, "proj-1", sg.ID, "node-1"); err != nil {
		t.Fatalf("ApplySecurityGroup failed: %v", err)
	}
	accepted, err := client.ProvisionVM(ctx, "proj-1", ProvisionRequest{Name: "web1", Vcpus: 2, MemoryMib: 1024, DiskGib: 10, StoragePoolUUID: "pool-1", NetworkUUID: "net-1"}, "tf-key-1")
	if err != nil || accepted.VmID != "vm-1" {
		t.Fatalf("ProvisionVM failed: %v", err)
	}
	task, err := client.WaitTask(ctx, accepted.TaskURL, time.Millisecond)
	if err != nil || task.Status != "SUCCEEDED" {
		t.Fatalf("WaitTask failed: %v", err)
	}
	if _, err := client.CreateSnapshot(ctx, "proj-1", vmID, "pre-upgrade", 1, "tf-key-2"); err != nil {
		t.Fatalf("CreateSnapshot failed: %v", err)
	}
	if err := client.DeleteHostBond(ctx, bond.ID); err != nil {
		t.Fatalf("DeleteHostBond failed: %v", err)
	}
	if err := client.ReleaseIPAllocation(ctx, "proj-1", fip.ID); err != nil {
		t.Fatalf("ReleaseIPAllocation failed: %v", err)
	}
	if err := client.DeleteSecurityGroup(ctx, "proj-1", sg.ID); err != nil {
		t.Fatalf("DeleteSecurityGroup failed: %v", err)
	}
	if err := client.DeleteVirtualNetwork(ctx, net.ID); err != nil {
		t.Fatalf("DeleteVirtualNetwork failed: %v", err)
	}

	schema := ProviderSchema()
	resources, ok := schema["resources"].([]string)
	if !ok || len(resources) != 6 {
		t.Fatalf("unexpected provider schema: %+v", schema)
	}
}
