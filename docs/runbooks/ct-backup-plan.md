# Runbook: Proxmox backup plan for the BMS container (design only, not executed)

Status: PROPOSAL. Nothing here has been run. Every step is an operator action on the Proxmox host,
performed by the owner after explicit approval. BMS itself never creates, edits or runs backup jobs.
Placeholders: `<BMS_CT>` (guest id), `<NODE>`, `<STORAGE>`; no real values belong in this repository.

## Why
The panel's Backups tab warns that the BMS container has no Proxmox backup plan. The SQLite file is
already backed up daily by `bms-backup.timer` onto the same guest, which does not survive loss of the
guest or its disk. A host-level vzdump of the container adds the OS, the release directories and `/etc/bms`.

## Least-privilege expectations
- Plan creation is done by the owner with an interactive admin session (GUI or shell on the host), once.
- The BMS monitoring token stays read-only (auditor-level). Do NOT add `VM.Backup` or
  `Datastore.AllocateSpace` to it. Without them BMS judges the plan from vzdump task history and shows the
  archive as NOT_VERIFIED (see OPERATOR.md 4.4). This is accepted.
- The backup storage must not be the container's own disk. Prefer a different physical device or a
  remote target. Mode `snapshot` (LXC on a snapshot-capable storage) or `suspend` otherwise; never `stop`
  for the monitor without agreeing a gap, because a stopped BMS means no alerts.

## Plan parameters (suggested)
| Item | Value |
|------|-------|
| Selection | guest `<BMS_CT>` only, node `<NODE>` |
| Storage | `<STORAGE>` (not local to the guest) |
| Schedule | daily, off-peak, away from the 02:30 UTC in-guest DB backup and from other plans |
| Mode | snapshot |
| Compression | zstd |
| Retention | keep-daily 7, keep-weekly 4, keep-monthly 3 (adjust to storage; never "keep all") |
| Notification | none from Proxmox; BMS reports the plan state |
| Enabled | yes |

## Steps for the owner
1. Check free space on `<STORAGE>` for about 3x the guest used size.
2. Create the plan with the parameters above (GUI: Datacenter > Backup > Add).
3. Run it once manually ("Run now"); wait for task status OK.
4. Confirm in the Proxmox task log that the archive exists and its size is plausible.
5. Wait for the next BMS poll (`backup_interval`, default 300 s). Expected panel result: the warning
   "no Proxmox backup plan" for the BMS container disappears; the plan row shows OK after a completed run
   in its window. Archive presence stays "not verified" with the read-only token (one monitoring gap, known).
6. Record plan id and first-run time in the private ledger (not in Git).

## Test restore to a scratch container (must be done before trusting the plan)
1. Pick an unused guest id `<SCRATCH_CT>` and a storage with room. Never reuse `<BMS_CT>`.
2. Restore the archive to `<SCRATCH_CT>` with networking disconnected or on an isolated bridge, and with
   "start after restore" OFF. A second BMS instance on the production network could send duplicate alerts.
3. Start it isolated. Verify: `bms-backup` DB verify passes on the restored copy (`python -m bms.maintenance verify`),
   `/etc/bms` and release directories are present with expected modes, the service starts only with its
   alerting credentials removed or the Telegram section disabled in a scratch config copy.
4. Record elapsed time (the observed RTO) and archive age (RPO).
5. Destroy `<SCRATCH_CT>` after the test (owner action; not scripted by BMS).

## Rollback of the plan itself
Disable or delete the plan in Proxmox. No BMS change is needed; the panel returns to the "no plan" warning.

## Risks
Snapshot backup briefly freezes IO; schedule away from the 5-minute check bursts is not required but
avoid overlap with the DB backup timer. A full backup storage makes the plan fail; BMS will show the plan CRITICAL.
