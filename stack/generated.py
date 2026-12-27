"""Values the install makes once and keeps: `generate:` sources, and the
passwords and names the Postgres piece needs before any cluster exists.

Each lives in a 600 file under `<stack dir>/.generated/<tag>`, made on first
use and read back after, so a rerun never rotates a value a running app holds.
"""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path


def generated(stack_dir: Path, tag: str, nbytes: int) -> str:
    """The value kept under `tag`, made now if it is not there yet: `nbytes`
    random bytes as URL-safe base64. URL-safe so a Fernet key reads it (cabal's
    master key is one, 32 bytes; standard base64 puts a "+" or "/" in three keys
    of four, and cabal 0.7 refused to start on one, the stranger run of
    2026-12-13). Every other consumer takes any string, so one alphabet serves
    all, and a password with no "/" or "@" sits in a URL without escaping."""
    keep = stack_dir / ".generated" / tag
    keep.parent.mkdir(mode=0o700, exist_ok=True)
    if keep.exists():
        return keep.read_text()
    value = base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).decode()
    fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value)
    return value


def kept(stack_dir: Path, tag: str) -> str:
    """The value under `tag` if it was made on this machine, else ""."""
    keep = stack_dir / ".generated" / tag
    return keep.read_text() if keep.exists() else ""
