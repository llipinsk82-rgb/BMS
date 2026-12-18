# ADR-001: BMS architecture as implemented

- Status: Accepted (describes the code on `main` at schema version 6)
- Date: 2026-12-17
- Scope: stage BMS-02. Documents the architecture as it **is**, not as the design
  intent wished it to be. Section 11 lists every known mismatch.
- This document is generic. It contains no hostnames, addresses, machine IDs or
  inventory. Deployment-specific facts are kept outside the repository.

## 1. Context

BMS answers three questions for one operator: is everything working, what exactly is
not working, and does it need manual intervention. It is read-only towards
infrastructure: it reads, evaluates, stores and notifies. It never repairs, restarts,
restores or reconfigures anything, and v1 contains no code path that could.

Design intent (private design spec v0.1) proposed: Python, a light web framework,
SQLite, one application process, systemd, no Redis/queues/extra databases, no AI, an
external watchdog, Telegram as the only alert channel, and a 1 vCPU / 512 MB budget.
Most of that has been followed. Where the code differs, the code is what this ADR
records.

## 2. Decision: stack actually used

| Layer | Choice | Where |
|---|---|---|
| Language | Python >= 3.11 (CI: 3.11 and 3.13) | `pyproject.toml`, `.github/workflows/ci.yml` |
| Runtime dependencies | `fastapi`, `uvicorn`, `httpx` — nothing else | `pyproject.toml` |
| Storage | SQLite via the standard-library `sqlite3`, WAL journal, `PRAGMA user_version` migrations | `bms/storage.py` |
| Config | One TOML file (`tomllib`), strict key whitelist, frozen dataclasses with validation | `bms/config.py` |
| Web | FastAPI, server-rendered HTML strings with inline CSS; no JavaScript, no templates engine, no SPA | `bms/web.py`, `bms/panel.py` |
| HTTP clients | `httpx.AsyncClient` for sources and probes; `http.client` (stdlib) for Telegram and watchdog | `bms/adapters/*`, `bms/services.py`, `bms/delivery.py` |
| Alerting | Telegram Bot API (`sendMessage`) | `bms/delivery.py` |
| External watchdog | Healthchecks.io-style ping (`hc-ping.com/<uuid>`) | `bms/delivery.py` |
| Tests | `pytest`, synthetic fixtures and mock transports only | `tests/` |

Not used: Redis, message brokers, ORMs, Alembic, Celery, JavaScript frameworks,
metric databases, AI/LLM, paid APIs, new agents on monitored machines.

## 3. Process model

```mermaid
flowchart LR
  subgraph P[One OS process: uvicorn, workers=1, one asyncio loop]
    L[FastAPI lifespan] --> S[Scheduler task]
    L --> T[Telegram worker task]
    L --> W[Watchdog worker task]
    H[HTTP handlers: /healthz, panel]
  end
  S -->|probe| A[Adapters / probes]
  S -->|write| D[(SQLite WAL)]
  T -->|claim/finish| D
  H -->|read, expected-state write| D
  T -->|HTTPS| TG[Telegram]
  W -->|HTTPS ping| HC[External watchdog]
```

- Entry point: `python -m bms --config <file> [--bind] [--port] [--tls-cert --tls-key]`
  (`bms/__main__.py`). Default bind is loopback. A non-loopback bind is refused unless
  the panel is configured **and** TLS cert/key are given. `proxy_headers=False`,
  access log off, OpenAPI/docs endpoints disabled.
- Exactly one process and one event loop. The FastAPI lifespan starts the scheduler
  and, if configured, the Telegram and watchdog workers as asyncio tasks, and stops
  them together on shutdown.
- **Scheduler** (`bms/scheduler.py`): ticks every `scheduler_tick` (default 1 s).
  Per tick: reap finished tasks (a failed DB write re-raises and fails the scheduler),
  start due checks up to `concurrency` (default 4, max 16), never two runs of the same
  check, reschedule at `interval + jitter (<= min(1 s, 5 % of interval))`, run sample
  retention every `retention_interval`, write `metadata.scheduler_heartbeat`.
- Each probe runs under `asyncio.wait_for(timeout)`. Timeout -> `UNKNOWN/probe_timeout`;
  any other exception -> `UNKNOWN/probe_error`, logged by exception **type** only.
- **Health** (`GET /healthz`): 200 only when the scheduler is running, not failed,
  wrote within `health_max_age`, and no task overran its timeout plus slack; else 503.
- SQLite calls are synchronous inside the event loop; each opens a short-lived
  connection (2 s busy timeout). Telegram and watchdog sends run in a worker thread
  (`asyncio.to_thread`).
- No systemd unit, packaging or deployment script exists in the repository yet
  (stage BMS-09).

## 4. SQLite schema v6

Migrations are linear, each in one `BEGIN IMMEDIATE` transaction, keyed on
`PRAGMA user_version`. A database newer than the code is refused. `foreign_keys=ON`
for every connection.

| Ver | Table | Purpose |
|---|---|---|
| 1 | `checks(check_id PK, object_id, interval, timeout, stale_after)` | Registered check definitions. `object_id` of a check cannot be reassigned. |
| 1 | `current_state(check_id PK→checks, state, reason, observed_at, metrics JSON)` | Latest result per check; an older observation never overwrites a newer one. |
| 1 | `samples(id, check_id→checks, state, reason, observed_at, metrics JSON)` | Raw history. Retention: `sample_retention_days` (default 7) **and** `sample_limit_per_check` (default 25 000). |
| 1 | `metadata(key PK, value)` | `scheduler_heartbeat`. |
| 2–3 | `inventory(object_id PK, source_id, kind, name, observed_at, available, expected_state, actual_state, metrics JSON)` | Discovered objects. `expected_state ∈ pending/running/stopped/any` (operator policy, default `pending`). Missing objects are marked `available=0`, never deleted. |
| 2 | `source_state(source_id PK, last_attempt, last_success, available)` | Per-source reachability; drives UNKNOWN for dependent rows. |
| 4 | `backup_snapshot(source_id, plan_id, vmid, observed_at, payload JSON)` PK(source_id, plan_id, vmid) | Latest complete backup assessment per target; replaced atomically per poll. |
| 5 | `incident_tracker(check_id PK, last_observed, failures, recoveries, first_failure, active_id, last_state)` | Debounce counters. |
| 5 | `incidents(id, check_id, opened_at, last_seen_at, closed_at, state, reason, suppressed_by)` | At most one open incident per check (partial unique index). |
| 5 | `incident_events(id, incident_id, at, event, state, reason)` | Append-only `OPEN` / `CHANGE` / `RECOVERY` log. |
| 5 | `notification_outbox(id, incident_id, event, created_at, state, attempts, next_attempt)` UNIQUE(incident_id, event) | Durable delivery queue. |
| 6 | `agent_snapshot(source_id, host_id, observed_at, payload JSON)` PK(source_id, host_id) | Latest Sentinel agent list; replaced atomically per poll. |

Snapshot writes (`apply_inventory`, `apply_backup_snapshot`, `apply_agent_snapshot`)
reject an `observed_at` not newer than the source's `last_attempt`, so a late result
cannot override a later "source unavailable".

There are no tables for maintenance windows, dependency edges, aggregates or
configuration; those live in the TOML file or do not exist (section 11).

## 5. Adapter contract

A check is a pair `(CheckSpec, probe)` registered with the scheduler
(`bms/runtime.py: build_scheduler`).

- `CheckSpec(check_id, object_id, interval, timeout, stale_after)`: stable IDs match
  `[A-Za-z0-9_.:/-]{1,128}`; `timeout <= interval`; `stale_after >= interval + timeout`.
- `probe: async () -> Observation`.
- `Observation(state: State, reason, metrics, observed_at)`:
  - `reason` is a stable code `[a-z][a-z0-9_]{0,63}`, never raw text or logs;
  - `metrics`: at most 32 keys, each a finite number or `null`;
  - `observed_at` is a UTC epoch timestamp, not in the future.

Rules every adapter follows:

1. **Read-only.** Only `GET` (sources, HTTP probes), TCP/TLS connect, DNS resolve.
   No write endpoints are wrapped anywhere.
2. **Fixed destination.** Origins are bare `https://host[:port]`; no userinfo, path,
   query or fragment. No redirects (`follow_redirects=False`), no environment proxies
   (`trust_env=False`), TLS verification always on, optional explicit CA file.
3. **Bounded.** Response caps: Proxmox 4 MiB, Sentinel 2 MiB, HTTP probe 256 KiB,
   Telegram 64 KiB. Source timeouts <= 30 s (backups <= 120 s). Row-count limits on
   every list.
4. **Sanitised failures.** Adapter errors become a stable reason code; exception text,
   URLs and credentials are never logged or stored.
5. **Missing data is UNKNOWN or STALE**, never OK or 0. A source failure calls
   `store.mark_source_unavailable(source_id)` and returns `UNKNOWN`; dependent rows
   then render UNKNOWN while keeping their last value as `last_*`.
6. **Credentials** are read per call by `runtime.read_secret()`: a regular file, not a
   symlink, mode without group/other bits, 1–4096 bytes, no whitespace. Failure ->
   `UNKNOWN/source_credentials_unavailable`.
7. **Independence.** Each source is its own check. Proxmox discovery, backups and
   service probes do not depend on Sentinel, a hub, a proxy or the panel.

Implemented adapters:

| Check | Source / module | Result |
|---|---|---|
| `<source>/discovery` | Proxmox `GET cluster/resources`; optional QEMU guest-agent `get-fsinfo` for the root filesystem (opt-in) — `adapters/proxmox.py`, `discovery.py` | Inventory of node/qemu/lxc/storage with CPU, memory, disk metrics. Object ID: `<source>/<kind>/<vmid>` or `<source>/storage/<node>/<name>`. |
| `<source>/backups` | Proxmox `cluster/backup`, `nodes/<n>/storage/<s>/content`, `nodes/<n>/tasks` — `adapters/backup_inventory.py`, `backup_poll.py`, `backup_schedule.py` | One row per (plan, VMID): job outcome, archive, integrity, restore, due time. Dynamic selectors (`all`, `pool`, `exclude`) -> `UNKNOWN/backup_selector_unknown`. |
| per service | `services.py`: `http` (status + required body text), `tcp`, `dns` (optional expected addresses), `tls` (verified chain, expiry) | OK / WARNING / CRITICAL / UNKNOWN per check. |
| `<sentinel source>` | Sentinel hub `GET /healthz` then `GET /api/hosts` — `adapters/sentinel.py` | Agent list; per-agent state from explicit `expected_online`/`expected_offline` policy. |
| (none) | `automation.py: evaluate_job` | Pure evaluator only. **No source is wired**; the Automation tab says so. |

## 6. State model

`bms/models.py: State` has **seven** values, not five:

| State | Produced when | Counts as |
|---|---|---|
| `OK` | Fresh result meets the expectation | healthy |
| `WARNING` | Non-critical degradation (implemented: TLS certificate expires in <= 30 days) | failure (debounced) |
| `CRITICAL` | Confirmed failure: service down/timeout/wrong content, TLS invalid or <= 7 days, unexpected machine state, backup failed/missing/overdue, expected-online agent offline | failure (debounced) |
| `UNKNOWN` | No observation, source unavailable, unparseable or ambiguous evidence, no policy yet (`policy_pending`) | neither failure nor recovery |
| `STALE` | Last observation older than `stale_after` (or in the future) — computed at read time | neither |
| `EXPECTED_OFFLINE` | Stopped machine whose policy is `stopped`/`any`; disabled backup plan or job; revoked or expected-offline agent | neither |
| `MAINTENANCE` | Defined and labelled in the UI, but **no code path produces it** | — |

Rules:

- Freshness is evaluated on read (`Store.current`, `Store.backups`, panel helpers), so a
  hung scheduler shows STALE rather than a frozen OK.
- New machines start with `expected_state=pending` -> `UNKNOWN/policy_pending` until
  the operator chooses a policy in the panel. A machine that disappears and reappears
  is reset to `pending`.
- Backup integrity and restore are always `NOT_VERIFIED`: an archive's presence is not
  proof that it can be restored.
- Dashboard roll-up (`panel.summary_state`): CRITICAL > WARNING > UNKNOWN > STALE > OK;
  an empty group is UNKNOWN, never OK.

## 7. Incident and outbox flow

Incidents exist only for checks that have an explicit `[[incidents]]` policy
(`check_id`, `failures`=3, `recoveries`=2, `dependencies`, `maintenance_until`).
`apply_observation` runs **in the same SQLite transaction** as the `current_state`
write, and only when that observation became current.

```
observation ─► WARNING/CRITICAL: failures+=1, recoveries=0
               │  failures >= threshold and no open incident ─► INSERT incident, event OPEN
               │  open incident, state/reason changed        ─► event CHANGE
               │  not suppressed ─► enqueue OPEN   | suppressed ─► OPEN entry -> HELD
             ► OK: recoveries+=1, failures=0
               │  recoveries >= threshold ─► close incident, event RECOVERY
               │     OPEN was SENT/UNCERTAIN/SENDING ─► enqueue RECOVERY
               │     otherwise                       ─► cancel pending OPEN (no notification)
             ► UNKNOWN/STALE/EXPECTED_OFFLINE: reset counters; OPEN entry -> HELD
               (no-data is never a recovery)
```

- **Dedup key** = `check_id`: one open incident per check, enforced by a partial unique
  index; one outbox row per `(incident, event)`.
- **Suppression** (`suppressed_by`): `maintenance` while `maintenance_until > now`, or
  the ID of an explicitly declared dependency that has an open incident with a fresh
  `CRITICAL` state. Absent dependency data never suppresses. Dependencies are validated
  as existing, acyclic, at most 16.
- **Outbox states**: `PENDING`, `RETRY`, `SENDING`, `SENT`, `FAILED`, `UNCERTAIN`,
  `HELD`, `DEFERRED`, `CANCELLED`. At most 1000 rows in `PENDING/RETRY/SENDING`;
  overflow goes to `DEFERRED`, never dropped.
- **Delivery** (`delivery.Outbox`): one row per worker pass (`interval` default 5 s).
  `claim` re-checks at send time: an `OPEN` is sent only if the incident is still open,
  the current state is fresh WARNING/CRITICAL and not suppressed; a `RECOVERY` only if
  its `OPEN` was `SENT`/`UNCERTAIN`, and it is deferred to the end of maintenance.
  Retries back off `5·2^(n-1)` s up to 900 s, honouring Telegram `retry_after`;
  after `max_attempts` (default 6) -> `FAILED`.
- **Crash safety**: on start, `SENDING` rows become `UNCERTAIN` (never blindly resent).
  An uncertain outcome is never resent, so a message can be lost rather than
  duplicated; exactly-once delivery is not promised.
- **Watchdog** pings only if the scheduler is healthy and every configured check has a
  non-stale observation; it is never sent from an independent timer.

## 8. Rescue event contract (documented only)

BlackServ Rescue is a separate, future project. **BMS v1 implements no webhook, broker,
event export, executor or repair policy.** The contract below is a documented
read-model that a future consumer could derive from existing tables, read-only.

Event, version 1 (JSON object, no secrets, no raw logs, no credentials):

| Field | Type | Derived from (schema v6) |
|---|---|---|
| `schema_version` | int, `1` | constant |
| `event_id` | int | `incident_events.id` |
| `incident_id` | string `BMS-NNNNNN` | `incident_events.incident_id` |
| `object_id` | string | `checks.object_id` via `incidents.check_id` |
| `check_type` | string | `check_id` (no separate type column exists) |
| `event` | `OPEN`/`CHANGE`/`RECOVERY` | `incident_events.event` |
| `old_state` | State or `null` | previous `incident_events.state` for the incident (`null` for OPEN) |
| `new_state` | State | `incident_events.state` |
| `severity` | `warning`/`critical`/`info` | from `new_state`; `RECOVERY` -> `info` |
| `observed_at` | RFC 3339 UTC | `incident_events.at` |
| `summary` | stable reason code | `incident_events.reason` |
| `dependency_ids` | list of check IDs | the policy's `dependencies` (config, not stored) |
| `suppressed_by` | string or `null` | `incidents.suppressed_by` |
| `evidence_ref` | string | `check:<check_id>@<observed_at>` pointing at `samples` (subject to retention) |

Constraints for any future consumer: read-only access; one approved action per broken
service, verified afterwards; no loops, no host restarts; when in doubt, notify only.
Those belong to Rescue, not BMS.

## 9. Resource budget: 1 vCPU / 512 MB

The budget is a **target, not a measurement**. No soak or profiling has been run
(acceptance check A13 is open). What the code does to stay inside it:

| Bound | Value |
|---|---|
| Processes / workers | 1 / 1; no thread pool beyond `asyncio.to_thread` for sends |
| Concurrent probes | `concurrency` default 4, max 16; guest-filesystem reads max 4 parallel, max 32 VMs |
| Response size in memory | 4 MiB Proxmox, 2 MiB Sentinel, 256 KiB HTTP probe, 64 KiB Telegram |
| Rows per snapshot | inventory 10 000, backup targets 10 000, agents 1 000, archives 100 000 |
| Sample history | 7 days and 25 000 rows per check (configurable to 365 days / 100 000) |
| Outbox ready queue | 1 000 |
| Panel queries | incidents list `LIMIT 200` |
| Config lists | 256 services, 256 incident policies |

Unbounded today: `incidents`, `incident_events`, and terminal `notification_outbox`
rows have no retention. Growth is one row per transition, so it is slow, but it must
be measured during the soak.

## 10. Security boundaries

- **Towards infrastructure:** read-only. Proxmox access uses an API token whose
  required privileges are audit/read level only; it must be a dedicated, least-privilege
  identity. Code calls only `GET` endpoints. No shell, no `subprocess`, no SSH.
- **Secrets:** never in the repository, config file, logs, URLs shown to the operator
  or database. Only paths are configured; files must be private (`0600`-style) regular
  files. Telegram/watchdog URLs containing secrets are never logged.
- **Network egress:** fixed configured origins plus `api.telegram.org` and
  `hc-ping.com`. Service probe targets are explicit; an HTTP URL must match its
  configured host, so the panel cannot be used as an open proxy.
- **Panel:** disabled unless `[panel]` is configured. HTTP Basic auth against a
  password file (>= 16 chars), constant-time comparison. Plain HTTP is accepted only
  from loopback. Security headers: strict CSP (no scripts), `no-store`, `nosniff`,
  `no-referrer`, `frame-ancestors 'none'`. The only state-changing request is
  `POST /machine-policy` (expected state of a discovered VM/LXC), protected by a
  per-process CSRF token, `Origin` check, form-type check and 4 KiB body limit.
- **Write scope:** BMS writes only its own SQLite file and sends notifications.
- **Process:** must run as an unprivileged user in a dedicated container, never on the
  hypervisor itself (not yet deployed).

## 11. Mismatches between design intent and code

| # | Design intent | Code as it is | Consequence / follow-up |
|---|---|---|---|
| M1 | State model of five classes incl. MAINTENANCE | Seven states; `MAINTENANCE` is never produced. Maintenance exists only as `maintenance_until` in an incident policy, which suppresses notifications while observations keep their real state | Decide: produce MAINTENANCE, or drop it from the enum |
| M2 | Maintenance windows with an end time, stored and editable | One static epoch per incident policy in TOML; no table, no UI | Operator must edit config and restart |
| M3 | Every problem can become an incident | Incidents only for checks with an `[[incidents]]` policy. Per-object CRITICAL rows (machine state, backup target, agent) do **not** open incidents: the discovery/backup/Sentinel checks themselves only return OK/UNKNOWN | **Telegram does not alert on a stopped VM, a failed backup or an offline agent.** Needs per-object incident keys before production |
| M4 | Dedup by stable object ID + problem type | Dedup by `check_id` only | Fine for service checks; insufficient once M3 is fixed |
| M5 | Dependencies inferred (host down → services show impact) | Only explicit check-to-check dependencies in config; no host→service inference | Documented; acceptable for v1 if configured |
| M6 | Thresholds: CPU/RAM > 90 % for 10 min, disk 80/90 %, hysteresis | Metrics are shown, never evaluated; no thresholds, no hysteresis | Machines cannot be WARNING/CRITICAL from resources |
| M7 | Hourly aggregates 30–90 days; incidents 180 days | Raw samples only (7 days / 25 000); incidents, events, outbox never pruned | Add bounded retention; measure growth |
| M8 | Automation tab with scheduled-job evidence | Evaluator exists, no source wired; tab shows "no verified source" | Needs an approved read-only evidence source |
| M9 | Backup states incl. unverified / no restore test | Integrity and restore always `NOT_VERIFIED`; observed task summaries lack plan attribution, so `OK` is rarely reachable (`backup_task_attribution_unknown`); schedule parser supports UTC daily/weekly only | Backup view will mostly show UNKNOWN until better evidence exists |
| M10 | Probes TCP/HTTP/DNS/TLS/**DB** | No DB probe | Add if a read-only DB check is required |
| M11 | TLS: warning 30 d, urgent 7 d, critical when expired/broken | WARNING <= 30 d, CRITICAL <= 7 d | Stricter than intended; tune if noisy |
| M12 | Settings tab: thresholds, intervals, windows, Telegram test | Read-only status page; only the machine expected-state is editable (on the Machines tab); everything else via TOML + restart; no Telegram test button | Acceptable minimal v1; document for operator |
| M13 | Recovery message with duration; optional 24 h reminder | Recovery message has start time, no duration; no reminders | Minor |
| M14 | Data model: dependency edges, maintenance windows, configuration tables | Not in schema; held in TOML | Consistent with M2/M5 |
| M15 | Systemd service, autostart | No unit file in repo | Stage BMS-09 |
| M16 | Panel login with sessions | HTTP Basic per request; CSRF token rotates on process restart | Acceptable for one operator behind TLS/VPN |
| M17 | 1 vCPU / 512 MB confirmed by measurement | Not measured; SQLite I/O runs synchronously on the event loop | Soak test (A13) required |
| M18 | `backups.assess_backup` as the backup evaluator | Only used by tests; runtime uses `backup_poll.evaluate_target` | Remove or merge to avoid two rule sets |
| M19 | Database backup of BMS itself | Not on `main`; separate pending change (stage BMS-08) | Track there |

## 12. Consequences

- The core loop, storage, adapters, incident engine, outbox and panel are coherent and
  small (~2 300 lines), with one shared state model and no per-tab engines.
- The largest functional gap before production is M3: notifications currently cover
  only checks with explicit incident policies, in practice the service probes.
- Any change to these contracts (schema version, `Observation`, outbox states, Rescue
  event v1) requires a new or amended ADR.
