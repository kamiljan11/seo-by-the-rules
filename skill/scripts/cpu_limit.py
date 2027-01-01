"""Limits on the computing time and the memory of one piece of work. Waiting for the network does not count.

Text of a strange site can make a harmless-looking pattern run for hours. Patterns are written to avoid that;
this is the net under all of them."""
from __future__ import annotations

import contextlib
import resource
import signal
import threading
from collections.abc import Iterator


class TooSlow(Exception):
    """The work did not end within its share of computing time."""


# what the text of a page can raise in a check; a fault of one page or one check must not end the whole audit
PAGE_FAULTS = (TooSlow, RecursionError, ValueError, OverflowError, TypeError, AttributeError, LookupError)


MEMORY = 4 * 1024**3  # bytes one piece of work on a strange site may use


def _stop(_sig: int, _frame: object) -> None:
    raise TooSlow("took too much computing time")


@contextlib.contextmanager
def cpu_limit(seconds: float) -> Iterator[None]:
    """Raises TooSlow inside the block. Not nested; outside the main thread, where signals do not arrive, there is no limit."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    before = signal.signal(signal.SIGVTALRM, _stop)
    signal.setitimer(signal.ITIMER_VIRTUAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, before)


@contextlib.contextmanager
def memory_cap(most: int = MEMORY) -> Iterator[None]:
    """A strange site must not fill the memory of this computer. Only for this work: a browser started later needs more address space."""
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    fits = [n for n in (most, soft, hard) if n != resource.RLIM_INFINITY]
    resource.setrlimit(resource.RLIMIT_AS, (min(fits), hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_AS, (soft, hard))


def reason(exc: Exception) -> str:
    """Never the message of the error: it can quote the page."""
    return {TooSlow: "took too much computing time", RecursionError: "nested too deep"}.get(type(exc), f"unreadable value ({type(exc).__name__})")
