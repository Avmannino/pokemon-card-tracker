"""Built responses (the collection and the dashboard), reused until
something changes.

Building them reads every card's price history, which takes seconds on
Render's free instance, so they're built once and served from memory.
Anything that changes the data clears them: main.py after every write
request, price_sync after a sync, when it also rebuilds them so the next
page load is instant. They also expire after a few minutes, as a safety net
for edits made straight in Supabase and so time-based figures (1D changes,
the chart's latest point) keep moving.

Every change also gives the shared data version (in app_state) a new value.
A build is only reused while the version it was built from is still
current, so a change made through one backend process (or a deploy's new
instance) refreshes what the others built too. Open pages compare it, via
/api/refresh-status, to know when to reload.
"""

import threading
import time
import uuid
from typing import Any, Callable

from .services import state_store


MAX_AGE_SECONDS = 600
VERSION_KEY = "data_version"

_lock = threading.RLock()
_builder: Callable[[], Any] | None = None
_value: Any = None
_built_at = 0.0
_built_generation = -1
_built_version: Any = None
# Bumped by every change, so a build that started before the change is
# never treated as current.
_generation = 0


def register(builder: Callable[[], Any]) -> None:
    global _builder
    _builder = builder


def version() -> str | None:
    """The shared data version: a new value after every change. None until
    the first one."""
    return state_store.get(VERSION_KEY)


def _fresh(current_version: Any) -> bool:
    return (
        _built_generation == _generation
        and _built_version == current_version
        and time.monotonic() - _built_at < MAX_AGE_SECONDS
    )


def get() -> Any:
    """The current build, building it first if needed. Concurrent callers
    share one build."""
    global _value, _built_at, _built_generation, _built_version

    # Read before building, so a change made during the build makes the
    # next call build again.
    current_version = version()
    if _fresh(current_version):
        return _value

    with _lock:
        if _fresh(current_version):
            return _value

        generation = _generation
        value = _builder()
        _value, _built_at, _built_generation, _built_version = (
            value, time.monotonic(), generation, current_version,
        )
        return value


def invalidate() -> None:
    global _generation, _value
    _generation += 1
    _value = None


def changed() -> None:
    """The data changed: drops this process's build and gives the shared
    version a new value, so other processes and open pages notice."""
    invalidate()
    state_store.set(VERSION_KEY, uuid.uuid4().hex)


def rebuild() -> None:
    """After a sync: marks the data changed and builds it again right away."""
    changed()
    if _builder is not None:
        get()
