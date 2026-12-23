# Runbook: guest RAM telemetry for VM guests (design only, not executed)

Status: PROPOSAL. Today the panel shows "*" for the RAM of guests without guest telemetry: the Proxmox
value includes guest cache, so RAM alone yields at most an observation state, never a warning-grade verdict.
Placeholders: `<GUEST_OBJECT_ID>` (Proxmox object id like `<source>/qemu/<id>`), `<HOST_UUID>` (the Sentinel
host id inside that guest). No real values are stored in this repository.

## What it needs
1. A Sentinel agent running inside each target guest (already present for hosts that are in the fleet list).
2. A dedicated, scoped telemetry credential on the Hub: scope `bms:telemetry:read` only, opaque bearer
   `bms_` + 43 base64url characters. It is DIFFERENT from the fleet credential (`bms_fleet_`). Created by the
   hub owner; the BMS side only stores the file.
3. A private HTTPS origin on the hub with a verifiable certificate (ingress that serves only the route
   `GET /api/bms/v1/hosts/{host_id}/telemetry`).

## BMS config keys (outside Git, `/etc/bms/config.toml`, mode 0600 owner-readable only by the service)
```
[guest_telemetry]
source_id = "<distinct-source-id>"
origin = "https://<telemetry-origin>"        # bare HTTPS
token_file = "credentials/bms-telemetry-token"   # mode 0600
guest_memory_max_age = 180                   # 30..3600
[guest_telemetry.guest_hosts]
"<GUEST_OBJECT_ID>" = "<HOST_UUID>"          # explicit 1:1 mapping, lowercase UUID
```
BMS never matches guests to agents by name. Only the route above is called; redirects and env proxies are off;
responses are limited to 4 KiB.

## Rollout (owner approval per step)
1. Hub owner issues the telemetry credential and confirms the scope with one manual GET from the hub side.
2. Place the token file on the BMS container (mode 0600, owner = service user). Never print or commit it.
3. Add the `[guest_telemetry]` section with ONE guest first. Validate with the config loader as the service
   user (load only), then restart BMS in a maintenance window (restart is an operator action).
4. Expect in the panel: the guest's RAM loses the "*" and shows guest-measured used/available; the
   "Źródła danych" card lists the source; the detail panel source line reads guest telemetry. If the hub is
   unreachable or the sample older than `guest_memory_max_age`, the panel falls back to the labelled Proxmox
   value (UNKNOWN-grade), never to 0%/OK.
5. Wait one full `guest_memory_max_age` plus two intervals, then add the remaining guests.

## Failure modes to expect
401/403: polling stops, source UNKNOWN (`guest_telemetry_unauthorized`). 404 for a guest: that guest has no
data. Malformed body: no data for that guest and a WARNING on the check when others are fine.

## Rollback
Remove (or comment out) the `[guest_telemetry]` section, restart BMS (operator action). The panel returns to
the Proxmox fallback with the "*" marker. Delete the token file and have the hub owner revoke the credential.
Database content needs no change.
