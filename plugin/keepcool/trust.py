"""The commands of a project run only after a person has said yes, in a page, on this machine.

A project declares its commands in keepcool.json. A project can come from anywhere, so a command written
there is shown whole, the first time and whenever its line changes, in a local page with "Approve" and
"Reject". The answers are written by the server of that page, in approved.json in the user's .keepcool
folder, never in the project. A yes given in a chat is not enough: a project made to do harm could talk an
assistant into approving itself.

What is approved is exactly the line: the program, its arguments one by one, the folder it runs in, for the
project in that folder. The name of the command does not count, and neither does the content of the scripts
it starts: who adopts somebody else's project reads its scripts before saying yes.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import formats, pages, rounds
from .pageserver import PageServer, run

TRUST_ASSETS = pages.ASSETS / "trust"

#: A list being written by somebody else is waited for this long; a lock older than this was left by a crash.
_LOCK_WAIT_S = 10
_LOCK_STALE_S = 60


class NothingToAsk(ValueError):
    """There is no command to show: all are decided already, or none is written as it should."""


def default_home() -> Path:
    return Path.home() / ".keepcool"


def _line(project: "str | Path", command: dict) -> "tuple[str, tuple[str, ...], str]":
    """What identifies a command: the project, the program with its arguments, the folder it runs in."""
    folder = os.path.normcase(str(Path(project).resolve()))
    return folder, tuple(command["run"]), command.get("cwd") or "."


def _decided(home: "Path | None") -> "dict[tuple, dict]":
    """The decisions on file, by line. An entry that is not whole decides nothing."""
    path = (home or default_home()) / "approved.json"
    try:
        entries = formats.read(path, "approved")["commands"]
    except FileNotFoundError:
        return {}
    found: "dict[tuple, dict]" = {}
    for entry in entries:
        run, project = entry.get("run"), entry.get("project")
        whole = isinstance(project, str) and isinstance(run, list) and run and all(isinstance(part, str) for part in run) and isinstance(entry.get("cwd", "."), str)
        if whole and entry.get("state") in ("approved", "rejected"):
            found[_line(project, entry)] = entry
    return found


def is_approved(project: "str | Path", command: dict, home: "Path | None" = None) -> bool:
    """True if a person has said yes to this very line, for this project, on this machine."""
    try:
        rounds.check_command(command)
    except rounds.RoundError:
        return False
    return _decided(home).get(_line(project, command), {}).get("state") == "approved"


def allowed(project: "str | Path", home: "Path | None" = None) -> "Callable[[dict], bool]":
    """The question that rounds and scenes ask before running a command of this project."""
    return lambda command: is_approved(project, command, home)


def commands(project: "str | Path", home: "Path | None" = None) -> "list[dict]":
    """The commands a project declares: name, line, what uses each, and its state.

    The state is "new", "approved", "rejected", or "broken" for one that is not written as it should.
    """
    project = Path(project).resolve()
    path = project / "keepcool" / "keepcool.json"
    config = formats.read(path, "config") if path.is_file() else {}
    decided, uses, found = _decided(home), _uses(project, config), []
    for name, command in config.get("commands", {}).items():
        try:
            rounds.check_command(command)
        except rounds.RoundError as error:
            found.append({"name": name, "state": "broken", "problem": str(error)})
            continue
        state = decided.get(_line(project, command), {}).get("state", "new")
        found.append({"name": name, "run": command["run"], "cwd": command.get("cwd") or ".", "uses": uses.get(name, []), "state": state})
    return found


def _uses(project: Path, config: dict) -> "dict[str, list[str]]":
    """What each command is for, as far as the files of the project say: sources, scenes, rules, the hook."""
    uses: "dict[str, list[str]]" = {}

    def add(command: Any, what: str) -> None:
        if isinstance(command, str):
            uses.setdefault(command, []).append(what)

    for name, source in config.get("sources", {}).items():
        if isinstance(source, dict):
            add(source.get("command"), f"source: {name}")
    for path in sorted((project / "keepcool" / "scenes").glob("*.json")):
        with contextlib.suppress(formats.FormatError):
            add(formats.read(path, "scene").get("command"), f"scene: {path.stem}")
    with contextlib.suppress(formats.FormatError, FileNotFoundError):
        for rule in formats.read(project / "keepcool" / "rules.json", "rules")["rules"]:
            acts = rule.get("acts")
            if isinstance(acts, dict):
                add(acts.get("command"), f"rule: {rule.get('text') or rule.get('id')}")
    add(config.get("hook"), "after an approval")
    return uses


class TrustServer(PageServer):
    """The page where commands are approved. It remembers what it showed, and only that can be approved."""

    def __init__(self, *, project: "str | Path", names: "list[str] | None" = None, home: "Path | None" = None, **options: Any) -> None:
        self._trust_home = Path(home) if home is not None else default_home()
        project = Path(project).resolve()
        asked: "dict[tuple, dict]" = {}
        for entry in commands(project, self._trust_home):
            if entry["state"] == "broken" or (names is None and entry["state"] != "new") or (names is not None and entry["name"] not in names):
                continue
            line = _line(project, entry)
            if line in asked:  # the same line under another name: one question
                asked[line]["name"] += f", {entry['name']}"
                asked[line]["uses"] += entry["uses"]
            else:
                asked[line] = {**entry, "uses": list(entry["uses"])}
        if not asked:
            raise NothingToAsk("no command to approve.")
        self._shown = {f"c{number}": entry for number, entry in enumerate(asked.values(), 1)}
        self._page = self._trust_home / "trust" / secrets.token_hex(6)
        super().__init__(page_dir=self._page, title=f"{project.name}: commands to approve", kind="trust", project=project, answers=self._page / "answers.json", home=self._trust_home, **options)

    def start(self) -> None:
        self._page.mkdir(parents=True)
        for asset in (*pages.ASSETS.iterdir(), *TRUST_ASSETS.iterdir()):
            if asset.is_file():
                shutil.copyfile(asset, self._page / asset.name)
        view = {
            "title": self.title,
            "project": self.project.name,
            "folder": str(self.project),
            "language": pages.preferences(self.project).get("language") or "en",
            "commands": [{"key": key, **entry} for key, entry in self._shown.items()],
        }
        formats.write(self._page / "data.json", "trustview", view)
        super().start()

    def problem_with(self, answers: dict) -> "str | None":
        """Only commands that were shown can be decided on, and nothing else can be said."""
        decisions = answers.get("decisions")
        if set(answers) != {"decisions"} or not isinstance(decisions, dict) or any(key not in self._shown or decision not in ("approve", "reject") for key, decision in decisions.items()):
            return "Each command shown is approved or rejected, and nothing else."
        return None

    def before_sending(self, answers: dict) -> None:
        """Writes the decisions in the list of this machine. If it cannot, the page is not sent and nothing is approved."""
        _record(self._trust_home, self.project, {key: self._shown[key] for key in answers["decisions"]}, answers["decisions"])


def _record(home: Path, project: Path, shown: "dict[str, dict]", decisions: "dict[str, str]") -> None:
    """Adds decisions to the list, in place of older ones about the same lines."""
    path = home / "approved.json"
    home.mkdir(parents=True, exist_ok=True)
    with _alone(path):
        decided = _decided(home)
        for key, entry in shown.items():
            line = _line(project, entry)
            state = "approved" if decisions[key] == "approve" else "rejected"
            decided[line] = {"project": str(project), "run": list(entry["run"]), "cwd": entry["cwd"], "name": entry["name"], "state": state, "at": formats.timestamp()}
        formats.write(path, "approved", {"commands": list(decided.values())})


@contextlib.contextmanager
def _alone(path: Path) -> Iterator[None]:
    """One writer at a time for a file that is read, changed and written again."""
    lock = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):  # on Windows, one that is just being removed is a PermissionError
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > _LOCK_STALE_S:
                    lock.unlink()
                    continue
            if time.monotonic() > deadline:
                raise TimeoutError(f"{lock}: somebody else is writing the list, or left this file behind.") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def main(arguments: "list[str] | None" = None) -> int:
    """Lists the commands of a project, or opens the page where they are approved."""
    parser = argparse.ArgumentParser(prog="python -m keepcool.trust", description="The commands of a project, and the yes or no given to each.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (("list", "says, in JSON, which commands there are and which are approved"), ("ask", "opens a page for the ones not decided yet")):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "ask":
            one.add_argument("--name", action="append", help="ask about this command, also if it was decided already; may be repeated")
            one.add_argument("--linger-s", type=float, default=600, help="seconds the server stays after the answers")
    options = parser.parse_args(arguments)
    home = Path(options.home) if options.home else None
    try:
        if options.action == "list":
            print(json.dumps(commands(options.project, home)))
            return 0
        return run(TrustServer(project=options.project, names=options.name, home=home, linger_s=options.linger_s))
    except (OSError, formats.FormatError, NothingToAsk) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
