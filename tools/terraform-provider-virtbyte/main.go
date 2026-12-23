package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
)

var version = "0.2.0"

// ProviderSchema describes supported Terraform resources exposed by virtbyte.
func ProviderSchema() map[string]any {
	return map[string]any{
		"provider": "virtbyte",
		"version":  version,
		"resources": []string{
			"virtbyte_vm",
			"virtbyte_network",
			"virtbyte_host_bond",
			"virtbyte_floating_ip",
			"virtbyte_security_group",
			"virtbyte_snapshot",
		},
	}
}

func main() {
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "version":
			fmt.Printf("terraform-provider-virtbyte %s (api=/api/v1)\n", version)
			return
		case "schema":
			enc := json.NewEncoder(os.Stdout)
			enc.SetIndent("", "  ")
			_ = enc.Encode(ProviderSchema())
			return
		case "ping":
			endpoint := os.Getenv("VIRTBYTE_ENDPOINT")
			token := os.Getenv("VIRTBYTE_TOKEN")
			if endpoint == "" || token == "" {
				fmt.Fprintln(os.Stderr, "set VIRTBYTE_ENDPOINT and VIRTBYTE_TOKEN")
				os.Exit(2)
			}
			_, status, err := NewClient(endpoint, token).Request(context.Background(), "GET", "/api/v1/projects", nil, "")
			if err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(1)
			}
			fmt.Printf("connected status=%d\n", status)
			return
		}
	}
	fmt.Println("Virtbyte Terraform Provider entrypoint; subcommands: version, schema, ping.")
}
