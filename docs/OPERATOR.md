# BMS operator guide

Generic guide for running BMS (BlackServ Monitoring System). It contains no
environment-specific data: all hostnames, addresses, identifiers and credentials
shown here are placeholders. Keep real configuration and credentials outside Git.

Status: development preview (v0.1, pre-release). Read "Known limitations" before
relying on BMS for alerting.

## 1. What BMS does and does not do

BMS observes and reports. It is read-only towards the monitored infrastructure.

| Does | Does not |
|---|---|
| Probe services over HTTP(S) GET, TCP connect, DNS resolve, TLS handshake | Restart, repair, restore, reconfigure or update anything |
| Read Proxmox VE inventory, backup jobs, backup archives and tasks via HTTP GET | Run commands on hosts (no SSH, no shell, no subprocess) |
| Read Sentinel inventory via the scoped fleet GET route, configured read-only MCP tool or legacy GET routes, and scoped guest telemetry via GET | Depend on Sentinel, a central proxy or any AI service for basic checks |
| Store samples, incidents and a notification outbox in one SQLite file | Use Redis, queues or additional databases |
| Send Telegram messages and an external watchdog heartbeat (HTTPS POST) | Report missing data as OK — missing data is UNKNOWN or STALE |

Outbound requests are limited to configured read-only source probes, the Sentinel
MCP session and hosts_list call, Telegram delivery and the external watchdog ping.

## 2. Requirements

- Python 3.11 or newer (CI covers 3.11 and 3.13).
- About 100 MB RAM at runtime for a few dozen checks; a few MB of disk for the
  database (bounded by retention settings).
- Network reachability from the BMS host to every configured target.
- Optional read-only credentials (see section 5).

## 3. Install

Use a tagged release, never an unreviewed branch.

```sh
git clone --depth 1 --branch <tag> <repository-url> /opt/bms/releases/<tag>
cd /opt/bms/releases/<tag>
git rev-parse HEAD                      # record the full SHA
python3 -m venv venv
venv/bin/pip install .
venv/bin/pip freeze > requirements.lock # record what was installed
```

Optional self-test of the release on the target Python (use a throwaway venv):

```sh
python3 -m venv /tmp/bms-test && /tmp/bms-test/bin/pip install '.[test]'
/tmp/bms-test/bin/python -m pytest -q
```

Recommended layout:

| Path | Owner / mode | Content |
|---|---|---|
| `/opt/bms/releases/<tag>/` | root, 0755 | code + venv |
| `/opt/bms/current` | symlink | active release |
| `/etc/bms/config.toml` | root:bms 0640 | configuration (no secrets, only file paths) |
| `/etc/bms/credentials/` | bms:bms 0700, files 0600 | one secret per file |
| `/etc/bms/ca/` | root 0755, files 0644 | CA bundles for self-signed sources |
| `/var/lib/bms/` | bms:bms 0700 | SQLite database |

Release directory layout (one directory per release, never edited after it is built;
`<sha12>` is the first 12 characters of the tagged commit):

```text
/opt/bms/releases/<tag>-<sha12>/
  src/               checked-out tag (git archive of the tag)
  venv/              virtualenv with the release installed
  REVISION           one line: "<tag> <full sha>"
  requirements.lock  pip freeze of the venv
/opt/bms/current -> releases/<tag>-<sha12>   # the only thing a switch changes
```

Keep at least the previous release (the rollback target) and, ideally, one more.
Install dependencies with a constraints file so that a release does not change
its dependency set silently; compare `requirements.lock` with the previous
release before switching.

Run BMS as a dedicated unprivileged system user (`bms`, no login shell, no sudo).

## 4. Configuration

Start from `config.example.toml`. Unknown keys are rejected at start-up, so typos
fail loudly. Relative paths are resolved against the directory of the config file;
use absolute paths in production.

Validate a config without starting the service:

```sh
/opt/bms/current/venv/bin/python -c \
  "from pathlib import Path; from bms.config import load_settings; print(load_settings(Path('/etc/bms/config.toml')))" >/dev/null && echo valid
```

### 4.1 Global keys

| Key | Default | Meaning |
|---|---|---|
| `database` | required | SQLite file path |
| `concurrency` | 4 | parallel checks (1–16) |
| `scheduler_tick` | 1.0 s | scheduler loop period |
| `health_max_age` | 15 s | `/healthz` returns 503 if the scheduler loop is older than this |
| `sample_retention_days` | 7 | samples older than this are deleted |
| `sample_limit_per_check` | 25000 | max stored samples per check |
| `retention_interval` | 3600 s | how often retention runs |

### 4.2 Service checks (`[[services]]`, up to 256)

| Key | Notes |
|---|---|
| `check_id`, `object_id` | stable identifiers `[A-Za-z0-9_.:/-]` |
| `kind` | `http`, `tcp`, `dns` or `tls` |
| `host` | target host name or IP |
| `port` | required for `tcp` and `tls`; not allowed for `http` (put it in the URL) |
| `url` | `http` only; its host must equal `host`; no query, no credentials; redirects are not followed |
| `expected_status` | `http`, default 200 |
| `expected_text` | `http`, substring that must appear in the body (detects "200 with wrong content") |
| `expected_addresses` | `dns`, list of expected addresses |
| `ca_file` | pin a CA bundle for `tls`/`https` targets with a private CA |
| `interval` / `timeout` / `stale_after` | default 30 / 5 / 120 s; `timeout` <= `interval` <= ... and `stale_after` >= `interval + timeout`; timeout max 30 s |

TLS is always verified against the system trust store (or `ca_file`). A
self-signed certificate is reported as `tls_verification_failed`, not hidden.

Effective cadence: a check runs roughly every `interval` plus up to two scheduler
ticks. Size incident thresholds accordingly.

Limitations: no database-protocol checks; the HTTP probe cannot send a custom
`Host` header (virtual hosts behind a shared address must be probed by their own
name); public endpoints behind a bot challenge answer 403 to any plain client.

### 4.3 Incident policies (`[[incidents]]`)

| Key | Default | Meaning |
|---|---|---|
| `check_id` | required | service check this policy applies to |
| `failures` | 3 | consecutive failing samples before an incident opens (1–30) |
| `recoveries` | 2 | consecutive OK samples before it closes (1–30) |
| `dependencies` | `[]` | check IDs this one depends on; while a dependency has an open incident, this one is recorded as suppressed by it (one root alert, no storm) |
| `maintenance_until` | 0 | UNIX timestamp; incidents opened before it are suppressed, then released if still failing after the window |

Checks without a policy are shown in the panel but never open incidents and never
notify.

### 4.4 Proxmox VE source (`[proxmox]`, optional)

Needs an API token with read-only rights (an auditor-level role). BMS never
needs write privileges; do not grant them. Keys: `source_id`, `origin`
(HTTPS only), `token_id`, `token_file`, optional `ca_file`, `interval`,
`timeout`, `stale_after`, `guest_filesystem_enabled` (QEMU guest agent
`get-fsinfo`, opt-in), `backup_enabled`, `backup_timezone`, `backup_interval`,
`backup_timeout`, `backup_stale_after`, `backup_grace_seconds`.

If the token file is missing or unreadable, discovery and backups are UNKNOWN
with reason `source_credentials_unavailable`.

Machine policy: `expected_running` and `expected_offline` are lists of guest
VMIDs (QEMU or LXC). A listed guest gets that expected state from the file
(`expected_offline` means "stopped": stopped is EXPECTED_OFFLINE, running is
CRITICAL); the panel shows the policy as "konfiguracja" and refuses to change it
(HTTP 409). Unlisted guests keep the policy saved in the panel; the default
`pending` is UNKNOWN, never OK. A VMID in both lists is a configuration error.

Archive listing: Proxmox lists backup volumes only to tokens with VM.Backup and
Datastore.AllocateSpace (write-level). BMS keeps a read-only token, so without
those privileges each plan is judged from its vzdump task history (completed in
window = OK, failed = CRITICAL, missed = CRITICAL, still pending = UNKNOWN), the
archive is NOT_VERIFIED, and the dashboard shows one monitoring gap for it.

External daily vzdump (`[[proxmox.external_vzdump]]`): `job_id`, `window_start`,
`window_end` (UTC `HH:MM`, start before end), optional `node` and `storage`. A run
counts only if it starts inside the window and its task log shows a vzdump command
without `--node` (i.e. not started by the Proxmox scheduler) and, if set, with that
storage. Evaluated like a plan: completed, failed, overdue, missed. Earlier runs of
Proxmox plans are recognised by their scheduled minute and are not "unplanned";
whatever remains is listed as a monitoring gap and does not change the overall state.

### 4.5 Sentinel Hub source (`[sentinel]`, optional)

Keys: `source_id`, `origin` (HTTPS), `token_file`, optional `ca_file`,
`interval`, `timeout`, `stale_after`, `heartbeat_max_age`, `expected_online`,
`expected_offline`. Use a dedicated token that can read only the host list and
health endpoint. A Hub outage makes agent rows UNKNOWN/STALE; it never affects
service checks or Proxmox data.

For unattended fleet monitoring, set `inventory_transport = "fleet"` and use the dedicated private HTTPS ingress and a separate `bms_fleet_` bearer (43 URL-safe characters after the prefix). This mode issues only GET `/api/bms/v1/fleet`; it cannot read guest telemetry or invoke MCP. Provision the credential locally with restrictive file permissions; the Hub must have the matching SHA-256 digest configured.

The legacy transport reads `/healthz` and `/api/hosts`. Sentinel BS normally
disables the latter. For an authorized machine credential, set
`inventory_transport = "mcp"` and use the bare HTTPS origin serving `/mcp`.
BMS initializes a Streamable HTTP session, calls only `hosts_list` with
`verbose=false`, and closes its own session. It verifies TLS, rejects redirects
and ignores environment proxies. The source must accept a separately provisioned
credential with `sentinel:read` and no write scope. This scope may permit other
read operations at the Hub, so review the credential and network exposure before
activation. Do not reuse a personal OAuth token or the `bms_` guest telemetry
bearer. No credential is created by BMS. Verify actual permissions and the
live inventory from the BMS host before enabling the source. Missing credentials,
HTTP errors and invalid responses leave fleet state UNKNOWN. Independent source
checks continue.

### 4.5a Guest RAM telemetry (`[guest_telemetry]`, optional)

Scoped Sentinel BS API, separate source and check from `[sentinel]`
(contract: Sentinel BS `docs/BMS_TELEMETRY.md`). For every mapped guest BMS sends
`GET /api/bms/v1/hosts/{host_id}/telemetry` and nothing else.

Keys: `source_id`, `origin` (bare HTTPS, a verifiable certificate and hostname),
`token_file`, optional `ca_file`, `interval`, `timeout`, `stale_after`,
`guest_memory_max_age` (30–3600 s, default 180) and the table `guest_hosts`:
Proxmox object id -> Sentinel host UUID (lowercase) inside that guest. The mapping
is explicit and 1:1; BMS never matches guests to agents by name.

- Credential: dedicated opaque bearer `bms_` + 43 base64url characters, scope
  `bms:telemetry:read`, file mode 0600, outside Git. Another format is refused
  before any request. It is sent only to the route above and never logged or stored.
- Use a distinct source ID and a separate credential file. The fleet client
  rejects a scoped `bms_` bearer before connecting.
- Transport verifies the certificate chain and hostname against the system trust
  store or the configured CA file. The client rejects redirects, ignores
  environment proxies and limits the response to 4 KiB.
- Response: four flat fields — `memory_total_bytes`, `memory_available_bytes`,
  `os_name`, `telemetry_updated_at` (null = no data, never 0). The endpoint has no
  swap, so "Swap gościa" shows no data. An offline host returns its last stored
  sample; BMS judges it by `telemetry_updated_at` against `guest_memory_max_age`.
- Outcomes: 200 valid -> stored; 404 (unknown, unlisted, disabled, revoked host) or
  all-null -> that guest has no data; malformed body -> no data for that guest
  (check WARNING when others are fine); 401/403 -> polling stops, source UNKNOWN
  (`guest_telemetry_unauthorized`); network/5xx/redirect on every host -> UNKNOWN.
  In every non-fresh case the machine shows the labelled Proxmox fallback.

```toml
[guest_telemetry]
source_id = "example-guest-telemetry"
origin = "https://telemetry.example.invalid"
token_file = "credentials/bms-telemetry-token"
# ca_file = "credentials/telemetry-ca.pem"
guest_memory_max_age = 180
[guest_telemetry.guest_hosts]
"example-env/qemu/101" = "00000000-0000-0000-0000-000000000000"
```

For migration, move `guest_hosts` and `guest_memory_max_age` from `[sentinel]`
to `[guest_telemetry]`. Legacy mappings retain the labelled Proxmox fallback
until the scoped source is configured. Existing database schema and history
are compatible.

### 4.6 Notifications (optional)

- `[telegram]`: `token_file`, `chat_id_file`, `interval` (1–60 s), `timeout`,
  `max_attempts` (1–10). Messages are taken from the outbox; delivery is retried
  with back-off and honours rate-limit replies. An incident that recovers before
  its OPEN message was delivered is cancelled, not announced.
- `[watchdog]`: `ping_id_file` (UUID of an external heartbeat check), `interval`
  (60–3600 s). The ping is sent only when the scheduler is healthy and every
  configured check has a fresh sample, so a hung scheduler stops the heartbeat
  and the external service alerts. Configure the external check's grace period
  to at least two intervals.

#### Telegram message format (v0.4)

Plain text (no `parse_mode`, so names never need Markdown escaping), Polish, at
most 4096 characters (longer text is cut with `…`). Times use the panel's zone
(Europe/London). Fields come only from stored reason codes, the check id and the
inventory name — never tokens, chat ids, URLs or raw probe output.

| Event | Header | Lines |
|---|---|---|
| Critical incident | `🔴 KRYTYCZNY · BlackServ` | Obiekt, Przyczyna, Trwa (od …), Incydent `BMS-nnnnnn`, Zalecane, Kontrola · kod |
| Warning incident | `🟠 OSTRZEŻENIE · BlackServ` | same as critical |
| Recovery | `🟢 PRZYWRÓCONO · BlackServ` | Obiekt, Była przyczyna, Czas trwania (od … do …), Incydent, Działanie: brak wymaganych, Kontrola · kod |
| Channel test | `🔵 TEST · BlackServ` | formatter only (`format_test_message`); BMS has no live test-send path |

- *Obiekt* is the inventory name and kind (`app-vm (VM)`); without an inventory
  entry it falls back to the check's object id.
- *Przyczyna* reuses the panel's reason texts; an unknown code reads
  "Kontrola wykryła problem wymagający sprawdzenia." and keeps the raw code in
  the last line.
- *Trwa* / *Czas trwania* is measured from the first failing sample; a missing
  timestamp is shown as `nieznany`, never as zero.
- *Zalecane* is a read-only hint by reason family (service/probe, HTTP, TLS, DNS,
  backup, automation, Sentinel agent, usage, machine state); BMS never acts on it.
- Delivery semantics are unchanged: one OPEN and at most one RECOVERY per
  incident (outbox `UNIQUE(incident_id,event)`), exponential back-off and
  `retry_after` on 429, `UNCERTAIN` results are not resent, an incident that
  recovers before its OPEN is delivered is cancelled, and RECOVERY is sent only
  if OPEN was sent (or may have been).

#### Healthchecks (external watchdog) limitations

- BMS sends only a bare success ping (`POST hc-ping.com/<uuid>`, empty body).
  It does not use `/fail`, `/start`, exit codes or a log body, so Healthchecks
  knows only "alive / silent", never which check failed.
- Alerts about a silent BMS are written and sent by Healthchecks itself
  (its own integrations, including its Telegram integration). Their language
  (English) and layout are fixed by Healthchecks and cannot be changed by BMS;
  only the check name and description set in the Healthchecks UI appear in them.
  Name the check in Polish there if wanted (no hostnames if the project is shared).
- The ping UUID is a credential: it lives in `ping_id_file` (0600) and is never
  logged or shown in the panel.

### 4.6a Known gaps (`[[known_gaps]]`, optional)

`name`, `reason`, `close` (what would close it). Shown on the dashboard under
"Luki monitoringu" together with unconfigured sources. The overall state is the
worst state of what is monitored; gaps are counted next to it
("Sprawny · 3 luki monitoringu"). A real UNKNOWN (stale or failed observation)
still makes the overall state UNKNOWN.

### 4.7 Panel (`[panel]`, optional)

`username` and `password_file` (password at least 16 characters, one line).
Optional `public_origin` (bare `https://host[:port]`, no path): the public
address of the panel behind a reverse proxy. The policy form accepts a browser
`Origin` equal to it as well as the request's own origin; the CSRF token is
still required. Without this section only `/healthz` is served.

## 5. Credentials

- One secret per file, mode 0600, owned by the service user, outside Git.
- Never paste secrets into the config file, shell history, logs or tickets.
- Generate the panel password locally, e.g.
  `python3 -c "import secrets;print(secrets.token_urlsafe(24))" > panel-password`.
- Rotate a secret by replacing its file and restarting BMS.

## 6. Running

```sh
python -m bms --config /etc/bms/config.toml --bind 127.0.0.1 --port 8765
```

- Default bind is loopback. Binding to a non-loopback address is refused unless
  `[panel]` is configured and `--tls-cert`/`--tls-key` are given.
- Recommended access: keep loopback and use an SSH tunnel
  (`ssh -L 8765:127.0.0.1:8765 <bms-host>`), then open `http://127.0.0.1:8765/`.

Example systemd unit (adapt paths; drop a sandboxing directive only if the
container refuses it, and record that):

```ini
[Unit]
Description=BMS read-only monitoring
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=bms
Group=bms
WorkingDirectory=/var/lib/bms
ExecStart=/opt/bms/current/venv/bin/python -m bms --config /etc/bms/config.toml --bind 127.0.0.1 --port 8765
Restart=on-failure
RestartSec=10
TimeoutStopSec=20
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/bms
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
MemoryMax=300M

[Install]
WantedBy=multi-user.target
```

`Restart=on-failure` restarts BMS itself only.

## 7. Health and smoke checks

```sh
curl -s -w '\n%{http_code}\n' http://127.0.0.1:8765/healthz
```

Expected: HTTP 200, `"ok": true`, `configured_checks` equal to the number of
configured checks (+1 per enabled source poll). HTTP 503 means the scheduler loop
is not running or is late.

After deployment or upgrade:

1. `/healthz` returns 200.
2. Panel without credentials returns 401; with credentials all 8 sections return 200.
3. After two check intervals every configured check shows a read time.
4. Sources without credentials show "Brak danych" (UNKNOWN), never OK.
5. Restart the service: `/healthz` is 200 again and incidents are preserved
   (same incident, no duplicate notification).
6. Reboot the host or container: BMS starts without manual action.
7. Record tag, full SHA, Python version and `requirements.lock` hash.

`scripts/bms-smoke.py` (standard library only, GET requests only, never prints
the password) automates 1–2 for the v0.3 markup and also checks the CSP, the six
font files, the dashboard ring, the "NA ŻYWO" marker, headline, KPI rows, 24 h
strips and the Telegram/Watchdog state in Ustawienia. Exit code 0 = all PASS:

```sh
python3 scripts/bms-smoke.py --url https://127.0.0.1:8765 --server-name <panel-name> \
  --cafile /etc/bms/tls/panel.crt --password-file /etc/bms/credentials/panel-password --panel --channels
```

## 8. Panel

Polish UI, eight sections: Pulpit (dashboard), Maszyny, Kopie zapasowe, Usługi,
Sentinel, Automatyzacje, Zdarzenia, Ustawienia.

| State | Label | Meaning |
|---|---|---|
| OK | Sprawny | last read succeeded and met the contract |
| WARNING | Ostrzeżenie | degraded but working |
| MAINTENANCE | Konserwacja | reserved; not produced in v0.1 |
| CRITICAL | Krytyczny | failed check |
| UNKNOWN | Brak danych | no data, no source or no credentials — never assume healthy |
| STALE | Dane nieaktualne | last read older than `stale_after` |
| EXPECTED_OFFLINE | Planowo wyłączony | intentionally off (policy or disabled job) |

The dashboard lists objects needing attention first, with reason and read time.
An empty table means "no data", not "healthy". Timestamps are shown in a fixed
time zone (see Known limitations).

Panel v0.3 layout (server-rendered HTML/CSS and inline SVG, no JavaScript):

- Dashboard: status ring (OK / to watch / critical / no-data arcs, OK count in
  the middle), live marker (green only while the scheduler writes), headline
  ("Wszystko działa", "N problemów", "N do obserwacji" or "N bez danych"),
  problems first, then one card with Maszyny / Kopie zapasowe / Usługi /
  Automatyzacje and a 24 h strip each, one "Do obserwacji" card with a 24 h
  sparkline per resource at or above 80 %, the top 4 resource usages, and one
  row linking to the monitoring gaps (listed in Ustawienia).
- Resource thresholds (CPU, RAM, disk, storage): WARNING (amber) from 80 %,
  CRITICAL (red) from 90 %. A threshold never hides a CRITICAL policy result or
  a missing policy (UNKNOWN).
- VM (QEMU) RAM comes from Proxmox (`mem`, derived from the balloon driver's
  free memory) and includes the guest page cache. No read-only endpoint
  (PVEAuditor, VM.GuestAgent.Audit) exposes the guest's MemAvailable, so VM RAM
  is labelled "RAM (Proxmox, z cache)" / "RAM*" and on its own gives at most
  WARNING, never CRITICAL. LXC and node RAM exclude the cache and use the full
  thresholds.
- Guest memory (when `[guest_telemetry] guest_hosts` maps the guest): for a Linux
  guest with a fresh Sentinel measurement (telemetry sample and BMS poll both
  younger than `guest_memory_max_age`), RAM state uses the memory pressure
  indicator `100 * (1 - MemAvailable / MemTotal)` with the full 80/90 %
  thresholds, so reclaimable page cache is not pressure but low MemAvailable can
  be CRITICAL. Details show three separate rows: "RAM gościa (presja)", "Swap
  gościa" (display only, never changes the state; "brak swapu w gościu" when
  SwapTotal is 0) and "RAM (Proxmox)" (informational). When the guest data is
  missing, stale, not from Linux or the Hub is unavailable, the Proxmox value is
  shown as "RAM Proxmox (zastępczo)" with the reason and the note that it is not
  confirmed guest memory pressure; for a VM it stays capped at WARNING. The 24 h
  strip judges each stored sample with the guest pressure measured within
  `guest_memory_max_age` before it (`object_samples` section `guest_memory`, no
  schema change), else with the capped Proxmox value. RAM thresholds affect the
  panel state only; they do not open incidents or send Telegram alerts.
- Trend cards state the real length of the stored history ("od 18 min",
  "od 3 godz.", "od 24 h"); under 1 h they say "Za mało danych", and the part of
  the 24 h axis before the first reading is shaded as having no data.
- 24 h strips: one bar per hour, colour = worst stored state in that hour.
  An hour without samples is grey ("brak próbek"), never green. Machine samples
  are judged with today's expected-state policy. Strips, rings and sparklines
  carry an `aria-label` in words.
- Fonts (Inter, JetBrains Mono, SIL OFL 1.1) are served by BMS itself from
  `/static/fonts/` (public, allow-listed file names). CSP adds only
  `font-src 'self'`.

Panel v0.7 additions:

- Machine detail: one "Zasoby" block. Each resource (CPU, RAM, Dysk; storage
  shows "Zajęte") is one card with its value, meter with threshold ticks,
  24 h trend, absolute figures, a source note where the value is not plain
  guest data (for example "RAM z cache" for a VM measured by Proxmox, or the
  Proxmox fallback with its reason) and, from 80 %, a sparkline. The
  thresholds are stated once below the cards. Identity fields (state, reason,
  identifier, actual and expected state, uptime, read time) sit in a separate
  list and do not repeat resource values. Precise one-decimal values are in the
  meter's `title` / `aria-label`.
- Settings, card "Powiadomienia": besides the channel state it shows two
  read-only counters taken from the notification outbox:
  "Nieudane powiadomienia" (state FAILED: the send ended with a non-retryable
  error and will not be retried) and "Dostarczenie niepewne" (state UNCERTAIN:
  it is not known whether the message arrived; it is not resent). A counter
  above zero is amber. If the outbox cannot be read the card shows "brak
  danych", never 0. The counters do not resend, retry or clear anything; old
  alerts stay unsent by design. Investigate such rows from the database
  (read-only) and the journal.
- Touch targets: the machine-table name links are at least 44 px high.

Panel writes are limited to local BMS settings and expected-state policies.
Forms require authentication, CSRF protection and a same-origin check. The
explicit Telegram test sends a message to the configured channel. No panel
form modifies a monitored machine.

## 9. Data, retention and backup

- All state lives in the SQLite file in `database`.
- Samples are pruned by age and per-check limit. Per-object history for the
  panel (`object_samples`, schema 7: machine state and CPU/RAM/disk percent,
  judged backup and automation states) is kept for at most 2 days. Incidents, events and outbox
  rows are not pruned yet (they grow slowly with incident count).
- Back up the database with SQLite's online backup API while BMS runs, e.g.
  `sqlite3 /var/lib/bms/bms.sqlite3 ".backup '/var/backups/bms/bms-<UTC>.sqlite3'"`
  followed by `sqlite3 <copy> 'PRAGMA integrity_check'` (expect `ok`). A
  dedicated `python -m bms.maintenance backup|verify` command is pending review
  and is not part of this release until merged.
- Restore: stop BMS, copy a verified backup to the `database` path (owner `bms`,
  mode 0600), start BMS, check `/healthz`.

## 10. Upgrade and rollback

Upgrade:

1. Back up and verify the database.
2. Install the new tag into a new release directory (section 3).
3. Validate the config with the new release.
4. Switch the symlink atomically:
   `ln -sfn /opt/bms/releases/<new> /opt/bms/current.new && mv -T /opt/bms/current.new /opt/bms/current`.
5. Restart BMS and run the smoke checks (section 7).

Rollback:

1. Stop BMS and back up the database.
2. Point `/opt/bms/current` back to the previous release.
3. If the new release raised the schema version (`PRAGMA user_version`), restore
   the pre-upgrade verified backup. Schema 7 (v0.3) only adds `object_samples`;
   to return to a schema-6 release without losing newer data, stop BMS and run
   `DROP TABLE object_samples; PRAGMA user_version=6;` on the database instead.
4. Start BMS and run the smoke checks.

Scripted switch with automatic rollback (recommended for releases that do not
change the schema, such as a panel-only release). An operator-owned script, kept
outside Git, does the following as root:

1. stop `bms`;
2. switch the `current` symlink atomically to the new release
   (`ln -sfn <new> /opt/bms/current.new && mv -T /opt/bms/current.new /opt/bms/current`);
3. start `bms`;
4. run a read-only check script up to 8 times, 4 s apart: `/healthz` 200 with the
   scheduler OK, 401 without credentials, the eight panel sections answer 200
   using the configured panel credentials (never printed);
5. if no attempt passes: stop `bms`, switch the symlink back to the previous
   release, start `bms` and run the same checks again, then report
   "ROLLBACK OK" or "ROLLBACK CHECK FAILED".

Manual rollback is the same two commands: point the symlink at the previous
release directory (step 2 above) and `systemctl restart bms`, then re-run the
checks. Rollback never touches the database, configuration, credentials,
thresholds or CSP. When the schema version did not change (compare
`PRAGMA user_version` before and after) no database restore is needed.

Abort criteria: `/healthz` not 200 after 2 minutes, repeated restarts in the
first 10 minutes, memory far above baseline, or any side effect on a monitored
system.

BMS changes nothing outside its own host, so there is no infrastructure rollback.

## 11. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| Start-up error "unknown configuration keys" | typo or unsupported key | fix the config; compare with `config.example.toml` |
| "Non-loopback access requires authenticated panel and TLS" | non-loopback `--bind` without panel or TLS | use loopback + SSH tunnel, or provide both |
| `/healthz` 503 | scheduler stalled or late | check logs and CPU; restart BMS |
| A whole tab shows "Brak danych" | source not configured or token file unreadable | check the section and file mode/owner |
| `tls_verification_failed` | untrusted or mismatching certificate | pin the issuing CA with `ca_file`, or fix the certificate |
| `http_status_mismatch` 403 on a public URL | bot challenge or WAF | probe the origin instead, or allow the monitor at the edge |
| `http_content_mismatch` | 200 but expected text missing | the service answers but with wrong content |
| No Telegram messages | no `[incidents]` policy for the check, or delivery failing | add a policy; check the Settings section |

Logs contain lifecycle lines, check IDs and exception types only — never URLs
with secrets, tokens or response bodies.

## 12. Known limitations (v0.1)

- Per-object problems from Proxmox (machine state, backup target) and Sentinel
  agents are shown in the panel but do not open incidents, so they do not send
  Telegram alerts. Only service checks with a policy alert.
- Maintenance is only a static timestamp per incident policy; there is no
  maintenance state or schedule in the panel.
- No CPU/RAM/disk thresholds.
- Incidents, events and outbox rows are not pruned.
- No automation (cron/systemd timer) adapter; automation is UNKNOWN unless a
  verified source is added.
- Backup jobs without a job identifier cannot be attributed; backup integrity
  and restore tests are always NOT_VERIFIED.
- No database-protocol checks; no custom `Host` header for HTTP checks.
- Panel timestamps use a fixed time zone set in code.

### Local operator settings

The authenticated Settings page stores local overrides in the BMS SQLite
metadata table. Check profiles can change polling intervals within their
existing timeout and freshness bounds, incident confirmation counts,
dependencies and maintenance end times (UTC). The page also controls sample
retention and expected states for freshly observed Sentinel agents. Policies
fixed in the configuration file remain fixed. Invalid dependencies, cycles,
unknown checks and invalid timing are rejected. Settings survive restart.
Check targets, credentials, TLS trust and notification destinations remain in
the protected local configuration. Changes never modify monitored systems.

The Telegram test button sends one real test message after an explicit
operator action. It is rate limited to one attempt per minute. A successful
response confirms transport acceptance only. Verify receipt separately.
The watchdog status remains read-only. Back up the database before upgrades
and verify rollback compatibility with the prior release.
