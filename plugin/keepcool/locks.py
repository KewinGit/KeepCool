"""One writer at a time for a file that is read, changed and written again.

Two programs that each read a list, add a line and write it back would lose one of the lines. A lock is a
file next to the list that only one of them can hold; the others wait their turn. What holds it is the
operating system, on the open file: the lock of a program that dies is free at once, and a slow program
keeps its own for as long as it needs. Nothing is guessed from the age of the file.

Standard library only.
"""

from __future__ import annotations

import contextlib
import errno
import os
import random
import time
from pathlib import Path
from typing import Iterator

from . import formats

if os.name == "nt":
    import msvcrt
else:
    import fcntl

#: Another writer is waited for this long. A person may be waiting in front of a page meanwhile.
WAIT_S = 10

#: How long one who waits pauses before asking again: short, and different each time. With one fixed pace for all, those who come and
#: go all the time take the lock again and again, and one who waits may come too late every time.
_PAUSE_S = (0.001, 0.02)


class Busy(OSError):
    """Somebody else has held the lock for longer than WAIT_S. Not a TimeoutError, which a server would take for a connection that is lost."""


@contextlib.contextmanager
def alone(path: "str | Path") -> Iterator[None]:
    """Holds the lock of a file while the block runs: the lock is a file, path plus ".lock", and it goes away at the end.

    It works between programs and between threads of one program. A lock file left behind is only a file, and is used
    like a new one. If the lock is not free after WAIT_S, Busy. What the disk refuses (no such folder, no permission) is raised as it is.
    """
    path = Path(path)
    lock = path.with_name(path.name + ".lock")
    handle = _taken(lock)
    try:
        yield
    finally:
        _let_go(handle, lock)


def _taken(lock: Path) -> int:
    """The lock file, open and held."""
    deadline = time.monotonic() + WAIT_S
    while True:
        handle = _opened(lock)
        try:
            while not _held(handle):
                if time.monotonic() > deadline:
                    raise Busy(f"{lock}: somebody else has been writing for more than {WAIT_S} seconds. Try again later.")
                time.sleep(random.uniform(*_PAUSE_S))
            if _in_place(handle, lock):
                return handle
        except BaseException:
            os.close(handle)
            raise
        os.close(handle)  # whoever held it removed it: the lock that counts is another file now


def _opened(lock: Path) -> int:
    if lock.is_symlink():  # a project can come from anywhere, and a link would make or lock a file somewhere else
        raise OSError(f"{lock}: this is a link, and a lock must be a file of its own.")

    def attempt() -> int:
        return os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o666)

    return formats._patiently(attempt) if os.name == "nt" else attempt()  # on Windows, one that is just being removed is refused for a moment


def _held(handle: int) -> bool:
    """Takes the lock if it is free. False if somebody has it."""
    try:
        if os.name == "nt":
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise  # a disk that has no locks, for example: waiting would not help
        return False
    return True


def _in_place(handle: int, lock: Path) -> bool:
    """Whether the open file is still the one with that name. Windows does not let an open file be removed; elsewhere it can be."""
    if os.name == "nt":
        return True
    try:
        return os.path.samestat(os.fstat(handle), os.stat(lock, follow_symlinks=False))
    except FileNotFoundError:
        return False


def _let_go(handle: int, lock: Path) -> None:
    """Frees the lock and removes its file, without ever removing the one somebody else holds.

    Elsewhere than on Windows the file goes while it is still held, so whoever was waiting for it finds that it is
    not in place any more. Windows removes only a file that nobody has open: if somebody is waiting, they will do it.
    """
    try:
        if os.name == "nt":
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        elif _in_place(handle, lock):
            os.unlink(lock)
    except OSError:
        pass  # closing the file frees the lock in any case
    finally:
        os.close(handle)
    if os.name == "nt":
        with contextlib.suppress(OSError):
            os.unlink(lock)
