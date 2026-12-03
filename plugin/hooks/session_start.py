"""Says, at the start of a session, how many answered pages of the project are waiting to be collected.

Run by session-start.sh with the JSON that Claude Code sends the hook on stdin. It looks for the project
from the folder the session starts in: that folder, or the nearest one above it, that holds
keepcool/keepcool.json. If answers of that project are waiting, it prints the JSON a SessionStart hook may
answer with, and otherwise nothing. It never fails and never says anything of another project.

Only the standard library, and none of the plugin: it runs at every start of a session, so it is kept small.
"""

import json
import os
import sys

#: Pages about a round have these kinds. The page of the commands, for example, is not waiting for a collector.
ROUND_KINDS = ("explore", "choose", "verdict")

#: At most this many rounds are named in the message.
MOST_NAMED = 10


def project_of(folder):
    """The folder itself or the nearest one above it that holds keepcool/keepcool.json, or None."""
    folder = os.path.abspath(folder)
    while True:
        if os.path.isfile(os.path.join(folder, "keepcool", "keepcool.json")):
            return folder
        above = os.path.dirname(folder)
        if above == folder:
            return None
        folder = above


def same(first, second):
    """True if two paths name the same place, which on Windows does not depend on the case."""
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def waiting_in(project, home):
    """The rounds of this project whose page was answered and not collected, oldest first."""
    folder = os.path.join(home, "pages")
    found = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8-sig") as opened:
                page = json.load(opened)
            if page["state"] == "sent" and page["kind"] in ROUND_KINDS and same(page["project"], project):
                found.append(os.path.basename(os.path.dirname(page["answers"])))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # a page file that is not whole is nobody's page
    return found


def message(rounds):
    count = len(rounds)
    named = ", ".join(rounds[:MOST_NAMED]) + (f" and {count - MOST_NAMED} more" if count > MOST_NAMED else "")
    return (
        f"KeepCool: {count} round{'' if count == 1 else 's'} of this project {'was' if count == 1 else 'were'} answered "
        f"in a page and {'is' if count == 1 else 'are'} waiting to be collected ({named}). Use the kc-review skill to collect {'it' if count == 1 else 'them'}."
    )


def main():
    try:
        text = sys.stdin.read()
        cwd = json.loads(text).get("cwd") if text.strip() else None
        project = project_of(cwd if isinstance(cwd, str) and cwd else os.getcwd())
        if project is None:
            return
        rounds = waiting_in(project, os.path.join(os.path.expanduser("~"), ".keepcool"))
        if rounds:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": message(rounds)}}))
    except Exception:  # a hook must never fail a session
        return


if __name__ == "__main__":
    main()
