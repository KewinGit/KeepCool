"""Says, at the start of a session, how many answered pages of the project, of rounds and of proposals, are waiting to be collected.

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

#: The page where a rule, or a direction of taste, is decided.
PROPOSAL_KIND = "rule"

#: The page where the methods of reduction to pixel art are compared.
METHODS_KIND = "methods"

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


def answered(page):
    """True if the answers are there though the page file says "open": its server ended before it could say that they were sent."""
    with open(page["answers"], encoding="utf-8-sig") as opened:
        return json.load(opened)["page"] == page["id"]


def waiting_in(project, home):
    """The rounds, the proposals and the comparisons of methods of this project whose page was answered and not collected, oldest first: three lists."""
    folder = os.path.join(home, "pages")
    found, proposals, comparisons = [], [], []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8-sig") as opened:
                page = json.load(opened)
            if page["kind"] not in ROUND_KINDS + (PROPOSAL_KIND, METHODS_KIND) or not same(page["project"], project):
                continue
            if page["state"] == "sent" or (page["kind"] in ROUND_KINDS + (METHODS_KIND,) and page["state"] == "open" and answered(page)):
                if page["kind"] == METHODS_KIND:  # its answers are in compare-<id>/page, and the comparison is only waiting while its folder is there
                    if not os.path.isfile(os.path.join(os.path.dirname(page["answers"]), "data.json")):
                        continue
                    comparisons.append(os.path.basename(os.path.dirname(os.path.dirname(page["answers"]))).replace("compare-", "", 1))
                else:
                    (proposals if page["kind"] == PROPOSAL_KIND else found).append(os.path.basename(os.path.dirname(page["answers"])))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # a page file that is not whole is nobody's page
    return found, proposals, comparisons


def named(names):
    return ", ".join(names[:MOST_NAMED]) + (f" and {len(names) - MOST_NAMED} more" if len(names) > MOST_NAMED else "")


def message(rounds, proposals=(), comparisons=()):
    """What Claude is told: one sentence for the rounds, one for the proposals and one for the comparisons of methods, whichever there are."""
    sentences = []
    count = len(rounds)
    if count:
        sentences.append(
            f"KeepCool: {count} round{'' if count == 1 else 's'} of this project {'was' if count == 1 else 'were'} answered "
            f"in a page and {'is' if count == 1 else 'are'} waiting to be collected ({named(rounds)}). Use the kc-review skill to collect {'it' if count == 1 else 'them'}."
        )
    count = len(proposals)
    if count:
        door = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kc.py")
        sentences.append(
            f"KeepCool: {count} proposal{'' if count == 1 else 's'} of a rule or of taste in this project {'was' if count == 1 else 'were'} answered "
            f"in a page and {'is' if count == 1 else 'are'} waiting to be collected ({named(proposals)}). Collect {'it' if count == 1 else 'each'} with: "
            f'python "{door}" proposal collect <id>.'
        )
    count = len(comparisons)
    if count:
        door = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kc.py")
        sentences.append(
            f"KeepCool: {count} comparison{'' if count == 1 else 's'} of the methods of reduction to pixel art in this project {'was' if count == 1 else 'were'} answered "
            f"in a page and {'is' if count == 1 else 'are'} waiting to be collected ({named(comparisons)}). Collect {'it' if count == 1 else 'them'} with: "
            f'python "{door}" methods collect.'
        )
    return " ".join(sentences)


def main():
    try:
        text = sys.stdin.buffer.read()  # the bytes, which are UTF-8: as a text, Windows would read them in the code page of the machine
        cwd = json.loads(text).get("cwd") if text.strip() else None
        project = project_of(cwd if isinstance(cwd, str) and cwd else os.getcwd())
        if project is None:
            return
        rounds, proposals, comparisons = waiting_in(project, os.path.join(os.path.expanduser("~"), ".keepcool"))
        if rounds or proposals or comparisons:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": message(rounds, proposals, comparisons)}}))
    except Exception:  # a hook must never fail a session
        return


if __name__ == "__main__":
    main()
