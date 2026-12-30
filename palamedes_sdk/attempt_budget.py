"""Optional host-side limit on fresh provider attempts, including failed calls.

Use one trusted local journal per budget. The host may instead supply its own
synchronous reservation function, for example to coordinate multiple machines.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
from threading import Lock

from .local_files import write_new_text
from .recording import confirm_recorded

_CONTRACT = "palamedes-attempt-budget/1"


class AttemptBudgetExceeded(ValueError):
    """The available attempts cannot cover the rest of the required calls."""


def _reserve_provider_attempt(callback, domain, stage, minimum):
    if callback is not None:
        event = {"domain": domain, "stage": stage, "minimum_calls": minimum}
        confirm_recorded(callback(event), "Provider attempt recorder")


def _canonical_line(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"


def _budget_header(limit):
    if type(limit) is not int or limit < 0:
        raise ValueError("Expected a nonnegative attempt limit")
    return {"contract": _CONTRACT, "max_attempts": limit}


def _check_event(event, available):
    if (not isinstance(event, dict) or set(event) != {"domain", "stage", "minimum_calls"}
            or not all(isinstance(s, str) and s.strip() and s.isprintable()
                       for s in (event["domain"], event["stage"]))
            or type(event["minimum_calls"]) is not int or event["minimum_calls"] < 1):
        raise ValueError("Invalid provider attempt")
    if event["minimum_calls"] > available:
        raise AttemptBudgetExceeded(
            f"Attempt budget has {available} left, need at least {event['minimum_calls']} for remaining calls"
        )


def _budget_summary(header, counts):
    used = sum(counts.values())
    return dict(header, attempts=used, remaining=header["max_attempts"] - used, by_domain=dict(counts))


def _read_journal(stream):
    # Require our exact encoding, including the newline after each complete write.
    # This also rejects duplicate keys and boolean substitutes for sequence numbers.
    try:
        line = stream.readline()
        header = _budget_header(json.loads(line)["max_attempts"])
        if _canonical_line(header).encode() != line:
            raise ValueError
        counts = Counter()
        for index, line in enumerate(stream):
            event = json.loads(line)
            event.pop("attempt")
            _check_event(event, header["max_attempts"] - index)
            if _canonical_line(dict(event, attempt=index + 1)).encode() != line:
                raise ValueError
            counts[event["domain"]] += 1
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Invalid or incomplete attempt budget") from None
    return _budget_summary(header, counts)


def _lock_budget(stream, write):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK if write else msvcrt.LK_NBRLCK, 1)
    else:
        import fcntl
        kind = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        fcntl.flock(stream.fileno(), kind | fcntl.LOCK_NB)


@contextmanager
def _locked_journal(path, *, write):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular attempt budget file")
        stream = path.open("r+b" if write else "rb")
    except OSError as exc:
        raise ValueError("Cannot open attempt budget") from exc
    with stream:
        try:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("Attempt budget file changed")
            _lock_budget(stream, write)
            report = _read_journal(stream)
        except (BlockingIOError, PermissionError) as exc:
            raise ValueError("Attempt budget is already in use") from exc
        except OSError as exc:
            raise ValueError("Cannot lock or read attempt budget") from exc
        # Do not translate exceptions raised by the host or its provider.
        yield stream, report


def create_attempt_budget(path, *, max_attempts: int) -> dict:
    """Initialize an exclusive local file. An existing limit is never reset."""
    header = _budget_header(max_attempts)
    write_new_text(Path(path).expanduser(), _canonical_line(header))
    return _budget_summary(header, Counter())


def inspect_attempt_budget(path) -> dict:
    """Read a closed journal without modifying it. Reservations are not proof of billing."""
    with _locked_journal(Path(path).expanduser(), write=False) as (_, report):
        return report


@contextmanager
def open_attempt_budget(path):
    """Yield a synchronous reserve_attempt callback. Hold the lock through the host operation."""
    path = Path(path).expanduser().absolute()
    with _locked_journal(path, write=True) as (stream, report):
        limit, used = report["max_attempts"], report["attempts"]
        mutex = Lock()

        def reserve(event):
            nonlocal used
            with mutex:
                if stream.closed:
                    raise ValueError("Attempt budget is closed")
                _check_event(event, limit - used)
                line = _canonical_line(dict(event, attempt=used + 1)).encode()
                try:
                    info = path.lstat()
                    if not os.path.samestat(info, os.fstat(stream.fileno())) or info.st_size != stream.tell():
                        raise ValueError("Attempt budget file changed")
                    stream.write(line)
                    stream.flush()
                    os.fsync(stream.fileno())
                except OSError as exc:
                    stream.close()
                    raise ValueError("Cannot save provider attempt") from exc
                used += 1

        yield reserve


def add_attempt_budget_command(sub):
    parser = sub.add_parser("attempt-budget", help="Create or inspect a local provider attempt limit.")
    parser.add_argument("--file", required=True, help="Private local journal for this budget.")
    parser.add_argument("--create", type=int, metavar="N", help="Create a new limit of N attempts.")
    parser.set_defaults(func=_budget_command)


def _budget_command(args):
    if args.create is None:
        report = inspect_attempt_budget(args.file)
    else:
        report = create_attempt_budget(args.file, max_attempts=args.create)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
