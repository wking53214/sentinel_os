"""Publishing the next version of SIGNET's registry: the root key holder's side.

Used by the commands a person runs with the root key in reach (scripts/signet_keys.py, scripts/evidence_source.py).
No worker and no checker imports this.
"""
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .signet_attestation import CUT_PURPOSE, cut_label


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


def publish_next(path: Path, root_dir: Path, root_key_id: str, build: Callable[[Any], Dict[str, Any]]) -> int:
    """Replace the registry at `path` with the body `build(registry now)` returns, signed with the root key. Whole or
    not at all. Returns the version."""
    from signet.keys import load as load_key
    from signet.registry import load_registry, public_key_hex, sign_registry

    root = load_key(root_dir, root_key_id)
    body = build(load_registry(path.read_bytes(), public_key_hex(root)))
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
