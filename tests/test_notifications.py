"""Telegram message formatting (v0.4). Mocks only: no live Telegram or Healthchecks traffic."""
import asyncio
from bms.delivery import (DeliveryResult, Outbox, TelegramSettings, TELEGRAM_LIMIT, delivery_once,
                          format_duration, format_message, format_test_message)
from bms.incidents import IncidentPolicy
from bms.inventory import InventoryObject
from bms.models import CheckSpec, Observation, State
from bms.storage import Store

T0 = 1_800_000_000.0  # fixed synthetic time
TOKEN = "123:synthetic_value_abc"


def row(**kw):
    base = {"incident_id": 42, "event": "OPEN", "check_id": "svc-app", "object_id": "svc-app",
            "object_name": None, "object_kind": None, "opened_at": T0, "closed_at": None,
            "incident_state": "CRITICAL", "reason": "service_unreachable"}
    base.update(kw)
    return base


def private_file(tmp_path, name, content):
    p = tmp_path / name
    p.write_text(content)
    p.chmod(0o600)
    return p


def test_critical_has_object_cause_duration_incident_and_action():
    msg = format_message(row(object_name="app-01", object_kind="http"), now=T0 + 754)
    lines = msg.split("\n")
    assert lines[0] == "🔴 KRYTYCZNY · BlackServ"
    assert lines[1] == "Obiekt: app-01 (HTTP)"
    assert lines[2] == "Przyczyna: Usługa nieosiągalna."
    assert lines[3].startswith("Trwa: 12 min (od ")
    assert lines[4] == "Incydent: BMS-000042"
    assert lines[5] == "Zalecane: Sprawdź, czy usługa działa i czy port jest osiągalny."
    assert lines[6] == "Kontrola: svc-app · kod: service_unreachable"


def test_warning_header_and_usage_action():
    msg = format_message(row(incident_state="WARNING", reason="usage_high", object_name="vm-a", object_kind="qemu"),
                         now=T0 + 3 * 3600 + 5 * 60)
    assert msg.startswith("🟠 OSTRZEŻENIE · BlackServ\nObiekt: vm-a (VM)\n")
    assert "Trwa: 3 godz. 5 min" in msg
    assert "Zalecane: Sprawdź zajęcie zasobu i trend 24 h w panelu." in msg


def test_recovery_reports_total_duration_and_previous_cause():
    msg = format_message(row(event="RECOVERY", closed_at=T0 + 86400 + 7200, reason="tls_verification_failed"),
                         now=T0 + 999999)
    lines = msg.split("\n")
    assert lines[0] == "🟢 PRZYWRÓCONO · BlackServ"
    assert lines[1] == "Obiekt: svc-app"  # no inventory entry: falls back to the object id
    assert lines[2] == "Była przyczyna: Weryfikacja TLS nie powiodła się."
    assert lines[3].startswith("Czas trwania: 1 d 2 godz. (od ")
    assert lines[4] == "Incydent: BMS-000042"
    assert lines[5].startswith("Działanie: brak")


def test_unknown_reason_and_missing_times_are_not_reported_as_ok():
    msg = format_message(row(reason="something_new", opened_at=None), now=T0)
    assert "Przyczyna: Kontrola wykryła problem wymagający sprawdzenia." in msg
    assert "Trwa: nieznany" in msg
    assert "Zalecane: Sprawdź szczegóły w panelu BMS." in msg
    rec = format_message(row(event="RECOVERY", closed_at=None), now=T0)
    assert "Czas trwania: nieznany" in rec


def test_duration_buckets():
    assert format_duration(5) == "< 1 min"
    assert format_duration(60) == "1 min"
    assert format_duration(3600) == "1 godz. 0 min"
    assert format_duration(2 * 86400 + 3600) == "2 d 1 godz."
    assert format_duration(-1) == format_duration(None) == format_duration(float("nan")) == "nieznany"


def test_message_is_bounded_and_test_message_format():
    msg = format_message(row(object_name="x" * 5000), now=T0)
    assert len(msg) == TELEGRAM_LIMIT and msg.endswith("…")
    test = format_test_message(now=T0)
    assert test.startswith("🔵 TEST · BlackServ\n") and "Działanie: brak." in test


def test_outbox_uses_inventory_name_and_recovery_is_sent_once(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.apply_inventory("pve", [InventoryObject("pve/qemu/801", "qemu", "app-vm")], T0)
    store.register(CheckSpec("vm801", "pve/qemu/801", 30, 5, 120))
    policy = IncidentPolicy("vm801", failures=1, recoveries=1)
    store.record("vm801", Observation(State.CRITICAL, "unexpected_machine_state", observed_at=T0), incident_policy=policy)
    outbox = Outbox(store, {"vm801": policy})
    cfg = TelegramSettings(private_file(tmp_path, "token", TOKEN), private_file(tmp_path, "chat", "1234"))
    sent = []

    def sender(token, chat, message, timeout):
        sent.append(message)
        return DeliveryResult("SENT")

    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 1)) == "SENT"
    assert sent[0].startswith("🔴 KRYTYCZNY · BlackServ\nObiekt: app-vm (VM)\n")
    assert "Zalecane: Sprawdź stan maszyny w Proxmox" in sent[0]
    # Repeated failures do not create a second alert for the same incident (deduplication).
    store.record("vm801", Observation(State.CRITICAL, "unexpected_machine_state", observed_at=T0 + 30), incident_policy=policy)
    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 31)) == "idle"
    store.record("vm801", Observation(State.OK, "expected_state", observed_at=T0 + 600), incident_policy=policy)
    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 601)) == "SENT"
    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 602)) == "idle"
    assert len(sent) == 2
    assert sent[1].startswith("🟢 PRZYWRÓCONO · BlackServ\nObiekt: app-vm (VM)\n")
    assert "Czas trwania: 10 min" in sent[1]
    assert all(TOKEN not in m and "1234" not in m and "api.telegram.org" not in m for m in sent)


def test_retry_then_recovery_keeps_backoff_and_no_duplicate(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.register(CheckSpec("svc", "svc", 30, 5, 120))
    policy = IncidentPolicy("svc", failures=1, recoveries=1)
    store.record("svc", Observation(State.WARNING, "tls_expiring", observed_at=T0), incident_policy=policy)
    outbox = Outbox(store, {"svc": policy})
    cfg = TelegramSettings(private_file(tmp_path, "token", TOKEN), private_file(tmp_path, "chat", "1234"))
    results = iter([DeliveryResult("RETRY"), DeliveryResult("SENT"), DeliveryResult("SENT")])
    sent = []

    def sender(token, chat, message, timeout):
        sent.append(message)
        return next(results)

    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 1)) == "RETRY"
    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 3)) == "idle"  # 5 s backoff kept
    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 6)) == "SENT"
    assert sent[0] == sent[1]  # retried message is identical for the same incident
    assert sent[1].startswith("🟠 OSTRZEŻENIE")
    store.record("svc", Observation(State.OK, "tls_verified", observed_at=T0 + 60), incident_policy=policy)
    assert asyncio.run(delivery_once(outbox, cfg, sender=sender, now=T0 + 61)) == "SENT"
    assert sent[2].startswith("🟢 PRZYWRÓCONO") and "Incydent: BMS-000001" in sent[2]
    assert outbox.channel_status() == {"SENT": 2}


def test_transient_failure_recovered_before_delivery_sends_nothing(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.register(CheckSpec("svc", "svc", 30, 5, 120))
    policy = IncidentPolicy("svc", failures=1, recoveries=1)
    store.record("svc", Observation(State.CRITICAL, "service_timeout", observed_at=T0), incident_policy=policy)
    store.record("svc", Observation(State.OK, "tcp_connected", observed_at=T0 + 1), incident_policy=policy)
    outbox = Outbox(store, {"svc": policy})
    cfg = TelegramSettings(private_file(tmp_path, "token", TOKEN), private_file(tmp_path, "chat", "1234"))
    sent = []
    assert asyncio.run(delivery_once(outbox, cfg, sender=lambda *a: sent.append(a) or DeliveryResult("SENT"), now=T0 + 2)) == "idle"
    assert sent == []
