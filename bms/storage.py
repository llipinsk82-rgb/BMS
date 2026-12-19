import json
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from .models import CheckSpec, Observation, State, utc_now, validate_id

from .incidents import SCHEMA as INCIDENT_SCHEMA, apply_observation

SCHEMA_VERSION = 7
# Per-object history for the panel's 24 h strips and sparklines (machines, backups, automation).
OBJECT_HISTORY_SECONDS = 2 * 86400


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("unsupported schema version")
            if version == 0:
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE checks (check_id TEXT PRIMARY KEY, object_id TEXT NOT NULL,
                    interval REAL NOT NULL, timeout REAL NOT NULL, stale_after REAL NOT NULL);
                CREATE TABLE current_state (check_id TEXT PRIMARY KEY REFERENCES checks(check_id),
                    state TEXT NOT NULL, reason TEXT NOT NULL, observed_at REAL NOT NULL, metrics TEXT NOT NULL);
                CREATE TABLE samples (id INTEGER PRIMARY KEY, check_id TEXT NOT NULL REFERENCES checks(check_id),
                    state TEXT NOT NULL, reason TEXT NOT NULL, observed_at REAL NOT NULL, metrics TEXT NOT NULL);
                CREATE INDEX samples_check_time ON samples(check_id, observed_at DESC, id DESC);
                CREATE INDEX samples_time ON samples(observed_at);
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                PRAGMA user_version=1;
                COMMIT;
                """)
                version = 1
            if version == 1:
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE inventory (object_id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
                    kind TEXT NOT NULL, name TEXT NOT NULL, observed_at REAL NOT NULL,
                    available INTEGER NOT NULL CHECK(available IN (0,1)),
                    expected_state TEXT NOT NULL DEFAULT 'pending' CHECK(expected_state IN ('pending','running','stopped','any')));
                CREATE INDEX inventory_source ON inventory(source_id,available);
                CREATE TABLE source_state (source_id TEXT PRIMARY KEY, last_attempt REAL NOT NULL,
                    last_success REAL, available INTEGER NOT NULL CHECK(available IN (0,1)));
                PRAGMA user_version=2;
                COMMIT;
                """)
                version = 2
            if version == 2:
                db.executescript("""
                BEGIN IMMEDIATE;
                ALTER TABLE inventory ADD COLUMN actual_state TEXT;
                ALTER TABLE inventory ADD COLUMN metrics TEXT NOT NULL DEFAULT '{}';
                PRAGMA user_version=3;
                COMMIT;
                """)
                version = 3
            if version == 3:
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE backup_snapshot (source_id TEXT NOT NULL, plan_id TEXT NOT NULL,
                    vmid INTEGER NOT NULL, observed_at REAL NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(source_id,plan_id,vmid));
                PRAGMA user_version=4;
                COMMIT;
                """)

                version = 4
            if version == 4:
                db.executescript("BEGIN IMMEDIATE;\n"+INCIDENT_SCHEMA+"\nPRAGMA user_version=5;\nCOMMIT;")

                version = 5
            if version == 5:
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE agent_snapshot (source_id TEXT NOT NULL, host_id TEXT NOT NULL,
                    observed_at REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(source_id,host_id));
                PRAGMA user_version=6;
                COMMIT;
                """)
                version = 6
            if version == 6:
                # Additive only. Rollback to a v6 release: DROP TABLE object_samples; PRAGMA user_version=6.
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE object_samples (id INTEGER PRIMARY KEY, section TEXT NOT NULL,
                    object_id TEXT NOT NULL, observed_at REAL NOT NULL, state TEXT, actual_state TEXT,
                    cpu REAL, ram REAL, disk REAL);
                CREATE INDEX object_samples_section_time ON object_samples(section, observed_at);
                CREATE INDEX object_samples_object_time ON object_samples(object_id, observed_at);
                PRAGMA user_version=7;
                COMMIT;
                """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=2.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def backup(self, target: Path) -> Path:
        """Create and verify a private SQLite backup without pausing readers."""
        if not isinstance(target, Path) or target.is_symlink():
            raise ValueError("invalid backup target")
        target = target.resolve(strict=False)
        if target == self.path.resolve(strict=False):
            raise ValueError("invalid backup target")
        if not target.parent.is_dir() or target.exists() or target.is_symlink():
            raise ValueError("backup target must be a new file in an existing directory")
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".bms-backup-", suffix=".sqlite3", dir=target.parent
        )
        temporary = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            os.close(descriptor)
            descriptor = -1
            # sqlite3.Connection as a context manager only commits/rolls back;
            # close the destination explicitly before fsync and os.replace.
            destination = sqlite3.connect(temporary)
            try:
                with self.connection() as source:
                    source.backup(destination)
                if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("backup integrity check failed")
                version = destination.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    raise sqlite3.DatabaseError("backup schema version mismatch")
            finally:
                destination.close()
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            return target
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            temporary.unlink(missing_ok=True)
    def register(self, spec: CheckSpec) -> None:
        with self.connection() as db:
            prior = db.execute("SELECT object_id FROM checks WHERE check_id=?", (spec.check_id,)).fetchone()
            if prior and prior[0] != spec.object_id:
                raise ValueError("check identity cannot be reassigned")
            db.execute("""INSERT INTO checks VALUES (?,?,?,?,?)
                ON CONFLICT(check_id) DO UPDATE SET interval=excluded.interval,
                timeout=excluded.timeout, stale_after=excluded.stale_after""",
                (spec.check_id, spec.object_id, spec.interval, spec.timeout, spec.stale_after))

    def record(self, check_id: str, observation: Observation, *, incident_policy=None) -> None:
        values = (check_id, observation.state.value, observation.reason,
                  observation.observed_at, json.dumps(observation.metrics, allow_nan=False, sort_keys=True))
        with self.connection() as db:
            db.execute("INSERT INTO samples(check_id,state,reason,observed_at,metrics) VALUES (?,?,?,?,?)", values)
            db.execute("""INSERT INTO current_state VALUES (?,?,?,?,?)
                ON CONFLICT(check_id) DO UPDATE SET state=excluded.state, reason=excluded.reason,
                observed_at=excluded.observed_at, metrics=excluded.metrics
                WHERE excluded.observed_at >= current_state.observed_at""", values)
            if incident_policy is not None:
                if incident_policy.check_id != check_id:
                    raise ValueError("incident policy/check mismatch")
                current = db.execute("SELECT observed_at FROM current_state WHERE check_id=?", (check_id,)).fetchone()
                if current[0] == observation.observed_at:
                    apply_observation(db, incident_policy, observation)

    def current(self, check_id: str, now: float | None = None) -> dict:
        now = utc_now() if now is None else now
        with self.connection() as db:
            row = db.execute("""SELECT c.check_id,c.object_id,c.stale_after,s.state,s.reason,s.observed_at,s.metrics
                FROM checks c LEFT JOIN current_state s USING(check_id) WHERE c.check_id=?""", (check_id,)).fetchone()
        if row is None:
            raise KeyError(check_id)
        result = dict(row)
        result["last_state"] = result["state"]
        result["metrics"] = json.loads(result["metrics"]) if result["metrics"] else {}
        if result["observed_at"] is None:
            result.update(state=State.UNKNOWN.value, reason="no_observation")
        elif now < result["observed_at"] or now - result["observed_at"] >= result["stale_after"]:
            result.update(state=State.STALE.value, reason="observation_stale")
        return result

    def heartbeat(self, timestamp: float) -> None:
        with self.connection() as db:
            db.execute("INSERT INTO metadata VALUES ('scheduler_heartbeat',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(timestamp),))

    def retention(self, cutoff: float, limit_per_check: int) -> int:
        if limit_per_check < 1:
            raise ValueError("invalid sample limit")
        with self.connection() as db:
            before = db.total_changes
            db.execute("DELETE FROM samples WHERE observed_at < ?", (cutoff,))
            db.execute("DELETE FROM object_samples WHERE observed_at < ?",
                       (max(cutoff, utc_now() - OBJECT_HISTORY_SECONDS),))
            db.execute("""DELETE FROM samples WHERE id IN (
                SELECT id FROM (SELECT id, row_number() OVER(PARTITION BY check_id ORDER BY observed_at DESC,id DESC) AS n FROM samples)
                WHERE n > ?)""", (limit_per_check,))
            return db.total_changes - before

    def apply_inventory(self, source_id: str, objects: list, observed_at: float, *, observations: dict[str, tuple[str, dict]] | None = None) -> bool:
        """Reconcile a complete successful source snapshot without deleting history or policy."""
        from .inventory import InventoryObject, validate_timestamp
        validate_id(source_id)
        validate_timestamp(observed_at)
        if len(objects) > 10000 or any(not isinstance(x, InventoryObject) for x in objects):
            raise ValueError("invalid inventory snapshot")
        ids = {x.object_id for x in objects}
        if len(ids) != len(objects):
            raise ValueError("duplicate object identifier")
        observations = observations or {}
        if not set(observations) <= ids:
            raise ValueError("observation refers to an absent object")
        normalized = {}
        for key, (actual, metrics) in observations.items():
            if actual not in ("running", "stopped", "online", "offline", "available", "unavailable", "unknown"):
                raise ValueError("invalid actual state")
            Observation(State.UNKNOWN, "inventory_observation", metrics, observed_at)
            normalized[key] = (actual, json.dumps(metrics, allow_nan=False, sort_keys=True))
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT last_attempt FROM source_state WHERE source_id=?", (source_id,)).fetchone()
            if prior and observed_at <= prior[0]:
                return False
            for item in objects:
                row = db.execute("SELECT source_id,kind FROM inventory WHERE object_id=?", (item.object_id,)).fetchone()
                if row and tuple(row) != (source_id,item.kind):
                    raise ValueError("inventory identity collision")
            # Reappearance after a confirmed missing snapshot requires policy review.
            # Source loss alone does not mark an object absent.
            db.executemany("UPDATE inventory SET expected_state='pending' WHERE object_id=? AND available=0",
                           [(x.object_id,) for x in objects])
            db.execute("UPDATE inventory SET available=0 WHERE source_id=?", (source_id,))
            db.executemany("""INSERT INTO inventory(object_id,source_id,kind,name,observed_at,available)
                VALUES (?,?,?,?,?,1) ON CONFLICT(object_id) DO UPDATE SET name=excluded.name,
                observed_at=excluded.observed_at,available=1""",
                [(x.object_id,source_id,x.kind,x.name,observed_at) for x in objects])
            db.executemany("UPDATE inventory SET actual_state=?,metrics=? WHERE object_id=?",
                           [(*normalized.get(x.object_id, (None, "{}")), x.object_id) for x in objects])
            from .inventory import usage
            db.executemany("""INSERT INTO object_samples(section,object_id,observed_at,actual_state,cpu,ram,disk)
                VALUES ('machines',?,?,?,?,?,?)""",
                [(x.object_id, observed_at, observations.get(x.object_id, (None, {}))[0],
                  *usage(observations.get(x.object_id, (None, {}))[1])) for x in objects])
            db.execute("""INSERT INTO source_state VALUES (?,?,?,1)
                ON CONFLICT(source_id) DO UPDATE SET last_attempt=excluded.last_attempt,
                last_success=excluded.last_success,available=1""", (source_id,observed_at,observed_at))
        return True

    def mark_source_unavailable(self, source_id: str, observed_at: float) -> None:
        from .inventory import validate_timestamp
        validate_id(source_id)
        validate_timestamp(observed_at)
        with self.connection() as db:
            db.execute("""INSERT INTO source_state VALUES (?,?,NULL,0)
                ON CONFLICT(source_id) DO UPDATE SET last_attempt=excluded.last_attempt,available=0
                WHERE excluded.last_attempt > source_state.last_attempt""", (source_id,observed_at))

    def set_expected_state(self, object_id: str, expected_state: str) -> None:
        if expected_state not in ("pending","running","stopped","any"):
            raise ValueError("invalid expected state")
        with self.connection() as db:
            if db.execute("UPDATE inventory SET expected_state=? WHERE object_id=?", (expected_state,object_id)).rowcount != 1:
                raise KeyError(object_id)

    def inventory(self, source_id: str) -> list[dict]:
        with self.connection() as db:
            rows = [dict(row) for row in db.execute("""SELECT i.*,s.available AS source_available,
                s.last_success AS source_last_success FROM inventory i JOIN source_state s USING(source_id)
                WHERE i.source_id=? ORDER BY i.object_id""", (source_id,))]
        for row in rows:
            row["metrics"] = json.loads(row["metrics"])
        return rows

    def apply_backup_snapshot(self, source_id: str, rows: list[dict], observed_at: float) -> bool:
        from .inventory import validate_timestamp
        validate_id(source_id)
        validate_timestamp(observed_at)
        if len(rows) > 10000:
            raise ValueError("too many backup targets")
        data = []
        keys = set()
        for row in rows:
            plan, vmid = row["plan_id"], row["vmid"]
            validate_id(plan)
            if type(vmid) is not int or not 0 <= vmid <= 999999999 or (plan, vmid) in keys:
                raise ValueError("invalid or duplicate backup target")
            keys.add((plan, vmid))
            Observation(State(row["state"]), row["reason"], observed_at=observed_at)
            payload = json.dumps(row, allow_nan=False, sort_keys=True)
            if len(payload) > 8192:
                raise ValueError("backup observation too large")
            data.append((source_id, plan, vmid, observed_at, payload))
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT last_attempt FROM source_state WHERE source_id=?", (source_id,)).fetchone()
            if prior and observed_at <= prior[0]:
                return False
            db.execute("DELETE FROM backup_snapshot WHERE source_id=?", (source_id,))
            db.executemany("INSERT INTO backup_snapshot VALUES (?,?,?,?,?)", data)
            # Judged states for the 24 h strips; informational rows never count.
            history = [("backups", f"{source_id}/{r['plan_id']}/{r['vmid']}", observed_at, str(r["state"]))
                       for r in rows if not r.get("automation_only")]
            history += [("automation", f"{source_id}/{r['plan_id']}/{r['vmid']}", observed_at, str(r["automation_state"]))
                        for r in rows if r.get("automation_state") is not None and not r.get("informational")]
            db.executemany("INSERT INTO object_samples(section,object_id,observed_at,state) VALUES (?,?,?,?)", history)
            db.execute("""INSERT INTO source_state VALUES (?,?,?,1)
                ON CONFLICT(source_id) DO UPDATE SET last_attempt=excluded.last_attempt,
                last_success=excluded.last_success,available=1""", (source_id,observed_at,observed_at))
        return True

    def backups(self, source_id: str, now: float | None = None) -> list[dict]:
        now = utc_now() if now is None else now
        with self.connection() as db:
            rows = db.execute("""SELECT b.payload,b.observed_at,s.available,s.last_attempt,c.stale_after
                FROM backup_snapshot b JOIN source_state s USING(source_id)
                LEFT JOIN checks c ON c.check_id=b.source_id
                WHERE b.source_id=? ORDER BY b.plan_id,b.vmid""", (source_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(json.loads(row[0]), observed_at=row[1], source_available=bool(row[2]),
                        source_last_attempt=row[3])
            item.update(last_state=item['state'], last_reason=item['reason'])
            if not row[2]:
                item.update(state=State.UNKNOWN.value, reason='backup_source_unavailable')
            elif now < row[1] or row[4] is not None and now-row[1] >= row[4]:
                item.update(state=State.STALE.value, reason='backup_observation_stale')
            if item['state'] in (State.UNKNOWN.value, State.STALE.value) and (not row[2] or item['state'] == State.STALE.value):
                for field in ('job_outcome', 'archive', 'integrity', 'restore'):
                    if field in item:
                        item[f'last_{field}'] = item[field]
                        item[field] = 'UNKNOWN'
            result.append(item)
        return result

    def apply_agent_snapshot(self,source_id,rows,observed_at):
        from .inventory import validate_timestamp
        validate_id(source_id)
        validate_timestamp(observed_at)
        if len(rows)>1000 or len({r["host_id"] for r in rows})!=len(rows):
            raise ValueError("invalid agent snapshot")
        data=[]
        for row in rows:
            validate_id(row["host_id"])
            payload=json.dumps(row,allow_nan=False,sort_keys=True)
            if len(payload)>2048:
                raise ValueError("agent snapshot too large")
            data.append((source_id,row["host_id"],observed_at,payload))
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            previous=db.execute("SELECT last_attempt FROM source_state WHERE source_id=?",(source_id,)).fetchone()
            if previous and observed_at<=previous[0]:
                return False
            db.execute("DELETE FROM agent_snapshot WHERE source_id=?",(source_id,))
            db.executemany("INSERT INTO agent_snapshot VALUES(?,?,?,?)",data)
            db.execute("""INSERT INTO source_state VALUES(?,?,?,1)
                ON CONFLICT(source_id) DO UPDATE SET last_attempt=excluded.last_attempt,
                last_success=excluded.last_success,available=1""",(source_id,observed_at,observed_at))
        return True

    def append_object_samples(self, section: str, rows) -> int:
        """Append (object_id, observed_at, ram %) samples; an identical (object, time) sample is skipped.
        Used for guest memory pressure from Sentinel (section 'guest_memory'); no schema change."""
        from .inventory import validate_timestamp
        validate_id(section)
        data = []
        for object_id, observed_at, ram, *_ in rows:
            validate_id(object_id)
            validate_timestamp(observed_at)
            if type(ram) not in (int, float) or not 0 <= ram <= 100:
                raise ValueError("invalid sample value")
            data.append((section, object_id, observed_at, float(ram)))
        with self.connection() as db:
            before = db.total_changes
            for row in data:
                db.execute("""INSERT INTO object_samples(section,object_id,observed_at,ram)
                    SELECT ?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM object_samples
                    WHERE section=?1 AND object_id=?2 AND observed_at=?3)""", row)
            return db.total_changes - before

    def agents(self,source_id):
        with self.connection() as db:
            rows=db.execute("""SELECT a.payload,a.observed_at,s.available FROM agent_snapshot a
                JOIN source_state s USING(source_id) WHERE a.source_id=? ORDER BY a.host_id""",(source_id,)).fetchall()
        return [dict(json.loads(r[0]),observed_at=r[1],source_available=bool(r[2])) for r in rows]


    def object_history(self, section: str, since: float, object_id: str | None = None) -> list[dict]:
        """Stored per-object samples since a time, oldest first. Absence of rows means no data."""
        query = "SELECT object_id,observed_at,state,actual_state,cpu,ram,disk FROM object_samples WHERE section=? AND observed_at>=?"
        args = [section, since]
        if object_id is not None:
            query += " AND object_id=?"
            args.append(object_id)
        with self.connection() as db:
            return [dict(r) for r in db.execute(query + " ORDER BY observed_at,id", args)]

    def check_history(self, check_ids, since: float) -> list[dict]:
        """Service check samples since a time, oldest first."""
        ids = list(check_ids)
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        with self.connection() as db:
            return [dict(r) for r in db.execute(
                f"SELECT check_id,state,observed_at FROM samples WHERE observed_at>=? AND check_id IN ({marks}) ORDER BY observed_at,id",
                [since, *ids])]


def verify_database(path: Path) -> dict[str, int]:
    """Verify an existing private BMS database without migrating or changing it."""
    if not isinstance(path, Path) or path.is_symlink():
        raise ValueError("invalid database path")
    path = path.resolve(strict=True)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("database must be a private regular file")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as database:
        if database.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("database integrity check failed")
        version = database.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            raise sqlite3.DatabaseError("database schema version mismatch")
        return {
            "schema_version": version,
            "checks": database.execute("SELECT count(*) FROM checks").fetchone()[0],
            "samples": database.execute("SELECT count(*) FROM samples").fetchone()[0],
            "incidents": database.execute("SELECT count(*) FROM incidents").fetchone()[0],
        }
