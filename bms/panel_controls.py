"""Local BMS settings forms. No source credentials or remote administration."""
from datetime import datetime, timezone
import time

from .incidents import IncidentPolicy
from .models import utc_now


def overrides_notice(scheduler, e):
    """Make operator overrides that weaken or bypass alerting visible (no state change)."""
    rows = []
    if getattr(scheduler, "operator_settings_error", None):
        rows.append('<p class="note"><span class="WARNING ob">Uwaga</span> Zapisane ustawienia operatora są nieprawidłowe i NIE obowiązują '
                    '(działa plik konfiguracji). Kolejny zapis formularza je nadpisze.</p>')
    policies = scheduler.operator_settings["policies"]
    off = sorted(k for k, row in policies.items() if not row["enabled"])
    if off:
        rows.append('<p class="note"><span class="WARNING ob">Wyłączone</span> Incydenty i powiadomienia wyłączone przez operatora dla: '
                    + ", ".join(e(k) for k in off) + '. Stany tych kontroli nadal są widoczne, ale alert nie zostanie wysłany.</p>')
    now = utc_now()
    quiet = sorted(k for k, p in scheduler.incident_policies.items() if p.maintenance_until > now)
    if quiet:
        rows.append('<p class="note"><span class="WARNING ob">Konserwacja</span> Alerty wstrzymane do czasu końca konserwacji dla: '
                    + ", ".join(e(k) for k in quiet) + '.</p>')
    if not rows:
        return ""
    return '<section class="card" id="zmiany-operatora"><h2 class="cap">Zmiany operatora w mocy</h2>' + "".join(rows) + '</section>'


def render(scheduler, csrf, escape, agents):
    e = escape
    hidden = f'<input type="hidden" name="csrf" value="{e(csrf)}">'
    data = scheduler.operator_settings
    days = data["retention_days"] or scheduler.settings.sample_retention_days
    retention = (f'<form method="post" action="/operator-retention">{hidden}'
        f'<label>Historia pomiarów (dni) <input name="days" type="number" min="1" max="365" value="{days}" required></label> '
        '<button type="submit">Zapisz historię</button></form>')
    checks = []
    for key, (spec, _) in sorted(scheduler.checks.items()):
        policy = scheduler.incident_policies.get(key, IncidentPolicy(key))
        enabled = " checked" if key in scheduler.incident_policies else ""
        deps = ", ".join(policy.dependencies)
        until = (datetime.fromtimestamp(policy.maintenance_until, timezone.utc).strftime("%Y-%m-%dT%H:%M")
                 if policy.maintenance_until else "")
        checks.append(f'<details class="card"><summary>{e(key)}</summary>'
            f'<form method="post" action="/operator-policy">{hidden}<input type="hidden" name="check_id" value="{e(key)}">'
            f'<p><label><input type="checkbox" name="enabled" value="1"{enabled}> Incydenty i powiadomienia</label></p>'
            f'<p><label>Odstęp kontroli (s) <input type="number" name="interval" min="{spec.timeout:g}" '
            f'max="{min(86400, spec.stale_after-spec.timeout):g}" step="any" value="{spec.interval:g}" required></label></p>'
            f'<p><label>Potwierdzenia awarii <input type="number" name="failures" min="1" max="30" value="{policy.failures}" required></label> '
            f'<label>Potwierdzenia powrotu <input type="number" name="recoveries" min="1" max="30" value="{policy.recoveries}" required></label></p>'
            f'<p><label>Zależności (identyfikatory po przecinku) <input name="dependencies" value="{e(deps)}" maxlength="2200"></label></p>'
            f'<p><label>Konserwacja do (UTC) <input type="datetime-local" name="until" value="{e(until)}"></label></p>'
            '<button type="submit">Zapisz kontrolę</button></form></details>')
    agent_forms = []
    cfg = scheduler.settings.sentinel
    for agent in agents:
        key = agent["host_id"]
        if key in cfg.expected_online or key in cfg.expected_offline:
            continue
        if not agent["source_available"] or not 0 <= utc_now()-agent["observed_at"] < cfg.stale_after:
            continue
        value = data["agents"].get(key, "pending")
        options = "".join(f'<option value="{v}"{" selected" if value==v else ""}>{label}</option>'
                          for v, label in (("pending","Do ustalenia"),("online","Online"),("offline","Offline oczekiwany")))
        agent_forms.append(f'<form method="post" action="/operator-agent">{hidden}'
            f'<input type="hidden" name="host_id" value="{e(key)}"><label>{e(agent["hostname"])} '
            f'<select name="state">{options}</select></label> <button type="submit">Zapisz</button></form>')
    telegram = ('<form method="post" action="/operator-telegram-test">'+hidden+
                '<button type="submit">Wyślij test Telegram</button></form>') if scheduler.settings.telegram else ""
    return (overrides_notice(scheduler, e) + f'<section class="card"><h2 class="cap">Historia lokalna</h2>{retention}</section>'
            f'<section class="card"><h2 class="cap">Profile kontroli i incydentów</h2>'
            '<p class="note">Zmiany dotyczą wyłącznie BMS. Zależności muszą wskazywać istniejące kontrole.</p>'
            + "".join(checks) + '</section><section class="card"><h2 class="cap">Oczekiwany stan agentów</h2>'
            + ("".join(agent_forms) or '<p class="note">Brak świeżej listy agentów do edycji lub stan określono w konfiguracji.</p>')
            + f'</section><section class="card"><h2 class="cap">Test kanału</h2>{telegram}</section>')


def update_policy(scheduler, form):
    key = form["check_id"]
    if key not in scheduler.base_specs or form.get("enabled") not in (None, "1"):
        raise ValueError("unknown check")
    until = form["until"]
    if until:
        dt = datetime.strptime(until, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
        stamp = dt.timestamp()
        if stamp > utc_now() + 365*86400:
            raise ValueError("maintenance too long")
    else:
        stamp = 0
    import copy
    data = copy.deepcopy(scheduler.operator_settings)
    deps = [x.strip() for x in form["dependencies"].split(",") if x.strip()]
    data["policies"][key] = dict(enabled=form.get("enabled") == "1",
        failures=int(form["failures"]), recoveries=int(form["recoveries"]),
        dependencies=deps, maintenance_until=stamp, interval=float(form["interval"]))
    scheduler.apply_operator_settings(data, persist=True)


def update_agent(scheduler, form):
    cfg = scheduler.settings.sentinel
    if cfg is None:
        raise ValueError("no sentinel source")
    key = form["host_id"]
    rows = scheduler.store.agents(cfg.source_id)
    if not any(r["host_id"] == key and r["source_available"] and
               0 <= utc_now()-r["observed_at"] < cfg.stale_after for r in rows):
        raise ValueError("no current agent")
    import copy
    data = copy.deepcopy(scheduler.operator_settings)
    data["agents"][key] = form["state"]
    scheduler.apply_operator_settings(data, persist=True)
