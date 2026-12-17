"""Persistent per-check incidents, debouncing and a bounded notification outbox.

This module records local state only. It never sends notifications or repairs a target.
"""
from dataclasses import dataclass
import math
from .models import Observation, State, validate_id

QUEUE_LIMIT = 1000

SCHEMA = """
CREATE TABLE incident_tracker (
    check_id TEXT PRIMARY KEY REFERENCES checks(check_id),
    last_observed REAL NOT NULL, failures INTEGER NOT NULL, recoveries INTEGER NOT NULL,
    first_failure REAL, active_id INTEGER, last_state TEXT NOT NULL
);
CREATE TABLE incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, check_id TEXT NOT NULL REFERENCES checks(check_id),
    opened_at REAL NOT NULL, last_seen_at REAL NOT NULL, closed_at REAL,
    state TEXT NOT NULL, reason TEXT NOT NULL, suppressed_by TEXT
);
CREATE UNIQUE INDEX incident_one_open ON incidents(check_id) WHERE closed_at IS NULL;
CREATE INDEX incidents_closed ON incidents(closed_at);
CREATE TABLE incident_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL REFERENCES incidents(id),
    at REAL NOT NULL, event TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE notification_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL REFERENCES incidents(id),
    event TEXT NOT NULL, created_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL,
    UNIQUE(incident_id,event)
);
CREATE INDEX outbox_pending ON notification_outbox(state,next_attempt);
"""


@dataclass(frozen=True, slots=True)
class IncidentPolicy:
    check_id: str
    failures: int = 3
    recoveries: int = 2
    dependencies: tuple[str, ...] = ()
    maintenance_until: float = 0

    def __post_init__(self):
        validate_id(self.check_id)
        if any(type(n) is not int or not 1 <= n <= 30 for n in (self.failures, self.recoveries)):
            raise ValueError("invalid incident thresholds")
        if not isinstance(self.dependencies, (list,tuple)) or len(self.dependencies)>16:
            raise ValueError("invalid dependencies")
        for dependency in self.dependencies:
            validate_id(dependency)
        object.__setattr__(self,"dependencies",tuple(self.dependencies))
        if len(set(self.dependencies))!=len(self.dependencies) or self.check_id in self.dependencies:
            raise ValueError("duplicate or self dependency")
        if type(self.maintenance_until) not in (int,float) or not math.isfinite(self.maintenance_until) or self.maintenance_until<0:
            raise ValueError("invalid maintenance end")


def validate_policies(policies, check_ids):
    result = {p.check_id:p for p in policies}
    if len(result)!=len(policies) or not set(result)<=set(check_ids):
        raise ValueError("invalid incident policy identities")
    # Dependency references are explicit, acyclic, and restricted to configured checks.
    visited=set()
    def visit(key, path):
        if key in path:
            raise ValueError("cyclic dependency")
        if key in visited or key not in result:
            return
        for dependency in result[key].dependencies:
            if dependency not in check_ids:
                raise ValueError("unknown dependency")
            visit(dependency,path|{key})
        visited.add(key)
    for key in result:
        visit(key,set())
    return result


def _event(db, incident_id, at, event, state, reason):
    db.execute("INSERT INTO incident_events(incident_id,at,event,state,reason) VALUES(?,?,?,?,?)",
               (incident_id,at,event,state,reason))


def _enqueue(db, incident_id, at, event):
    # Bound the ready queue without silently losing an incident transition.
    # Deferred entries are retained as evidence for a later delivery pass.
    existing = db.execute("SELECT state FROM notification_outbox WHERE incident_id=? AND event=?",
                          (incident_id,event)).fetchone()
    if existing and existing[0] not in ("HELD","DEFERRED"):
        return
    count=db.execute("SELECT count(*) FROM notification_outbox WHERE state IN ('PENDING','RETRY','SENDING')").fetchone()[0]
    state="PENDING" if count<QUEUE_LIMIT else "DEFERRED"
    if existing:
        db.execute("UPDATE notification_outbox SET state=?,next_attempt=? WHERE incident_id=? AND event=?",
                   (state,at,incident_id,event))
    else:
        db.execute("INSERT INTO notification_outbox(incident_id,event,created_at,state,next_attempt) VALUES(?,?,?,?,?)",
                   (incident_id,event,at,state,at))


def _suppressed(db, policy, now):
    if policy.maintenance_until>now:
        return "maintenance"
    # Only an explicit dependency with fresh confirmed critical evidence suppresses
    # impact notifications; absence of a dependency result never proves a cause.
    for dependency in policy.dependencies:
        row=db.execute("""SELECT i.id,s.state,s.observed_at,c.stale_after
            FROM incidents i JOIN current_state s USING(check_id) JOIN checks c USING(check_id)
            WHERE i.check_id=? AND i.closed_at IS NULL""",(dependency,)).fetchone()
        if row and row[1]==State.CRITICAL and 0<=now-row[2]<row[3]:
            return dependency
    return None


def apply_observation(db, policy: IncidentPolicy, obs: Observation):
    """Called in the same SQLite transaction as the current-state write."""
    key, now=policy.check_id,obs.observed_at
    row=db.execute("SELECT * FROM incident_tracker WHERE check_id=?",(key,)).fetchone()
    if row and now<=row["last_observed"]:
        return
    failures,recoveries,first,active=(row["failures"],row["recoveries"],row["first_failure"],row["active_id"]) if row else (0,0,None,None)
    state=obs.state
    suppressed=_suppressed(db,policy,now)
    if state in (State.CRITICAL,State.WARNING):
        first=first if failures else now
        failures=min(30,failures+1)
        recoveries=0
        if not active and failures>=policy.failures:
            cur=db.execute("""INSERT INTO incidents(check_id,opened_at,last_seen_at,state,reason,suppressed_by)
                VALUES(?,?,?,?,?,?)""",(key,first,now,state,obs.reason,suppressed))
            active=cur.lastrowid
            _event(db,active,now,"OPEN",state,obs.reason)
        elif active:
            prior=db.execute("SELECT state,reason FROM incidents WHERE id=?",(active,)).fetchone()
            db.execute("UPDATE incidents SET last_seen_at=?,state=?,reason=?,suppressed_by=? WHERE id=?",
                       (now,state,obs.reason,suppressed,active))
            if tuple(prior)!=(state,obs.reason):
                _event(db,active,now,"CHANGE",state,obs.reason)
        if active and not suppressed:
            _enqueue(db,active,now,"OPEN")
        elif active:
            db.execute("UPDATE notification_outbox SET state='HELD' WHERE incident_id=? AND event='OPEN' AND state IN ('PENDING','RETRY','DEFERRED')",(active,))
    elif state==State.OK:
        failures,first=0,None
        recoveries=min(30,recoveries+1)
        if active and recoveries>=policy.recoveries:
            db.execute("UPDATE incidents SET closed_at=?,last_seen_at=?,suppressed_by=NULL WHERE id=?",(now,now,active))
            _event(db,active,now,"RECOVERY",state,obs.reason)
            sent=db.execute("SELECT state FROM notification_outbox WHERE incident_id=? AND event='OPEN'",(active,)).fetchone()
            if sent and sent[0] in ("SENT","UNCERTAIN","SENDING"):
                _enqueue(db,active,now,"RECOVERY")
            else:
                db.execute("UPDATE notification_outbox SET state='CANCELLED' WHERE incident_id=? AND event='OPEN' AND state IN ('PENDING','RETRY','DEFERRED','HELD')",(active,))
            active=None
    else:
        # UNKNOWN, STALE, planned offline and maintenance are not recovery.
        failures,recoveries,first=0,0,None
        if active:
            db.execute("UPDATE notification_outbox SET state='HELD' WHERE incident_id=? AND event='OPEN' AND state IN ('PENDING','RETRY','DEFERRED')",(active,))
    db.execute("""INSERT INTO incident_tracker VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(check_id) DO UPDATE SET last_observed=excluded.last_observed,
        failures=excluded.failures,recoveries=excluded.recoveries,first_failure=excluded.first_failure,
        active_id=excluded.active_id,last_state=excluded.last_state""",
        (key,now,failures,recoveries,first,active,state))
