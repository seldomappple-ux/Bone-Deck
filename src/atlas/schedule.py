"""Persistent automatic scans while the local server is running."""
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal

import anyio
from pydantic import AwareDatetime

from .catalog import run_scan
from .models import AtlasModel, TaskState
from .paths import atomic_write, runtime_path
from .store import _file_lock, _root_aliases
from .tasks import TaskAlreadyRunningError, TaskManager


class ScheduleUpdate(AtlasModel):
    frequency: Literal["off", "daily", "weekly"]


class ScanSchedule(ScheduleUpdate):
    frequency: Literal["off", "daily", "weekly"] = "off"
    last_run_at: AwareDatetime | None = None
    next_run_at: AwareDatetime | None = None

    def advance(self, now: datetime):
        days = {"off": 0, "daily": 1, "weekly": 7}[self.frequency]
        self.next_run_at = now + timedelta(days=days) if days else None


class ScanScheduler:
    def __init__(self, manager: TaskManager, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.manager = manager
        self.store = manager.store
        self.clock = clock

    def _paths(self):
        roots = _root_aliases(self.store.load()[0], self.store.roots)
        base = self.store.data_dir
        return runtime_path(base / "scan-schedule.json", base, roots), roots

    def read(self) -> ScanSchedule:
        path, _ = self._paths()
        try:
            return ScanSchedule.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return ScanSchedule()

    def update(self, body: ScheduleUpdate) -> ScanSchedule:
        return self._change(body)[0]

    def run_due(self) -> TaskState | None:
        return self._change(None)[1]

    def _change(self, body: ScheduleUpdate | None):
        path, roots = self._paths()
        if body is None and not path.exists():
            return ScanSchedule(), None
        self.store.data_dir.mkdir(parents=True, exist_ok=True)
        lock = runtime_path(path.with_suffix(".lock"), self.store.data_dir, roots)
        with _file_lock(lock, self.store.lock_timeout):
            state = self.read()
            now = self.clock()
            task = None
            if body is not None:
                if state.frequency == body.frequency:
                    return state, None
                state.frequency = body.frequency
            else:
                if state.frequency == "off" or not state.next_run_at or now < state.next_run_at:
                    return state, None
                try:
                    task = run_scan(self.manager, background=True)
                except TaskAlreadyRunningError:
                    pass  # Skip this slot without recording an automatic start.
                else:
                    state.last_run_at = now
            state.advance(now)
            atomic_write(path, state.model_dump_json(indent=2).encode(), self.store.data_dir, roots)
            return state, task

    async def _poll(self):
        while True:
            try:
                await anyio.to_thread.run_sync(self.run_due)
            except Exception:
                logging.exception("Automatic scan check failed")
            await anyio.sleep(60)

    @asynccontextmanager
    async def lifespan(self, app):
        async with anyio.create_task_group() as group:
            group.start_soon(self._poll)
            try:
                yield
            finally:
                group.cancel_scope.cancel()
