"""Run scan and sync jobs with durable status and cross-process ownership."""

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from threading import Thread
from uuid import uuid4

from pydantic import JsonValue, TypeAdapter

from .models import TaskKind, TaskState
from .paths import atomic_write, runtime_path
from .store import AtlasStore, _file_lock, _root_aliases


type Progress = Callable[[str, float | None], None]
type TaskWork = Callable[[Progress], JsonValue]
_KINDS: tuple[TaskKind, ...] = ("scan", "sync")
_ACTIVE = ("queued", "running")
_STATES = TypeAdapter(dict[TaskKind, TaskState])


class TaskAlreadyRunningError(RuntimeError):
    """An Atlas process already owns the requested kind of job."""


class TaskManager:
    """Serialize each kind using a lease the OS releases when its owner exits."""

    def __init__(self, store: AtlasStore) -> None:
        self.store = store
        self.path = store.cache_dir / "tasks.json"

    @contextmanager
    def _status_lock(self) -> Iterator[dict[TaskKind, TaskState]]:
        store = self.store
        config, _ = store.load()
        roots = _root_aliases(config, store.roots)
        lock = runtime_path(self.path.with_suffix(".lock"), store.data_dir, roots)
        path = runtime_path(self.path, store.data_dir, roots)
        lock.parent.mkdir(parents=True, exist_ok=True)
        with _file_lock(lock, store.lock_timeout):
            try:
                states = _STATES.validate_json(path.read_bytes())
            except FileNotFoundError:
                states = {}
            before = states.copy()
            yield states
            if states != before:
                atomic_write(path, _STATES.dump_json(states, indent=2) + b"\n", store.data_dir, roots)

    def _lease(self, kind: TaskKind, stack: ExitStack) -> None:
        store = self.store
        config, _ = store.load()
        path = runtime_path(
            store.cache_dir / f"task-{kind}.lock", store.data_dir, _root_aliases(config, store.roots),
        )
        try:
            stack.enter_context(_file_lock(path, 0))
        except TimeoutError as exc:
            raise TaskAlreadyRunningError(f"A {kind} task is already running") from exc

    def status(self) -> dict[TaskKind, TaskState]:
        """Read both task states and mark abandoned work as failed."""
        with self._status_lock() as states:
            for kind in _KINDS:
                state = states.get(kind)
                if state is None or state.status not in _ACTIVE:
                    continue
                with ExitStack() as lease:
                    try:
                        self._lease(kind, lease)
                    except TaskAlreadyRunningError:
                        continue
                    states[kind] = state.model_copy(update={
                        "status": "failed", "finished_at": datetime.now(UTC),
                        "message": "Task interrupted", "error": "The task owner exited before finishing",
                    })
            return {kind: states.get(kind, TaskState(kind=kind)) for kind in _KINDS}

    def run(self, kind: TaskKind, work: TaskWork, *, background: bool = False) -> TaskState:
        """Reserve work before returning it as queued or executing it inline."""
        lease = ExitStack()
        try:
            with self._status_lock() as states:
                self._lease(kind, lease)
                state = TaskState(
                    task_id=uuid4().hex, kind=kind, status="queued", pid=os.getpid(),
                    queued_at=datetime.now(UTC), message="Queued",
                )
                states[kind] = state
            if not background:
                return self._execute(kind, work, lease)
            try:
                Thread(
                    target=self._execute, args=(kind, work, lease), name=f"atlas-{kind}", daemon=True,
                ).start()
            except Exception as exc:
                self._fail(kind, exc)
                raise
            return state
        except BaseException:
            lease.close()
            raise

    def _update(self, kind: TaskKind, **fields: object) -> TaskState:
        with self._status_lock() as states:
            state = states[kind].model_copy(update=fields)
            states[kind] = state
            return state

    def _fail(self, kind: TaskKind, exc: BaseException) -> TaskState:
        return self._update(
            kind, status="failed", finished_at=datetime.now(UTC), message="Task failed",
            error=f"{type(exc).__name__}: {exc}",
        )

    def _execute(self, kind: TaskKind, work: TaskWork, lease: ExitStack) -> TaskState:
        def progress(message: str, value: float | None = None) -> None:
            if value is not None and not 0 <= value <= 1:
                raise ValueError("Task progress must be between 0 and 1")
            fields = {} if value is None else {"progress": value}
            self._update(kind, message=message, **fields)

        with lease:
            try:
                self._update(
                    kind, status="running", started_at=datetime.now(UTC), progress=0.0,
                    message="Running",
                )
                result = work(progress)
                return self._update(
                    kind, status="succeeded", finished_at=datetime.now(UTC), progress=1.0,
                    message="Task succeeded", result=result,
                )
            except BaseException as exc:
                state = self._fail(kind, exc)
                if not isinstance(exc, Exception):
                    raise
                return state
