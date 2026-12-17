"""Evaluate the observed Proxmox daily/weekly schedules without guessing unsupported syntax."""
from datetime import datetime, timedelta, timezone
import re
from .inventory import validate_timestamp

_WEEKDAYS = {day: index for index, day in enumerate(('mon','tue','wed','thu','fri','sat','sun'))}


def previous_due(schedule: str, now: float, source_timezone: str) -> float | None:
    validate_timestamp(now)
    # The inventoried hypervisor uses UTC. Never guess DST or unsupported calendar semantics.
    if source_timezone not in ('UTC', 'Etc/UTC') or not isinstance(schedule, str):
        return None
    match = re.fullmatch(r'(?:(mon|tue|wed|thu|fri|sat|sun) )?([01]\d|2[0-3]):([0-5]\d)', schedule)
    if not match:
        return None
    weekday, hour, minute = match.groups()
    current = datetime.fromtimestamp(now, timezone.utc)
    due = current.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    if weekday is not None:
        due -= timedelta(days=(due.weekday()-_WEEKDAYS[weekday]) % 7)
    if due > current:
        due -= timedelta(days=7 if weekday else 1)
    return due.timestamp()
