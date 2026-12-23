import asyncio
from copy import deepcopy
from collections.abc import Awaitable, Callable
import logging
import random
import time

from .config import Settings
from .models import CheckSpec, Observation, State, utc_now
from .storage import Store
from .incidents import validate_policies
from . import operator_settings

Probe = Callable[[], Awaitable[Observation]]
log = logging.getLogger(__name__)
audit = logging.getLogger("bms.operator")


class Scheduler:
    """One bounded async scheduler. No worker shell, remote mutations or duplicate check executions."""

    def __init__(self, settings: Settings, store: Store, checks: list[tuple[CheckSpec, Probe]]):
        self.settings, self.store = settings, store
        self.checks = {spec.check_id: (spec, probe) for spec, probe in checks}
        if len(self.checks) != len(checks):
            raise ValueError("duplicate check ID")
        self.incident_policies = validate_policies(settings.incidents, set(self.checks))
        self.base_specs = {key: spec for key, (spec, _) in self.checks.items()}
        self.base_policies = dict(self.incident_policies)
        self.operator_settings = {"policies": {}, "agents": {}, "retention_days": None}
        try:
            data = operator_settings.read(store)
            self.apply_operator_settings(data)
        except (ValueError, TypeError, KeyError):
            log.error("Invalid operator settings; using file configuration")
        for spec, _ in self.checks.values():
            store.register(spec)
        self.tasks: dict[str, asyncio.Task] = {}
        self.started: dict[str, float] = {}
        self.due = {key: 0.0 for key in self.checks}
        self.stop_event = asyncio.Event()
        self.last_write_monotonic: float | None = None
        self.running = False
        self.failed = False
        self.next_retention = 0.0

    def apply_operator_settings(self, data, *, persist=False):
        data = deepcopy(data)
        specs, policies = operator_settings.validate(
            data, self.base_specs, self.base_policies, self.settings.sentinel)
        if persist:
            operator_settings.write(self.store, data)
            for line in operator_settings.changes(self.operator_settings, data) or ["no effective change"]:
                audit.info("operator settings saved: %s", line)
        self.operator_settings = data
        self.incident_policies.clear()
        self.incident_policies.update(policies)
        for key, spec in specs.items():
            self.checks[key] = (spec, self.checks[key][1])
            if persist:
                self.store.register(spec)
                self.due[key] = min(self.due[key], time.monotonic() + spec.interval)
        self.next_retention = 0.0

    async def _execute(self, spec: CheckSpec, probe: Probe):
        try:
            obs = await asyncio.wait_for(probe(), timeout=spec.timeout)
            if not isinstance(obs, Observation):
                raise TypeError("invalid probe result")
            if obs.observed_at > utc_now() + 1:
                raise ValueError("future observation")
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            obs = Observation(State.UNKNOWN, "probe_timeout")
        except Exception as exc:
            # Never log exception messages or credentials from remote adapters.
            log.warning("Probe %s failed (%s)", spec.check_id, type(exc).__name__)
            obs = Observation(State.UNKNOWN, "probe_error")
        policy = self.incident_policies.get(spec.check_id)
        if policy is None:
            self.store.record(spec.check_id, obs)
        else:
            self.store.record(spec.check_id, obs, incident_policy=policy)

    async def tick(self):
        now = time.monotonic()
        for key, task in list(self.tasks.items()):
            if task.done():
                del self.tasks[key]
                self.started.pop(key, None)
                task.result()  # A failed DB write must fail the scheduler, not look healthy.
                spec, _ = self.checks[key]
                self.due[key] = now + spec.interval + random.uniform(0, min(1, spec.interval * .05))
        for key in sorted(self.checks, key=lambda k: self.due[k]):
            if len(self.tasks) >= self.settings.concurrency:
                break
            if key not in self.tasks and now >= self.due[key]:
                spec, probe = self.checks[key]
                self.started[key] = now
                self.tasks[key] = asyncio.create_task(self._execute(spec, probe), name=key)
        if now >= self.next_retention:
            self.store.retention(utc_now() - (self.operator_settings["retention_days"] or self.settings.sample_retention_days) * 86400,
                                 self.settings.sample_limit_per_check)
            self.next_retention = now + self.settings.retention_interval
        self.store.heartbeat(utc_now())
        self.last_write_monotonic = time.monotonic()

    def healthy(self) -> bool:
        return (self.running and not self.failed and self.last_write_monotonic is not None
                and time.monotonic() - self.last_write_monotonic < self.settings.health_max_age
                and not any(t.done() and not t.cancelled() and t.exception() is not None for t in self.tasks.values())
                and not any(time.monotonic() - start > self.checks[key][0].timeout + max(1.0, 2*self.settings.scheduler_tick)
                            for key, start in self.started.items() if not self.tasks[key].done()))

    async def run(self):
        if self.running:
            raise RuntimeError("scheduler already running")
        self.running = True
        self.failed = False
        # A scheduler restart may run in a new asyncio event loop.
        self.stop_event = asyncio.Event()
        self.last_write_monotonic = None
        self.next_retention = 0.0
        self.due = {key: 0.0 for key in self.checks}
        try:
            while not self.stop_event.is_set():
                await self.tick()
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=self.settings.scheduler_tick)
                except TimeoutError:
                    pass
        except Exception:
            self.failed = True
            log.error("Scheduler failed; health disabled")
            raise
        finally:
            self.running = False
            for task in self.tasks.values():
                task.cancel()
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
            self.tasks.clear()
            self.started.clear()

    def stop(self):
        self.stop_event.set()
