"""What KeepCool writes in a project stays in that project.

A project is somebody else's files. It may have come from anywhere, and any file or folder in it may be a link (a symbolic
one, which git makes when it clones, or a Windows junction) that leads to another place on this machine. To write through
one is to change a file that has nothing to do with the project: a start-up script, or the settings of another program.

So whatever is written, made, renamed or deleted in a project goes through place() first, which gives a path back only if
no name on the way from the folder of the project to it, its own included, is a link. A link that leads to another place in
the same project is refused too: a rule without exceptions is the one that is kept. The folder of the project itself may be
reached through a link, which is the choice of the person: it is followed once, and what counts is what is below it.
The folder of git is refused as well, under any name it has, because what is in there can be run.

What this does not cover is the moment between the check and the write. A project does not change by itself while
KeepCool runs, so a path is checked when it is about to be used, and again after what may take long: a command of the
project, or a page that waited for a person. The commands of a project are approved by a person, and a hostile one could
do worse than plant a link. Hard links are not looked for, because git makes none, but write() puts a new file in the place
of the old one, so nothing is written into a file that has another name somewhere else.

Reading is not looked at here. Nor is the .keepcool folder of the user, which the user may well have made a link of.

Standard library only.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from . import formats

_REPARSE_POINT = 0x400  # the Windows flag of a name that is handled in a way of its own
_NAME_SURROGATE = 0x20000000  # and the one that says that the name stands for another place: links and junctions, not the files a cloud drive has not fetched yet


class Outside(OSError):
    """What would be written is not in the project, or a link is on the way to it. The message says which."""


def is_link(path: "str | os.PathLike[str]") -> bool:
    """A symbolic link or, on Windows, a junction or anything else that leads to another place. False if nothing is there."""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(found.st_mode):
        return True
    return bool(getattr(found, "st_file_attributes", 0) & _REPARSE_POINT and getattr(found, "st_reparse_tag", 0) & _NAME_SURROGATE)


def place(project: "str | os.PathLike[str]", path: "str | os.PathLike[str]") -> Path:
    """The path, if what is written there lands in the project: with no link on the way, and not in the folder of git.

    It need not be there. Outside if it cannot be used. What is returned starts from where the project really is.
    """
    if "\0" in str(project) or "\0" in str(path):
        raise Outside("a path with a NUL character in it is not a place in a project.")
    root = Path(project).resolve()
    below = _below(root, Path(os.path.abspath(path)))
    if below is None:
        raise Outside(f"{path}: not inside the project {root.name}, so nothing is written there.")
    here = root
    for name in below.parts:
        if os.name == "nt" and ":" in name:  # "file:stream" is a hidden part of another file on Windows, and no name KeepCool writes has a colon
            raise Outside(f"{here / name}: a name with a colon in it is not written in a project (on Windows it names a stream of another file).")
        here = here / name
        if is_link(here):
            raise Outside(f"{here}: this is a link, and nothing in a project is written or deleted through one. Put a real file or folder in its place.")
    if any(name.casefold() == ".git" for name in (*below.parts, *Path(os.path.realpath(here)).parts[len(root.parts) :])):  # once more as the disk calls it: on Windows GIT~1 may be .git
        raise Outside(f"{here}: this is in the folder of git, where nothing is written.")
    return here


def _below(root: Path, path: Path) -> "Path | None":
    """The path as it goes on from the project, which may have been named through a link or by a short name. None if it is not in it."""
    if path.is_relative_to(root):
        return path.relative_to(root)
    for above in (*reversed(path.parents), path):  # from the top: the project is the first that leads there, and what comes after is not followed
        if Path(os.path.realpath(above)) == root:
            return path.relative_to(above)
    return None


def write(project: "str | os.PathLike[str]", path: "str | os.PathLike[str]", content: bytes) -> None:
    """A whole file of a project, in one move, in the place of the one that may be there. Its folder is made if needed."""
    formats._replace(place(project, path), content)


def copy(project: "str | os.PathLike[str]", source: Path, path: "str | os.PathLike[str]") -> None:
    """A copy of a file, as a file of a project."""
    write(project, path, source.read_bytes())
