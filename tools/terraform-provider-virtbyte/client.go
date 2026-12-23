package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

// Client calls versioned Virtbyte /api/v1 REST endpoints using a Bearer API token.
type Client struct {
	Endpoint string
	Token    string
	HTTP     *http.Client
}

// NewClient constructs an authenticated Virtbyte HTTP API client.
func NewClient(endpoint, token string) *Client {
	return &Client{
		Endpoint: strings.TrimRight(endpoint, "/"),
		Token:    token,
		HTTP:     &http.Client{Timeout: 30 * time.Second},
	}
}

// Request sends one versioned API request with Authorization: Bearer and optional Idempotency-Key.
func (c *Client) Request(ctx context.Context, method, path string, body any, idempotencyKey string) ([]byte, int, error) {
	var rdr io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return nil, 0, err
		}
		rdr = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.Endpoint+path, rdr)
	if err != nil {
		return nil, 0, err
	}
	req.Header.Set("Authorization", "Bearer "+c.Token)
	req.Header.Set("Content-Type", "application/json")
	if idempotencyKey != "" {
		req.Header.Set("Idempotency-Key", idempotencyKey)
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	out, err := io.ReadAll(resp.Body)
	return out, resp.StatusCode, err
}

func (c *Client) doJSON(ctx context.Context, method, path string, body any, idemKey string, out any) error {
	raw, status, err := c.Request(ctx, method, path, body, idemKey)
	if err != nil {
		return err
	}
	if status < 200 || status >= 300 {
		return fmt.Errorf("virtbyte API %s %s failed (%d): %s", method, path, status, string(raw))
	}
	if out != nil && len(raw) > 0 {
		return json.Unmarshal(raw, out)
	}
	return nil
}

// TaskAccepted represents an asynchronous control-plane task acknowledgment.
type TaskAccepted struct {
	TaskID   string `json:"task_id"`
	VmID     string `json:"vm_id"`
	TaskURL  string `json:"task_url"`
	Replayed bool   `json:"replayed"`
}

// TaskView represents the polling state of a durable task.
type TaskView struct {
	ID     string  `json:"id"`
	Status string  `json:"status"`
	Error  *string `json:"last_error"`
}

// VirtualNetwork represents virtbyte_network resource state.
type VirtualNetwork struct {
	ID          string  `json:"id"`
	NodeID      string  `json:"node_id"`
	Name        string  `json:"name"`
	ForwardMode string  `json:"forward_mode"`
	Cidr        *string `json:"cidr,omitempty"`
	State       string  `json:"state"`
}

// HostBond represents virtbyte_host_bond resource state.
type HostBond struct {
	ID      string   `json:"id"`
	NodeID  string   `json:"node_id"`
	Name    string   `json:"name"`
	Mode    string   `json:"mode"`
	Members []string `json:"members"`
	State   string   `json:"state"`
}

// IpAllocation represents virtbyte_floating_ip resource state.
type IpAllocation struct {
	ID               string  `json:"id"`
	VirtualNetworkID string  `json:"virtual_network_id"`
	IPAddress        string  `json:"ip_address"`
	IsFloating       bool    `json:"is_floating"`
	BoundVmID        *string `json:"bound_vm_id"`
}

// SecurityRule represents a single typed firewall rule in virtbyte_security_group.
type SecurityRule struct {
	Direction string  `json:"direction"`
	Action    string  `json:"action"`
	Protocol  string  `json:"protocol"`
	PortStart *int    `json:"port_start,omitempty"`
	PortEnd   *int    `json:"port_end,omitempty"`
	Cidr      *string `json:"cidr,omitempty"`
}

// SecurityGroup represents virtbyte_security_group resource state.
type SecurityGroup struct {
	ID    string         `json:"id"`
	Name  string         `json:"name"`
	Rules []SecurityRule `json:"rules"`
}

// SnapshotView represents virtbyte_snapshot resource state.
type SnapshotView struct {
	ID    string `json:"id"`
	VmID  string `json:"vm_id"`
	Name  string `json:"name"`
	State string `json:"state"`
}

// ProvisionRequest defines inputs for virtbyte_vm provisioning.
type ProvisionRequest struct {
	Name            string `json:"name"`
	Vcpus           int    `json:"vcpus"`
	MemoryMib       int    `json:"memory_mib"`
	DiskGib         int    `json:"disk_gib"`
	StoragePoolUUID string `json:"storage_pool_uuid"`
	NetworkUUID     string `json:"network_uuid"`
	NodeID          string `json:"node_id,omitempty"`
}

// CreateVirtualNetwork provisions a virtual network on a host.
func (c *Client) CreateVirtualNetwork(ctx context.Context, payload map[string]any) (*VirtualNetwork, error) {
	var out VirtualNetwork
	if err := c.doJSON(ctx, http.MethodPost, "/api/v1/networking/networks", payload, "", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// DeleteVirtualNetwork removes a managed virtual network by ID.
func (c *Client) DeleteVirtualNetwork(ctx context.Context, networkID string) error {
	return c.doJSON(ctx, http.MethodDelete, "/api/v1/networking/networks/"+networkID, nil, "", nil)
}

// CreateHostBond defines a Linux host link bond interface on a node.
func (c *Client) CreateHostBond(ctx context.Context, payload map[string]any) (*HostBond, error) {
	var out HostBond
	if err := c.doJSON(ctx, http.MethodPost, "/api/v1/networking/bonds", payload, "", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// DeleteHostBond destroys a host link bond by ID.
func (c *Client) DeleteHostBond(ctx context.Context, bondID string) error {
	return c.doJSON(ctx, http.MethodDelete, "/api/v1/networking/bonds/"+bondID, nil, "", nil)
}

// AllocateFloatingIP reserves a floating IPv4 address for a project.
func (c *Client) AllocateFloatingIP(ctx context.Context, projectID, networkID string, vmID *string) (*IpAllocation, error) {
	body := map[string]any{"virtual_network_id": networkID, "is_floating": true, "vm_id": vmID}
	var out IpAllocation
	if err := c.doJSON(ctx, http.MethodPost, "/api/v1/projects/"+projectID+"/ip-allocations", body, "", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// BindFloatingIP dynamically binds or unbinds a floating IP to/from a VM.
func (c *Client) BindFloatingIP(ctx context.Context, projectID, allocID string, vmID *string) (*IpAllocation, error) {
	var out IpAllocation
	path := fmt.Sprintf("/api/v1/projects/%s/ip-allocations/%s/floating", projectID, allocID)
	if err := c.doJSON(ctx, http.MethodPost, path, map[string]any{"vm_id": vmID}, "", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// ReleaseIPAllocation deletes an IPAM lease or floating IP.
func (c *Client) ReleaseIPAllocation(ctx context.Context, projectID, allocID string) error {
	return c.doJSON(ctx, http.MethodDelete, "/api/v1/projects/"+projectID+"/ip-allocations/"+allocID, nil, "", nil)
}

// CreateSecurityGroup creates a project firewall security group.
func (c *Client) CreateSecurityGroup(ctx context.Context, projectID, name string, rules []SecurityRule) (*SecurityGroup, error) {
	var out SecurityGroup
	path := "/api/v1/projects/" + projectID + "/security-groups"
	if err := c.doJSON(ctx, http.MethodPost, path, map[string]any{"name": name, "rules": rules}, "", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// ApplySecurityGroup syncs a security group onto a destination host node.
func (c *Client) ApplySecurityGroup(ctx context.Context, projectID, groupID, nodeID string) error {
	path := fmt.Sprintf("/api/v1/projects/%s/security-groups/%s/apply/%s", projectID, groupID, nodeID)
	return c.doJSON(ctx, http.MethodPost, path, map[string]any{}, "", nil)
}

// DeleteSecurityGroup removes a project security group.
func (c *Client) DeleteSecurityGroup(ctx context.Context, projectID, groupID string) error {
	return c.doJSON(ctx, http.MethodDelete, "/api/v1/projects/"+projectID+"/security-groups/"+groupID, nil, "", nil)
}

// ProvisionVM schedules creation of a managed VM.
func (c *Client) ProvisionVM(ctx context.Context, projectID string, spec ProvisionRequest, idemKey string) (*TaskAccepted, error) {
	var out TaskAccepted
	path := "/api/v1/projects/" + projectID + "/vms/provision"
	if err := c.doJSON(ctx, http.MethodPost, path, spec, idemKey, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// WaitTask polls a durable task URL until SUCCEEDED or FAILED.
func (c *Client) WaitTask(ctx context.Context, taskURL string, pollInterval time.Duration) (*TaskView, error) {
	for {
		var view TaskView
		if err := c.doJSON(ctx, http.MethodGet, taskURL, nil, "", &view); err != nil {
			return nil, err
		}
		if view.Status == "SUCCEEDED" {
			return &view, nil
		}
		if view.Status == "FAILED" || view.Status == "SUPERSEDED" {
			return &view, fmt.Errorf("task %s ended with status %s", view.ID, view.Status)
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(pollInterval):
		}
	}
}

// DeleteVM schedules deletion of a managed VM.
func (c *Client) DeleteVM(ctx context.Context, projectID, vmID, confirmName, policy string, generation int, idemKey string) (*TaskAccepted, error) {
	var out TaskAccepted
	path := fmt.Sprintf("/api/v1/projects/%s/vms/%s/delete", projectID, vmID)
	body := map[string]any{
		"confirmation":        confirmName,
		"disk_policy":         policy,
		"expected_generation": generation,
	}
	if err := c.doJSON(ctx, http.MethodPost, path, body, idemKey, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// CreateSnapshot schedules a VM snapshot creation.
func (c *Client) CreateSnapshot(ctx context.Context, projectID, vmID, name string, generation int, idemKey string) (*TaskAccepted, error) {
	var out TaskAccepted
	path := fmt.Sprintf("/api/v1/projects/%s/vms/%s/snapshots", projectID, vmID)
	body := map[string]any{"name": name, "expected_generation": generation}
	if err := c.doJSON(ctx, http.MethodPost, path, body, idemKey, &out); err != nil {
		return nil, err
	}
	return &out, nil
}
