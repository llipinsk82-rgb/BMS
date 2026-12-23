# Design note: `prune-orphans` (no code)

Problem: rows for checks that are no longer configured (`checks`, `current_state`, `samples`,
`incident_tracker`) are never deleted. They are invisible in counters (the panel iterates configured checks)
but linger, and a re-added check id would briefly show the old state until its first fresh sample (shown as
STALE by `stale_after`, not OK). The "DB verify" check count also includes them.

## Proposed behaviour
`python -m bms.maintenance prune-orphans` — DRY-RUN by default; deletes only with `--apply`.
1. Load the configuration read-only; compute `orphans = checks in DB - configured check ids`.
2. Exclude any orphan with an open incident or an outbox row in SENDING/PENDING/RETRY.
3. For each remaining orphan print: id, `current_state` age, sample count, whether incident history exists.
4. With `--apply`, inside ONE transaction, delete `samples`, `current_state`, `incident_tracker` and the `checks`
   row. KEEP `incidents`, `incident_events` and `notification_outbox` history (foreign keys point to `checks`,
   so `checks` rows referenced by history must remain: delete the `checks` row only when no incident references
   it, otherwise leave it and report it as "history kept").
5. Refuse to run unless a verified backup newer than N minutes exists (`bms.maintenance verify` on it).
6. Never run automatically; never from the panel; operator-initiated on the host, after approval.

## Tests to require
Dry-run changes nothing; open incident protects; FK-referenced `checks` row stays; rollback on error;
configured check never touched; refuse without a fresh backup; idempotent second run.

## Alternative
Leave as is (zero functional impact). Decision belongs to the owner.
