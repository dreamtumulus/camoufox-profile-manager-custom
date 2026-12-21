"""The onboarding trail: one JSON line for each thing that happens after Onboard is pressed.

Kept apart from the application's own log, in `rpa-onboarding.log` beside the
database, so that what went wrong in an onboarding can be counted and looked
up later. A new file is begun each midnight and only the day before is kept.

Every line says which press it belongs to (`run_id`), which round of orders
(`round`) and which account (`profile`, `name`, `email`); then the step, what
happened in it, and whatever else is known: how long it took, the result,
the platform's code and words, the address without its query.

What is never written: an authorize link, an authorization code, an API key,
a password, or the query or fragment of any address. An error is written by
its type and the places in this app's code it went through, never by its
message, which may quote any of those.

A run also keeps its own lines, as they were written to the file, so that the
whole run can be handed to the RPA platform once it is over (`log_upload`).
A run that goes on for very long keeps its first lines and its last.
"""

import contextvars
import json
import logging
import logging.handlers
import secrets
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FILE_NAME = "rpa-onboarding.log"

_log = logging.getLogger("camoufox_pm.rpa_onboarding.trail")
_log.propagate = False
_log.setLevel(logging.INFO)
_handler: logging.Handler | None = None

#: Fields that hold an address: written without the query, the fragment or a user.
_ADDRESSES = ("url", "from_url", "to_url")
#: Never written, whatever a caller passes.
_SECRETS = (
    "link",
    "auth_link",
    "code",
    "code_state",
    "key",
    "api_key",
    "password",
    "token",
    "cookie",
    "authorization",
)
#: How many of a run's lines are kept for its upload: the first, and the last.
HEAD_LINES = 500
TAIL_LINES = 4000


@dataclass
class Run:
    """One press of Onboard or Retry, and the account it was for."""

    run_id: str
    profile: str
    name: str
    email: str
    trigger: str
    round: int = 0
    #: A small number for each tab, by the page object's identity, in the order seen.
    tabs: dict[int, int] = field(default_factory=dict)
    #: The run's lines as the file has them: the first, the last, and how many between were let go.
    head: list[str] = field(default_factory=list)
    tail: deque[str] = field(default_factory=lambda: deque(maxlen=TAIL_LINES))
    dropped: int = 0
    #: True once its lines were taken to be uploaded; what is written later is not kept.
    taken: bool = False

    def keep(self, text: str) -> None:
        if self.taken:
            return
        if len(self.head) < HEAD_LINES:
            self.head.append(text)
            return
        if len(self.tail) == TAIL_LINES:
            self.dropped += 1
        self.tail.append(text)

    def take(self) -> tuple[list[str], int]:
        """The lines kept and how many were let go between them. A run is taken once."""
        self.taken = True
        lines = [*self.head, *self.tail]
        self.head, self.tail = [], deque(maxlen=TAIL_LINES)
        return lines, self.dropped


_runs: dict[str, Run] = {}
#: Told of a run that a new press for the same account is about to replace.
on_replaced: Callable[[Run], None] | None = None
#: The profile whose onboarding the running code is doing, for code that is not told it.
_acting: contextvars.ContextVar[str | None] = contextvars.ContextVar("rpa_trail", default=None)


def open_in(folder: str | Path) -> Path:
    """Write the trail into this folder from now on. Opening it again changes nothing."""
    global _handler
    path = Path(folder).expanduser().resolve() / FILE_NAME
    if _handler is not None:
        if Path(getattr(_handler, "baseFilename", "")) == path:
            return path
        close()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.TimedRotatingFileHandler(
        path, when="midnight", backupCount=1, encoding="utf-8", delay=True
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(handler)
    _handler = handler
    return path


def close() -> None:
    global _handler
    if _handler is not None:
        _log.removeHandler(_handler)
        _handler.close()
        _handler = None


def begin(profile_id: str, name: str, email: str, trigger: str) -> str:
    """A press: a new run for this account. Returns its id."""
    previous = _runs.get(profile_id)
    if previous is not None and not previous.taken and on_replaced is not None:
        try:
            on_replaced(previous)
        except Exception:  # noqa: BLE001 - what is done with the run before must not stop the press
            pass
    # Sixteen characters: the RPA platform takes the id as the name of the uploaded log.
    run = Run(secrets.token_hex(8), profile_id, name or "", email or "", trigger)
    _runs[profile_id] = run
    return run.run_id


def run_of(profile_id: str) -> Run | None:
    """The account's run now: the one its newest press began."""
    return _runs.get(profile_id)


def open_runs() -> list[Run]:
    """Every run whose lines have not been taken yet."""
    return [run for run in _runs.values() if not run.taken]


def next_round(profile_id: str) -> int:
    run = _runs.get(profile_id)
    if run is None:
        return 0
    run.round += 1
    return run.round


def tab_of(profile_id: str, page: Any) -> int | None:
    """The tab's number in this run: 1 for the first tab seen, and so on."""
    run = _runs.get(profile_id)
    if run is None or page is None:
        return None
    return run.tabs.setdefault(id(page), len(run.tabs) + 1)


@contextmanager
def acting(profile_id: str) -> Iterator[None]:
    """What runs inside is done for this profile's onboarding."""
    token = _acting.set(profile_id)
    try:
        yield
    finally:
        _acting.reset(token)


def acting_for() -> str | None:
    return _acting.get()


def started() -> float:
    return time.monotonic()


def ms_since(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def address(url: Any) -> str:
    """An address safe to write: scheme, host and path; never a query, fragment or user."""
    try:
        parts = urlsplit(str(url or ""))
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return ""
    if not parts.scheme:
        return ""
    if not host:
        return f"{parts.scheme}:{parts.path}" if parts.scheme == "about" else f"{parts.scheme}:"
    return f"{parts.scheme}://{host}{port}{parts.path}"


def locations(exc: BaseException) -> list[str]:
    """Where an error went through, as file:line function, without its message."""
    return [
        f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)
    ]


def log(
    profile_id: str | None, step: str, event: str, *, level: str = "INFO", **fields: Any
) -> None:
    """Write one line. Never raises: the trail must not stand in the onboarding's way.

    Without a profile, the line is for the onboarding the running code is
    `acting` for; code that runs for anything else (the older onboarding
    page shares the sign-in helpers) writes nothing.
    """
    if _handler is None:
        return
    try:
        profile_id = profile_id or acting_for()
        if not profile_id:
            return
        run = _runs.get(profile_id)
        line: dict[str, Any] = {
            "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "level": level,
            "run_id": run.run_id if run else None,
            "trigger": run.trigger if run else None,
            "round": run.round if run else None,
            "profile": profile_id,
            "name": run.name if run else None,
            "email": run.email if run else None,
            "step": step,
            "event": event,
        }
        for key, value in fields.items():
            if key in _SECRETS or value is None:
                continue
            line[key] = address(value) if key in _ADDRESSES else value
        text = json.dumps(
            {k: v for k, v in line.items() if v is not None}, ensure_ascii=False, default=str
        )
        _log.log(logging.getLevelName(level), text)
        if run is not None:
            run.keep(text)
    except Exception:  # noqa: BLE001 - a line that cannot be written is left out
        pass


def error(profile_id: str | None, step: str, event: str, exc: BaseException, **fields: Any) -> None:
    """Write an error by its type and where it went through, never by its message."""
    log(
        profile_id,
        step,
        event,
        level=fields.pop("level", "WARNING"),
        error=type(exc).__name__,
        trace=locations(exc),
        **fields,
    )


def systems(targets: Any) -> list[dict[str, Any]]:
    """The systems of a press as the trail writes them; whatever a system cannot tell is left out."""
    described = []
    for target in targets or []:
        params = getattr(target, "params", None)
        order = getattr(target, "order_apply", None)
        one = {
            "code": getattr(target, "code", None),
            "name": getattr(target, "name", None),
            "version": getattr(target, "version", None),
            "order": None if not hasattr(target, "order_apply") else order is not None,
            # The keys only: what is filled in is the person's, not the trail's.
            "params": sorted(params) if isinstance(params, dict) else None,
        }
        described.append({key: value for key, value in one.items() if value is not None})
    return described


def pid_of(manager: Any, profile_id: str) -> int | None:
    """The browser's process id, when the manager can say it."""
    sessions = getattr(getattr(manager, "browser_sessions", None), "active_sessions", None)
    session = sessions.get(profile_id) if isinstance(sessions, dict) else None
    return getattr(session, "process_id", None)


def failure(exc: Any) -> dict[str, Any]:
    """What an onboarding error says that may be written: its code and the platform's."""
    said: dict[str, Any] = {"reason": getattr(exc, "code", None) or type(exc).__name__}
    platform_code = getattr(exc, "platform_code", None)
    if platform_code:
        said["platform_code"] = platform_code
        # The platform's own words: they say why, and quote no link or code.
        said["platform_message"] = str(exc)
    status = getattr(exc, "platform_status", None)
    if status:
        said["http_status"] = status
    return said
