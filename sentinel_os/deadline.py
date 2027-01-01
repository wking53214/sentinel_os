"""One limit for a whole call. A socket timeout starts again with every byte
that arrives, so a peer that sends one byte at a time is never late."""
import queue
import threading
from typing import Any, Callable


def within(seconds: float, call: Callable[[], Any]) -> Any:
    """What `call` returns or raises, or TimeoutError once `seconds` are over.
    A call that is late is left behind on its own thread and its answer is
    dropped, so `call` must be one whose answer may be lost."""
    answer: "queue.Queue[tuple]" = queue.Queue(1)

    def run() -> None:
        try:
            answer.put((True, call()))
        except BaseException as exc:  # handed to the caller below
            answer.put((False, exc))

    threading.Thread(target=run, daemon=True, name="within-deadline").start()
    try:
        worked, value = answer.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError(f"no answer within {seconds:g} s") from None
    if not worked:
        raise value
    return value
