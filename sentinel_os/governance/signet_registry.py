"""Publishing the next version of SIGNET's registry: the root key holder's side.

Used by the commands a person runs with the root key in reach (scripts/signet_keys.py, scripts/evidence_source.py).
No worker and no checker imports this.
"""
import contextlib
import fcntl
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from .signet_attestation import CUT_PURPOSE, ENV_MIN_VERSION, cut_label


def held_until(text: str) -> Tuple[int, str]:
    """"<row id>:<that row's 64 hex hash>", as a command takes it."""
    row_id, _, row_hash = text.partition(":")
    if not row_id.isdigit() or int(row_id) < 1 or len(row_hash) != 64 or set(row_hash) - set("0123456789abcdef"):
        raise ValueError("it is a row's id, a colon and that row's whole hash")
    return int(row_id), row_hash


def cut_for(key_id: str, last: Optional[Tuple[int, str]]) -> Dict[str, bytes]:
    """The registry purpose that says up to which row a revoked key was still its owner's; {} when nothing it
    signed is to count."""
    return {CUT_PURPOSE + key_id: cut_label(key_id, *last)} if last else {}


@contextlib.contextmanager
def one_at_a_time(path: Path) -> Iterator[None]:
    """Whoever publishes the registry at `path` next waits until this is over."""
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def publish_next(path: Path, root_dir: Path, root_key_id: str, build: Callable[[Any], Dict[str, Any]],
                 current: Optional[int] = None) -> int:
    """Replace the registry at `path` with the body `build(registry now)` returns, signed with the root key. Whole or
    not at all. Returns the version. Call it under one_at_a_time.

    `current` is the version in use everywhere, as the caller was told; the MIN_VERSION setting says the same. An older
    file is refused: what it would publish has the number of a registry that is already out, and could bring back a key
    that one cancelled. A newer one is not: a change that was cut short is finished from it."""
    from signet.keys import load as load_key
    from signet.registry import load_registry, public_key_hex, sign_registry

    root = load_key(root_dir, root_key_id)
    now = load_registry(path.read_bytes(), public_key_hex(root))
    least = int(os.getenv(ENV_MIN_VERSION, "").strip() or 0)
    if not least and current is None:
        raise ValueError(f"say which version is in use now, with --current-version or {ENV_MIN_VERSION}: an older copy "
                         f"could bring back a key that was cancelled")
    if now.version < max(least, current or 0):
        raise ValueError(f"{path} is version {now.version}, and version {max(least, current or 0)} is in use: start "
                         f"from that one")
    body = build(now)
    text = sign_registry(body, root, root_key_id)
    part = path.with_name(f".{path.name}.part")
    with open(part, "w", encoding="ascii") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    part.chmod(0o644)
    os.replace(part, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return body["version"]
