"""Links for the tests: symbolic ones where the system lets a test make them, and junctions and short names on Windows."""

import ctypes
import os
import subprocess
import unittest
from pathlib import Path


def link(target: Path, place: Path) -> None:
    """A symbolic link at place that leads to target, which need not be there. Skips the test if the system makes none."""
    place.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, place, target_is_directory=target.is_dir())
    except FileExistsError:
        raise
    except (OSError, NotImplementedError):
        raise unittest.SkipTest("this system does not let the test make a symbolic link") from None


def junction(target: Path, place: Path) -> None:
    """A Windows junction at place that leads to the folder target. It needs no privilege. Skips the test elsewhere."""
    if os.name != "nt":
        raise unittest.SkipTest("junctions are a Windows thing")
    place.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(place), str(target)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    if done.returncode:
        raise unittest.SkipTest("this disk has no junctions")


def link_folder(target: Path, place: Path) -> None:
    """A link to a folder: a symbolic one or, on a Windows that lets no user make one, a junction."""
    try:
        link(target, place)
    except unittest.SkipTest:
        junction(target, place)


def short_name(path: Path) -> Path:
    """The short name that Windows gave a file or a folder. Skips the test where there is none."""
    if os.name != "nt":
        raise unittest.SkipTest("short names are a Windows thing")
    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer)) or Path(buffer.value).name.lower() == path.name.lower():
        raise unittest.SkipTest("this disk keeps no short names")
    return path.with_name(Path(buffer.value).name)
