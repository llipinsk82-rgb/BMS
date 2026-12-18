# BlackServ Monitoring System (BMS)

Independent, read-only monitoring for virtual machines, containers, backups, services and scheduled work.

**Development preview:** not ready for production. No automatic repair, restore, restart or administrative execution is included.

Create a consistent private database backup for the existing backup system to collect:

```bash
python -m bms.maintenance backup --database /var/lib/bms/bms.sqlite3 --output /var/backups/bms/bms-YYYYMMDD.sqlite3
python -m bms.maintenance verify --database /var/backups/bms/bms-YYYYMMDD.sqlite3
```

The output path must be new. Backup creation uses SQLite's online backup API, mode `0600`, an integrity check, schema verification and an atomic rename. Restore remains an explicit operator action: copy a verified backup to an isolated path, open it with the matching BMS release, then follow the deployment rollback procedure.

Public source contains only generic implementation, synthetic fixtures and CI. Runtime configuration, credentials, infrastructure inventory and operator records remain private. Store runtime credentials in protected local files, never in Git.
