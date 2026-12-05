"""Sounds: measures of audio files and listening copies, in a separate environment.

The work is done by the package audiolab (next to this one), which needs NumPy, SciPy, soundfile and pyloudnorm. They are not installed in
the Python that runs KeepCool, nor anywhere else unless a person says yes: "audio setup" says what would be installed, from where and how
much it weighs, and "audio setup --yes" makes a separate environment (a venv) in the .keepcool folder of the user, with the libraries at
the versions in audiolab/requirements.txt, each file checked against its hash. Nothing heavier is in it: no torch, no librosa, no ffmpeg.
The Python that is in use is never touched. "audio use --python PATH" says to use a Python that has the libraries already (it is kept in
the machine config); "audio status" says what is in use.

Commands (JSON out), python kc.py audio ...:
    setup [--yes]  status  use --python PATH | --clear  defaults
    measure --in FILE (more than once) [--pitch] [--settings JSON]
        for each file: duration, sample rate, channels, integrated loudness (LUFS, ITU-R BS.1770; not defined under 0.4 s, where the active
        RMS is what there is), active RMS and sample and true peak (dBFS), DC offset, head, tail and inner silences, the longest run of
        clipped samples and, only with --pitch, the fundamental frequency (pYIN). A file that cannot be read has a "problem" and the rest go on.
    listen --in FILE (more than once) --out FOLDER [--settings JSON]
        copies at one loudness (-18 LUFS unless said), never raised past a true-peak ceiling (-1 dBFS unless said), as MP3 if this machine's
        libsndfile can write it, else WAV. The originals are never written to.
    "defaults" lists every threshold with its default and its meaning; --settings is a JSON object with the ones to change.

The checks of KeepCool on the sounds of a round (soundchecks.py in audiolab) are run from checks.py, with check(): one call for all the sounds and all the rules.

The export of approved sounds (soundexport.py) does its work, in one call for all the sounds, with export_sounds(): channels, sample rate, one gain under a true-peak ceiling, and OGG, MP3
or WAV (audiolab/exporting.py). It has no command of its own here: it is "python kc.py export".

Reading is WAV, FLAC, OGG (Vorbis or Opus) and MP3, mono or stereo, any sample rate. The same files and settings give the same answer.

Standard library only here; audiolab is the part that is not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from . import formats, locks, trust

#: The folder that holds the package audiolab. It is where the program is run from, so the project's own files never decide what is imported.
PLUGIN = Path(__file__).resolve().parent.parent
REQUIREMENTS = PLUGIN / "audiolab" / "requirements.txt"

#: What the environment is made of: the versions in audiolab/requirements.txt (a test makes sure they are the same), and about how much it
#: weighs (the wheels for Windows are 41 MB of SciPy and 12.6 MB of NumPy; with pip and the venv it takes about 220 MB on the disk).
PINNED = {"numpy": "2.2.6", "scipy": "1.15.3", "soundfile": "0.13.1", "pyloudnorm": "0.2.0"}
WEIGHT = {"download_mb": 60, "disk_mb": 220}
INDEX = "https://pypi.org/simple"

#: The Pythons that the pinned NumPy and SciPy have wheels for. A newer one cannot install them (nothing is built from source), so it is said before anything is made.
PYTHONS = ((3, 10), (3, 13))

VENV_TIMEOUT_S = 300
PIP_TIMEOUT_S = 1800
JOB_TIMEOUT_S = 3600
ENV_NAME = "env-audio"


class AudioError(ValueError):
    """The audio program cannot do what it was asked: the message says what to change."""


# The environment


def _home(home: "str | Path | None") -> Path:
    return Path(home) if home else trust.default_home()


def env_folder(home: "str | Path | None" = None) -> Path:
    """The separate environment, <.keepcool folder>/env-audio (the pixel art one is env)."""
    return _home(home) / ENV_NAME


def _python_of(env: Path) -> Path:
    return env / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")


def _clean_environment() -> "dict[str, str]":
    """What a program of the environment is started with: nothing that says where Python or pip should look or install instead."""
    return {name: value for name, value in os.environ.items() if not name.upper().startswith(("PIP_", "PYTHON"))} | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}


def _run(arguments: "list[str]", timeout: int, cwd: "Path | None" = None) -> "tuple[int, str]":
    """Runs a program with no window, no input and no shell, and says how it ended and what it wrote (the end of it, if long)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run(arguments, cwd=cwd, env=_clean_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, creationflags=flags, check=False)
    except subprocess.TimeoutExpired:
        raise AudioError(f"{arguments[0]} was still running after {timeout} seconds and was stopped") from None
    except OSError as error:
        raise AudioError(f"{arguments[0]} could not start: {error}") from None
    text = done.stdout.decode("utf-8", "replace")
    if len(text) < 60000:
        return done.returncode, text
    lines = text.rstrip().splitlines()
    answer = lines.pop() if lines and lines[-1].lstrip().startswith("{") else ""  # the answer is the last line, and cut in the middle it cannot be read: it is kept whole
    text = "\n".join(lines)
    return done.returncode, (text if len(text) < 60000 else text[:20000] + "\n[...]\n" + text[-30000:]) + "\n" + answer


def _last_json(text: str) -> dict:
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if isinstance(found, dict):
                return found
    raise AudioError("the audio program did not answer in JSON. It said:\n" + (text.strip()[-1500:] or "nothing"))


def _probe(python: "str | Path") -> dict:
    """Asks a Python for its versions of itself and of the libraries by running audiolab. Raises AudioError in words if it cannot."""
    code, text = _run([str(python), "-m", "audiolab", "versions"], 120, cwd=PLUGIN)
    if code != 0:
        said = text.strip()
        if "No module named" in said:
            for module, library in (("numpy", "NumPy"), ("scipy", "SciPy"), ("soundfile", "soundfile"), ("pyloudnorm", "pyloudnorm")):
                if f"No module named '{module}'" in said:
                    raise AudioError(f"{python}: this Python does not have {library}. The audio program needs NumPy, SciPy, soundfile and pyloudnorm")
        raise AudioError(f"{python}: it could not be used for the audio program. It said:\n{said[-1200:] or 'nothing'}")
    found = _last_json(text)
    if "error" in found:
        raise AudioError(f"{python}: {found['error']}")
    if tuple(int(part) for part in found["python"].split(".")[:2]) < (3, 10):
        raise AudioError(f"{python}: this is Python {found['python']}; the audio program needs 3.10 or newer")
    return found


def _machine(home: Path) -> dict:
    try:
        return formats.read(home / "config.json", "machine")
    except FileNotFoundError:
        return {}


def in_use(home: "str | Path | None" = None) -> "tuple[str, str] | None":
    """The Python that the audio program runs in, and where that was said: the one in the machine config if there is one, else the separate environment if it is made."""
    home = _home(home)
    given = (_machine(home).get("audio") or {}).get("python")
    if given:
        return str(given), "machine config"
    env = env_folder(home)
    python = _python_of(env)
    if python.is_file() and (env / "keepcool-env.json").is_file():
        return str(python), "environment"
    return None


def _version_problem(version: "tuple[int, ...]") -> "str | None":
    """Why a Python of this version cannot make the environment, in words, or None if it can."""
    if PYTHONS[0] <= tuple(version[:2]) <= PYTHONS[1]:
        return None
    low, high = (".".join(str(part) for part in pair) for pair in PYTHONS)
    return (f"this is Python {version[0]}.{version[1]}, and the pinned libraries have wheels only for Python {low} to {high}. Make the environment with one of those, "
            "or use a Python that already has NumPy, SciPy, soundfile and pyloudnorm: audio use --python PATH")


def _requirements_text() -> str:
    try:
        return REQUIREMENTS.read_text(encoding="utf-8")
    except OSError as error:
        raise AudioError(f"{REQUIREMENTS}: cannot be read ({error.strerror or error})") from None


def setup(home: "str | Path | None" = None, yes: bool = False) -> dict:
    """Says what the environment would be, or, with yes, makes it.

    Without yes nothing is made and nothing is downloaded. With yes: a venv in <home>/env-audio (made by the Python that runs this, which is
    only read), then "pip install --require-hashes --only-binary :all:" of the file of pins inside that venv, so that only what is named
    there, with the hash of every file, is installed and nothing is built. If it is there already, nothing is done.
    """
    home = _home(home)
    env = env_folder(home)
    plan = {
        "would_install": [{"package": name, "version": version} for name, version in PINNED.items()],
        "from": f"{INDEX} (pypi.org), only the files whose hash is in {REQUIREMENTS.name}, never built from source; with them cffi and pycparser, which soundfile needs",
        "download_mb": WEIGHT["download_mb"],
        "disk_mb": WEIGHT["disk_mb"],
        "into": str(env),
        "made_with": sys.executable,
        "works_with": f"Python {PYTHONS[0][0]}.{PYTHONS[0][1]} to {PYTHONS[1][0]}.{PYTHONS[1][1]}",
        "does_not_touch": "the Python that is installed on this machine: the libraries go into the folder above and nowhere else",
    }
    present = in_use(home)
    if present and present[1] == "environment":
        return {"done": False, "ready": True, "why": "the environment is there already", **status(home)}
    if not yes:
        return {"done": False, "ready": False, "asking": "nothing was installed. If this is right, run the same command with --yes", **plan}
    problem = _version_problem(tuple(sys.version_info))
    if problem:
        raise AudioError(problem)
    if env.exists() and not (env / "pyvenv.cfg").is_file() and any(env.iterdir()):
        raise AudioError(f"{env} is there and is not an environment made by Python: move it away, or delete it, and run this again")
    if env.is_symlink():
        raise AudioError(f"{env} is a link: the environment is made in a folder of its own")
    home.mkdir(parents=True, exist_ok=True)
    code, text = _run([sys.executable, "-I", "-m", "venv", str(env)], VENV_TIMEOUT_S, cwd=PLUGIN)  # -I and the folder of the plugin: a venv.py or pip.py of the project, or of the folder this runs from, is never imported
    python = _python_of(env)
    if code != 0 or not python.is_file():
        raise AudioError("the environment could not be made. Python said:\n" + (text.strip()[-1200:] or "nothing"))
    code, text = _run(
        [str(python), "-I", "-m", "pip", "install", "--require-hashes", "--only-binary", ":all:", "--no-input", "--disable-pip-version-check", "--no-warn-script-location", "-r", str(REQUIREMENTS)],
        PIP_TIMEOUT_S,
        cwd=PLUGIN,
    )
    if code != 0:
        raise AudioError("pip could not install the libraries (is there a network?). It said:\n" + (text.strip()[-1500:] or "nothing"))
    found = _probe(python)
    wrong = {name: found.get(name) for name, version in PINNED.items() if found.get(name) != version}
    if wrong:
        raise AudioError(f"the libraries that were installed are not the ones asked for: {', '.join(f'{name} {version}' for name, version in wrong.items())}")
    formats.write(
        env / "keepcool-env.json",
        "audioenv",
        {
            "python": found["python"],
            **{name: found[name] for name in PINNED},
            "libsndfile": str(found.get("libsndfile") or ""),
            "made": formats.timestamp(),
            "requirements": hashlib.sha256(_requirements_text().encode("utf-8")).hexdigest(),
        },
    )
    return {"done": True, "ready": True, **status(home)}


def status(home: "str | Path | None" = None) -> dict:
    """Whether the audio program can run: which Python, where that was said, and the versions it has (and whether it can write MP3). If not, why not and what to do."""
    home = _home(home)
    chosen = in_use(home)
    if chosen is None:
        return {"ready": False, "python": None, "problem": "there is no environment for sounds: run audio setup (it says what it would install), or audio use --python PATH"}
    python, source = chosen
    try:
        found = _probe(python)
    except AudioError as error:
        return {"ready": False, "python": python, "source": source, "problem": str(error)}
    return {"ready": True, "python": python, "source": source, "python_version": found["python"], **{name: found.get(name) for name in (*PINNED, "libsndfile", "mp3")}}


def use(home: "str | Path | None" = None, python: "str | None" = None) -> dict:
    """Says which Python the audio program runs in: one that has the libraries already (it is asked, and refused if it cannot do it). python None goes back to the separate environment."""
    home = _home(home)
    path = home / "config.json"
    if python is not None:
        if not isinstance(python, str) or not python.strip() or "\0" in python:
            raise AudioError("the path of the Python must be a text")
        python = os.path.abspath(python)
        if not os.path.isfile(python):
            raise AudioError(f"{python}: there is no such file")
        _probe(python)
    home.mkdir(parents=True, exist_ok=True)
    with locks.alone(path):  # read, change and write again: only this setting moves
        document = _machine(home)
        audio = dict(document.get("audio") or {})
        if python is None:
            audio.pop("python", None)
        else:
            audio["python"] = python
        document = {**document, "audio": audio}
        if not audio:
            document.pop("audio")
        formats.write(path, "machine", document)
    return status(home)


# The work


def _call(command: str, job: dict, home: "str | Path | None") -> dict:
    """One run of audiolab on a job. AudioError, in words, if there is no environment, or it cannot run, or it says it cannot do the job."""
    chosen = in_use(home)
    if chosen is None:
        raise AudioError("there is no environment for sounds: run audio setup (it says what it would install), or audio use --python PATH")
    work = Path(tempfile.mkdtemp(prefix="keepcool-audio-")).resolve()
    try:
        path = work / "job.json"
        path.write_text(json.dumps(job), encoding="utf-8")
        code, text = _run([chosen[0], "-m", "audiolab", command, str(path)], JOB_TIMEOUT_S, cwd=PLUGIN)
        try:
            answer = _last_json(text)
        except AudioError:
            raise AudioError(f"the audio program ended with {code} and did not say why. It said:\n{text.strip()[-1500:] or 'nothing'}") from None
    finally:
        for left in work.glob("*"):
            left.unlink()
        work.rmdir()
    if "error" in answer:
        raise AudioError(answer["error"])
    return answer


def _listed(files: "list[str | dict]") -> "list[dict]":
    """The files of a call as the program wants them: each {"name", "file"} with the path made absolute (the program runs from the folder of the plugin)."""
    if not isinstance(files, list) or not files:
        raise AudioError("there are no sounds to look at")
    listed = []
    for entry in files:
        item = {"file": entry} if isinstance(entry, (str, os.PathLike)) else dict(entry)
        if not isinstance(item.get("file"), (str, os.PathLike)) or not str(item["file"]):
            raise AudioError("each sound needs the path of its file")
        item["file"] = os.path.abspath(item["file"])
        if "name" not in item:
            item["name"] = os.path.basename(item["file"])
        listed.append(item)
    return listed


def measure(files: "list[str | dict]", settings: "dict | None" = None, pitch: bool = False, home: "str | Path | None" = None) -> dict:
    """The measures of each file ({"results": [...]}, in order; see audiolab/measures.py). pitch: look for the fundamental frequency too (slower)."""
    return _call("measure", {"files": _listed(files), "settings": settings or {}, "pitch": bool(pitch)}, home)


def check(job: dict, home: "str | Path | None" = None) -> dict:
    """KeepCool's own checks on sounds (audiolab/soundchecks.py), all of a round in one run of the environment.

    job is {"sounds": {...}, "requests": [...]}, as soundchecks.py says; the answer is its {"results": [...]}. AudioError, in words, if there is no
    environment, or it cannot run, or it says it cannot do the job.
    """
    return _call("check", job, home)


def listening_copies(files: "list[str | dict]", out: "str | Path", settings: "dict | None" = None, home: "str | Path | None" = None) -> dict:
    """Copies of the files at one loudness, into the folder out ({"results": [...]}; see audiolab/listening.py). The originals are not touched."""
    return _call("listen", {"files": _listed(files), "out": os.path.abspath(out), "settings": settings or {}}, home)


def export_sounds(files: "list[dict]", out: "str | Path", options: dict, settings: "dict | None" = None, home: "str | Path | None" = None) -> dict:
    """The sounds of an export, brought to the channels, rate and loudness asked for and written into the folder out ({"results": [...]}; see audiolab/exporting.py).

    options is {"format": "ogg" | "mp3" | "wav", "bits": 16 | 24, "channels": 1 | 2 | None, "rate": Hz | None, "target_lufs": LUFS | None, "true_peak_ceiling_db": dBFS}.
    Each file is {"name", "file"}, and its name is the name of the file that is written there (without its ending). The originals are not touched. All in one run of the environment.
    """
    return _call("export", {"files": _listed(files), "out": os.path.abspath(out), "options": options, "settings": settings or {}}, home)


def defaults(home: "str | Path | None" = None) -> dict:
    """Every setting of the audio program with its default, its range and its meaning."""
    chosen = in_use(home)
    if chosen is None:
        raise AudioError("there is no environment for sounds: run audio setup (it says what it would install), or audio use --python PATH")
    code, text = _run([chosen[0], "-m", "audiolab", "defaults"], 120, cwd=PLUGIN)
    return _last_json(text)


def _json(command: Callable[[], dict]) -> int:
    try:
        result = command()
    except (AudioError, formats.FormatError, locks.Busy, OSError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


def _settings(text: "str | None") -> dict:
    if not text:
        return {}
    try:
        found = json.loads(text)
    except ValueError:
        raise AudioError("--settings must be a JSON object, like '{\"target_lufs\": -16}'") from None
    if not isinstance(found, dict):
        raise AudioError("--settings must be a JSON object, like '{\"target_lufs\": -16}'")
    return found


def main(arguments: "list[str] | None" = None) -> int:
    """Sets up the environment, measures sounds, makes listening copies. Says, in JSON, what happened."""
    parser = argparse.ArgumentParser(prog="python kc.py audio", description="Sounds: measures and listening copies.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("setup", "say what the environment would be, or with --yes make it"),
        ("status", "say whether the audio program can run, with what"),
        ("use", "use a Python that has the libraries already"),
        ("defaults", "list every threshold with its default"),
        ("measure", "measure sound files"),
        ("listen", "make copies of sound files at one loudness"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "setup":
            one.add_argument("--yes", action="store_true", help="install: without it nothing is installed")
        if action == "use":
            group = one.add_mutually_exclusive_group(required=True)
            group.add_argument("--python", help="a Python that has NumPy, SciPy, soundfile and pyloudnorm")
            group.add_argument("--clear", action="store_true", help="go back to the separate environment")
        if action in ("measure", "listen"):
            one.add_argument("--in", dest="inputs", action="append", required=True, help="a sound file; may be repeated")
            one.add_argument("--settings", help="a JSON object with the thresholds to change (see defaults)")
        if action == "measure":
            one.add_argument("--pitch", action="store_true", help="look for the fundamental frequency too (slower)")
        if action == "listen":
            one.add_argument("--out", required=True, help="the folder for the copies")
    options = parser.parse_args(arguments)
    home = options.home
    if options.action == "setup":
        return _json(lambda: setup(home, options.yes))
    if options.action == "status":
        return _json(lambda: status(home))
    if options.action == "use":
        return _json(lambda: use(home, None if options.clear else options.python))
    if options.action == "defaults":
        return _json(lambda: defaults(home))
    if options.action == "measure":
        return _json(lambda: measure(options.inputs, _settings(options.settings), options.pitch, home))
    return _json(lambda: listening_copies(options.inputs, options.out, _settings(options.settings), home))


if __name__ == "__main__":
    sys.exit(main())
