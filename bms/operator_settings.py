"""Validated local operator overrides. Source credentials and destinations remain file-only."""
from dataclasses import replace
import json
import math

from .incidents import IncidentPolicy, validate_policies
from .models import validate_id

KEY = "operator_settings_v1"
EMPTY = {"policies": {}, "agents": {}, "retention_days": None}


def validate(data, specs, configured_policies, sentinel):
    if not isinstance(data, dict) or set(data) != set(EMPTY):
        raise ValueError("invalid operator settings")
    policies, agents, days = data["policies"], data["agents"], data["retention_days"]
    if not isinstance(policies, dict) or not set(policies) <= set(specs):
        raise ValueError("unknown check")
    if days is not None and (type(days) is not int or not 1 <= days <= 365):
        raise ValueError("invalid retention")
    effective = dict(configured_policies)
    timings = dict(specs)
    for key, row in policies.items():
        if not isinstance(row, dict) or set(row) != {"enabled", "failures", "recoveries", "dependencies", "maintenance_until", "interval"}:
            raise ValueError("invalid check settings")
        if type(row["enabled"]) is not bool or not isinstance(row["dependencies"], list):
            raise ValueError("invalid check settings")
        interval = row["interval"]
        if type(interval) not in (int, float) or not math.isfinite(interval) or not 1 <= interval <= 86400:
            raise ValueError("invalid interval")
        timings[key] = replace(specs[key], interval=interval)
        policy = IncidentPolicy(key, row["failures"], row["recoveries"], tuple(row["dependencies"]), row["maintenance_until"])
        if row["enabled"]:
            effective[key] = policy
        else:
            effective.pop(key, None)
    validate_policies(tuple(effective.values()), set(specs))
    if not isinstance(agents, dict) or len(agents) > 1000 or (agents and sentinel is None):
        raise ValueError("invalid agent settings")
    for key, value in agents.items():
        validate_id(key)
        if value not in ("online", "offline", "pending"):
            raise ValueError("invalid agent policy")
        if key in sentinel.expected_online or key in sentinel.expected_offline:
            raise ValueError("agent policy is fixed in configuration")
    return timings, effective


def read(store):
    with store.connection() as db:
        row = db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone()
    return json.loads(row[0]) if row else {"policies": {}, "agents": {}, "retention_days": None}


def write(store, data):
    payload = json.dumps(data, allow_nan=False, sort_keys=True)
    with store.connection() as db:
        db.execute("INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (KEY, payload))


def agent_settings(cfg, overrides):
    if cfg is None or not overrides:
        return cfg
    online = set(cfg.expected_online)
    offline = set(cfg.expected_offline)
    online.update(k for k, v in overrides.items() if v == "online")
    offline.update(k for k, v in overrides.items() if v == "offline")
    return replace(cfg, expected_online=tuple(sorted(online)), expected_offline=tuple(sorted(offline)))


def changes(old, new):
    """Non-secret, bounded description of what an operator save changed (for the audit log)."""
    out = []
    for key in sorted(set(old["policies"]) | set(new["policies"])):
        before, after = old["policies"].get(key), new["policies"].get(key)
        if before != after:
            fields = sorted(f for f in (after or before) if (before or {}).get(f) != (after or {}).get(f))
            out.append("check %s: %s" % (key, ", ".join("%s=%r" % (f, (after or {}).get(f)) for f in fields)))
    for key in sorted(set(old["agents"]) | set(new["agents"])):
        if old["agents"].get(key) != new["agents"].get(key):
            out.append("agent %s: state=%r" % (key, new["agents"].get(key)))
    if old["retention_days"] != new["retention_days"]:
        out.append("retention_days=%r" % (new["retention_days"],))
    return out
