#!/bin/sh
# SessionStart hook of KeepCool: finds a Python that works and runs session_start.py with it.
#
# On Windows "python3" can be a stand-in that only prints a message, so a candidate counts only if it
# runs an empty program and says nothing. The hook must never fail a session: whatever goes wrong, it
# ends with status 0 and prints nothing. What the Python file prints is passed on only if it ended well.

here=${0%/*}
[ "$here" = "$0" ] && here=.

for candidate in python3 python py; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    said=$("$candidate" -c "" 2>&1) || continue
    [ -z "$said" ] || continue
    if said=$("$candidate" "$here/session_start.py" 2>/dev/null); then
        [ -z "$said" ] || printf '%s\n' "$said"
    fi
    break
done
exit 0
