"""One writer at a time for a file that is read, changed and written again.

Two programs that each read a list, add a line and write it back would lose one of the lines. A lock is a
file next to the list, created in a way that only one of them can succeed in; the others wait their turn.

Standard library only.
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import Iterator

#: Another writer is waited for this long; a lock older than STALE_S was left by a crash.
WAIT_S = 10
STALE_S = 60


@contextlib.contextmanager
def alone(path: "str | Path") -> Iterator[None]:
    """Holds the lock of a file while the block runs: the file is path plus ".lock", and it goes away at the end.

    A lock that is older than STALE_S is taken over. If it is not free after WAIT_S, TimeoutError, and the lock of the
    other writer is left where it is.
    """
    path = Path(path)
    lock = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):  # on Windows, one that is just being removed is a PermissionError
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > STALE_S:
                    lock.unlink()
                    continue
            if time.monotonic() > deadline:
                raise TimeoutError(f"{lock}: somebody else is writing {path.name}, or left this file behind.") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()
