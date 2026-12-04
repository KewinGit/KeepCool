"""python -m audiolab: measures of sounds and listening copies, from the command line, speaking JSON.

    python -m audiolab measure JOB.json   measures of a list of files
    python -m audiolab listen JOB.json    copies of a list of files at one loudness, into a folder
    python -m audiolab check JOB.json     the checks of KeepCool on the sounds of a round (see soundchecks.py)
    python -m audiolab export JOB.json    sounds brought to channels, rate and loudness and written as OGG, MP3 or WAV (see exporting.py)
    python -m audiolab defaults           every setting, its default, its range and its meaning
    python -m audiolab versions           the versions of Python, NumPy, SciPy, soundfile, libsndfile and pyloudnorm that run this

What is printed is one JSON object on the last line of the output. A job that cannot be done at all prints {"error": "..."} and ends with 1;
a file that cannot be used is told inside the answer, as its own problem, and does not end the job.

A check job is the one that soundchecks.py describes; its answer is {"results": [...]}, one for each request.

An export job is {"files": [{"name": ..., "file": path}], "out": folder, "options": {"format": "ogg" | "mp3" | "wav", "bits": 16 | 24, "channels": 1 | 2 | null,
"rate": Hz | null, "target_lufs": LUFS | null, "true_peak_ceiling_db": dBFS}}; its answer is {"results": [...]} with, for each sound, the file it wrote and what was measured on it.

A job is {"files": [{"name": ..., "file": path}], "settings": {...}} (see settings.py), with "pitch": true for measure (the fundamental
frequency is looked for only if asked, because it costs more), and "out": folder for listen. The answer of measure is {"results": [...]},
one entry for each file, in the order given; so is the answer of listen (each says the "format" of its copy).
"""

from __future__ import annotations

import json
import sys


def _say(value: dict) -> None:
    sys.stdout.write("\n" + json.dumps(value, ensure_ascii=True, allow_nan=False) + "\n")
    sys.stdout.flush()


def _files(job: dict) -> "list[dict]":
    """The list of files of a job, each with a name (the name of the file without its folder, if none is given)."""
    from pathlib import PurePath

    files = job.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError('a job needs "files": a list of {"name", "file"}')
    listed = []
    for entry in files:
        if isinstance(entry, str):
            entry = {"file": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str) or not entry["file"]:
            raise ValueError('each of "files" needs a "file", the path of a sound')
        name = entry.get("name")
        if name is None:
            name = PurePath(entry["file"]).name
        if not isinstance(name, str) or not name:
            raise ValueError('"name" must be a text')
        listed.append({"name": name, "file": entry["file"]})
    return listed


def main(arguments: "list[str]") -> int:
    if not arguments or arguments[0] not in ("measure", "listen", "check", "export", "defaults", "versions"):
        _say({"error": "usage: python -m audiolab measure JOB.json | listen JOB.json | check JOB.json | export JOB.json | defaults | versions"})
        return 2
    try:
        if arguments[0] == "versions":
            import numpy
            import pyloudnorm
            import scipy
            import soundfile

            from . import VERSION, listening

            _say(
                {
                    "python": ".".join(str(part) for part in sys.version_info[:3]),
                    "numpy": numpy.__version__,
                    "scipy": scipy.__version__,
                    "soundfile": soundfile.__version__,
                    "libsndfile": soundfile.__libsndfile_version__,
                    "pyloudnorm": getattr(pyloudnorm, "__version__", None) or _installed("pyloudnorm"),
                    "mp3": listening.mp3_writable(),
                    "audiolab": VERSION,
                }
            )
        elif arguments[0] == "defaults":
            from . import settings

            _say(settings.defaults())
        else:
            if len(arguments) != 2:
                raise ValueError(f"{arguments[0]} needs the file of the job")
            with open(arguments[1], encoding="utf-8") as opened:
                job = json.load(opened)
            if not isinstance(job, dict):
                raise ValueError("the job must be an object")
            if arguments[0] == "check":
                from . import soundchecks

                _say(soundchecks.run(job))
                return 0
            from . import listening, measures, settings

            chosen = settings.resolve(job.get("settings"))
            files = _files(job)
            if arguments[0] == "measure":
                _say({"results": measures.measure_all(files, chosen, bool(job.get("pitch")))})
            elif arguments[0] == "export":
                from . import exporting

                _job = {**job, "files": files}
                _say(exporting.run(_job, chosen))
            else:
                if not isinstance(job.get("out"), str) or not job["out"]:
                    raise ValueError('a listen job needs "out", the folder for the copies')
                results = listening.copy_all(files, job["out"], chosen)
                _say({"results": results})
    except Exception as error:  # the caller is another program, and wants a line it can read, not a trace
        from .errors import JobError

        words = str(error) if isinstance(error, (JobError, ValueError, OSError)) else f"{type(error).__name__}: {error}"
        _say({"error": words})
        return 1
    return 0


def _installed(name: str) -> "str | None":
    """The version of a package that does not carry its own, from what pip installed."""
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
