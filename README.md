# BlackServ Monitoring System (BMS)

Independent, read-only monitoring for virtual machines, containers, backups, services and scheduled work.

**Development preview:** not ready for production. No automatic repair, restore, restart or administrative execution is included.

Create a consistent private database backup for the existing backup system to collect:

```bash
python -m bms.maintenance backup --database /var/lib/bms/bms.sqlite3 --output /var/backups/bms/bms-YYYYMMDD.sqlite3
python -m bms.maintenance verify --database /var/backups/bms/bms-YYYYMMDD.sqlite3
```

The output path must be new. Backup creation uses SQLite's online backup API, mode `0600`, an integrity check, schema verification and an atomic rename. Restore remains an explicit operator action: copy a verified backup to an isolated path, open it with the matching BMS release, then follow the deployment rollback procedure.

## Panel notes (v0.7.2)

- Machine detail shows a single "Zasoby" block (value, meter, trend, absolute figures and source notes per resource; thresholds stated once).
- Settings shows read-only counters of failed ("Nieudane powiadomienia") and uncertain ("Dostarczenie niepewne") notifications. They never resend anything.
- Releases live in `/opt/bms/releases/<tag>-<sha12>/` (`src`, `venv`, `REVISION`, `requirements.lock`); `/opt/bms/current` is a symlink switched atomically. Rollback means pointing the symlink back to the previous release and restarting. See `docs/OPERATOR.md`, sections 3, 8 and 10.

Public source contains only generic implementation, synthetic fixtures and CI. Runtime configuration, credentials, infrastructure inventory and operator records remain private. Store runtime credentials in protected local files, never in Git.
