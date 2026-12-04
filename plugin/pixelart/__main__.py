"""python -m pixelart: the chain, from the command line, speaking JSON.

    python -m pixelart run JOB.json     do the job in the file, print what happened to each picture
    python -m pixelart methods          the methods that make a picture small, and what each needs
    python -m pixelart versions         the versions of Python, Pillow and numpy that run this
    python -m pixelart check JOB.json   the checks of KeepCool on the frames of animations (see framechecks.py)

What is printed is one JSON object on the last line of the output. A job that cannot be done prints {"error": "..."} and ends with 1.
A job is {"settings": {...}, "out": folder, "only": [steps] or null, "method": name or null,
"pictures": [{"name": ..., "frames": [{"file": path to read, "name": path to write inside out}]}]}.
"""

from __future__ import annotations

import json
import sys


def _say(value: dict) -> None:
    sys.stdout.write("\n" + json.dumps(value, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def main(arguments: "list[str]") -> int:
    if not arguments or arguments[0] not in ("run", "methods", "versions", "check"):
        _say({"error": "usage: python -m pixelart run JOB.json | check JOB.json | methods | versions"})
        return 2
    try:
        if arguments[0] == "methods":
            from . import catalogue

            _say({"methods": catalogue.listing()})
        elif arguments[0] == "versions":
            import numpy
            import PIL

            _say({"python": ".".join(str(part) for part in sys.version_info[:3]), "pillow": PIL.__version__, "numpy": numpy.__version__})
        else:
            if len(arguments) != 2:
                raise ValueError(f"{arguments[0]} needs the file of the job")
            with open(arguments[1], encoding="utf-8") as opened:
                job = json.load(opened)
            if arguments[0] == "check":
                from . import framechecks

                _say(framechecks.run(job))
            else:
                from . import chain

                _say(chain.run(job))
    except Exception as error:  # the caller is another program, and wants a line it can read, not a trace
        from .errors import ChainError

        words = str(error) if isinstance(error, (ChainError, ValueError, OSError)) else f"{type(error).__name__}: {error}"
        _say({"error": words})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
