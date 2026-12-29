"""Synchronous host acknowledgements for receipts and review checkpoints."""

from __future__ import annotations

from functools import partial
import inspect
import sys
from typing import Callable, Optional

Recorder = Callable[[dict], Optional[bool]]


class RecordRejectedError(ValueError):
    """The host did not confirm a write. No untrusted callback value is included."""


def require_recorder(callback, kind="receipt") -> None:
    """Reject visibly deferred callbacks before consuming inputs or calling a provider."""
    if not callable(callback):
        raise TypeError(f"Expected a {kind} recorder")
    # Older Python uses asyncio's marker for coroutine-compatible callables.
    if sys.version_info < (3, 12):
        from asyncio import iscoroutinefunction
    else:
        from inspect import iscoroutinefunction
    while isinstance(callback, partial):
        callback = callback.func
    for target in (callback, getattr(type(callback), "__call__", None)):
        if (iscoroutinefunction(target) or inspect.isasyncgenfunction(target)
                or inspect.isgeneratorfunction(target)):
            raise TypeError(f"Expected a synchronous {kind} recorder")


def confirm_recorded(response, kind: str) -> None:
    """Accept conventional procedures and explicit success, never truthiness."""
    if response is None or response is True:
        return
    # A regular wrapper can return an unstarted coroutine. Do not run its body.
    if inspect.iscoroutine(response) and inspect.getcoroutinestate(response) == inspect.CORO_CREATED:
        response.close()
    raise RecordRejectedError(f"{kind} rejected the write")
