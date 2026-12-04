"""Pixel art: a large picture from a generator made small, in a separate environment.

The work is done by the package pixelart (next to this one), which needs Pillow and numpy. They are not installed in the Python that runs
KeepCool, nor anywhere else unless a person says yes: "pixel setup" says what would be installed, from where and how much it weighs, and
"pixel setup --yes" makes a separate environment (a venv) in the .keepcool folder of the user, with the two libraries at the versions in
pixelart/requirements.txt, each file checked against its hash. The Python that is in use is never touched. "pixel use --python PATH" says
to use a Python that already has the two libraries instead (it is kept in the machine config); "pixel status" says what is in use.

The chain is off unless a style or a recipe turns it on, with "pixel" in its file:

    "pixel": {"size": {"height": 32},                       # or {"width": 32, "height": 32}; "margin": 1; "anchor": "bottom"
              "steps": {"background": {"tolerance": 0.07},   # false, true, {"command": "name"} or its options, for each step
                        "subject": {"keep": "largest"},
                        "reduce": {"method": "dominant"},
                        "palette": {"colours": "style"},     # the palette of the style; or a list of colours, or "materials", or "count"
                        "clean": {"outline": false}},
              "methods": {"default": "average", "families": {"icons": "dominant"}},   # the choice of a person, see choose()
              "families": {"creatures": {"size": {"height": 48}}}}                  # the same again for one family

The settings that apply to a picture are, from the weakest: the style, the family in the style, a recipe of the family (the one asked for, or
those whose family is the one of the picture and whose style is the style, or none), the family in the recipe, the subject of the recipe. A
step that is an object is merged with the weaker one; a step written false, true or with a command replaces it. The method that reduces is,
from the strongest: the one asked for in this run, the choice of a person in "methods" (the family, then the default), "reduce.method". A
step that is {"command": "name"} runs a command of the project, with its approval, as rounds.run_command() does, with {file} for the
picture and {out} for the folder to write into; it must write one picture there (named like the one it was given, or alone).

The chain runs as separate runs of pixelart, one for each stretch of steps of its own, with the pictures written between them as PNG, so
that a command can stand in for any step.

Commands (JSON out), python kc.py pixel ...:
    setup [--yes]  status  use --python PATH | --clear  methods
    again --project P --round R [--method M]    the pictures of a round made small once more, from their large versions: a new round
    run --project P --style S [--family F] [--subject X] [--recipe R] --in FILE|FOLDER (more than once) --out FOLDER [--method M]
    compare --project P --style S ... --in ... --out FOLDER [--methods a,b,c]
    choose --project P --style S [--family F] --method M

A folder given with --in is the frames of one animation. Pictures of a project are hostile input: before any is decoded, its kind, size and
pixels are checked (see pixelart/pictures.py); a link is not followed; nothing is written over a file that this chain did not make.

Standard library only here; pixelart is the part that is not.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from . import formats, inside, locks, recipes, rounds, trust, votes
from . import pictures as images

#: The folder that holds the package pixelart. It is where the chain is run from, so the project's own files never decide what is imported.
PLUGIN = Path(__file__).resolve().parent.parent
REQUIREMENTS = PLUGIN / "pixelart" / "requirements.txt"

#: What the environment is made of: the versions in pixelart/requirements.txt (a test makes sure they are the same), and about how much it weighs
#: (the wheels for Windows are 12.6 MB of numpy and 7.2 MB of Pillow; with pip and the venv it takes about 100 MB on the disk).
PINNED = {"pillow": "12.3.0", "numpy": "2.2.6"}
WEIGHT = {"download_mb": 20, "disk_mb": 100}
INDEX = "https://pypi.org/simple"

VENV_TIMEOUT_S = 300
PIP_TIMEOUT_S = 1800
CHAIN_TIMEOUT_S = 1800
MARKER = ".keepcool-pixel.json"
NEXT = ".keepcool-pixel-next.json"  # what a run is about to write, kept until it has written it
PICTURE_KINDS = ("png", "jpeg", "webp")
PICTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
MOST_FILE_BYTES = 64 * 1024 * 1024
MOST_PICTURES = 500
_LOOK = 2100
_SLASH = re.compile(r"[\\/]")


class PixelError(ValueError):
    """The chain cannot do what it was asked: the message says what to change."""


# The environment


def _home(home: "str | Path | None") -> Path:
    return Path(home) if home else trust.default_home()


def env_folder(home: "str | Path | None" = None) -> Path:
    """The separate environment, <.keepcool folder>/env."""
    return _home(home) / "env"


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
        raise PixelError(f"{arguments[0]} was still running after {timeout} seconds and was stopped") from None
    except OSError as error:
        raise PixelError(f"{arguments[0]} could not start: {error}") from None
    text = done.stdout.decode("utf-8", "replace")
    if len(text) < 60000:
        return done.returncode, text
    lines = text.rstrip().splitlines()
    answer = lines.pop() if lines and lines[-1].lstrip().startswith("{") else ""  # the answer of the chain is its last line, and cut in the middle it cannot be read: it is kept whole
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
    raise PixelError("the pixel art program did not answer in JSON. It said:\n" + (text.strip()[-1500:] or "nothing"))


def _probe(python: "str | Path") -> dict:
    """Asks a Python for its versions of itself, Pillow and numpy by running pixelart. Raises PixelError in words if it cannot."""
    code, text = _run([str(python), "-m", "pixelart", "versions"], 120, cwd=PLUGIN)
    if code != 0:
        said = text.strip()
        if "No module named" in said and ("numpy" in said or "PIL" in said):
            missing = "numpy" if "numpy" in said else "Pillow"
            raise PixelError(f"{python}: this Python does not have {missing}. The chain needs Pillow and numpy")
        raise PixelError(f"{python}: it could not be used for the chain. It said:\n{said[-1200:] or 'nothing'}")
    found = _last_json(text)
    if "error" in found:
        raise PixelError(f"{python}: {found['error']}")
    if tuple(int(part) for part in found["python"].split(".")[:2]) < (3, 10):
        raise PixelError(f"{python}: this is Python {found['python']}; the chain needs 3.10 or newer")
    return found


def _machine(home: Path) -> dict:
    try:
        return formats.read(home / "config.json", "machine")
    except FileNotFoundError:
        return {}


def in_use(home: "str | Path | None" = None) -> "tuple[str, str] | None":
    """The Python that the chain runs in, and where that was said: the one in the machine config if there is one, else the separate environment if it is made."""
    home = _home(home)
    given = (_machine(home).get("pixel") or {}).get("python")
    if given:
        return str(given), "machine config"
    python = _python_of(home / "env")
    if python.is_file() and (home / "env" / "keepcool-env.json").is_file():
        return str(python), "environment"
    return None


def _requirements_text() -> str:
    try:
        return REQUIREMENTS.read_text(encoding="utf-8")
    except OSError as error:
        raise PixelError(f"{REQUIREMENTS}: cannot be read ({error.strerror or error})") from None


def setup(home: "str | Path | None" = None, yes: bool = False) -> dict:
    """Says what the environment of the chain would be, or, with yes, makes it.

    Without yes nothing is made and nothing is downloaded. With yes: a venv in <home>/env (made by the Python that runs this, which is
    only read), then "pip install --require-hashes --only-binary :all:" of the file of pins inside that venv, so that only what is named
    there, with the hash of every file, is installed and nothing is built. If it is there already, nothing is done.
    """
    home = _home(home)
    env = home / "env"
    plan = {
        "would_install": [{"package": name, "version": version} for name, version in PINNED.items()],
        "from": f"{INDEX} (pypi.org), only the files whose hash is in {REQUIREMENTS.name}, never built from source",
        "download_mb": WEIGHT["download_mb"],
        "disk_mb": WEIGHT["disk_mb"],
        "into": str(env),
        "made_with": sys.executable,
        "does_not_touch": "the Python that is installed on this machine: the libraries go into the folder above and nowhere else",
    }
    present = in_use(home)
    if present and present[1] == "environment":
        return {"done": False, "ready": True, "why": "the environment is there already", **status(home)}
    if not yes:
        return {"done": False, "ready": False, "asking": "nothing was installed. If this is right, run the same command with --yes", **plan}
    if sys.version_info < (3, 10):
        raise PixelError("this Python is older than 3.10")
    if env.exists() and not (env / "pyvenv.cfg").is_file() and any(env.iterdir()):
        raise PixelError(f"{env} is there and is not an environment made by Python: move it away, or delete it, and run this again")
    if env.is_symlink():
        raise PixelError(f"{env} is a link: the environment is made in a folder of its own")
    home.mkdir(parents=True, exist_ok=True)
    code, text = _run([sys.executable, "-I", "-m", "venv", str(env)], VENV_TIMEOUT_S, cwd=PLUGIN)  # -I and the folder of the plugin: a venv.py or pip.py of the project, or of the folder this runs from, is never imported
    python = _python_of(env)
    if code != 0 or not python.is_file():
        raise PixelError("the environment could not be made. Python said:\n" + (text.strip()[-1200:] or "nothing"))
    code, text = _run(
        [str(python), "-I", "-m", "pip", "install", "--require-hashes", "--only-binary", ":all:", "--no-input", "--disable-pip-version-check", "--no-warn-script-location", "-r", str(REQUIREMENTS)],
        PIP_TIMEOUT_S,
        cwd=PLUGIN,
    )
    if code != 0:
        raise PixelError("pip could not install the libraries (is there a network?). It said:\n" + (text.strip()[-1500:] or "nothing"))
    found = _probe(python)
    if found.get("pillow") != PINNED["pillow"] or found.get("numpy") != PINNED["numpy"]:
        raise PixelError(f"the libraries that were installed are not the ones asked for: Pillow {found.get('pillow')}, numpy {found.get('numpy')}")
    formats.write(
        env / "keepcool-env.json",
        "pixelenv",
        {"python": found["python"], "pillow": found["pillow"], "numpy": found["numpy"], "made": formats.timestamp(), "requirements": hashlib.sha256(_requirements_text().encode("utf-8")).hexdigest()},
    )
    return {"done": True, "ready": True, **status(home)}


def status(home: "str | Path | None" = None) -> dict:
    """Whether the chain can run: which Python, where that was said, and the versions it has. If not, why not and what to do."""
    home = _home(home)
    chosen = in_use(home)
    if chosen is None:
        return {"ready": False, "python": None, "problem": "there is no environment for the pixel art chain: run pixel setup (it says what it would install), or pixel use --python PATH"}
    python, source = chosen
    try:
        found = _probe(python)
    except PixelError as error:
        return {"ready": False, "python": python, "source": source, "problem": str(error)}
    return {"ready": True, "python": python, "source": source, "python_version": found["python"], "pillow": found["pillow"], "numpy": found["numpy"]}


def use(home: "str | Path | None" = None, python: "str | None" = None) -> dict:
    """Says which Python the chain runs in: one that has Pillow and numpy already (it is asked, and refused if it cannot do it). python None goes back to the separate environment."""
    home = _home(home)
    path = home / "config.json"
    if python is not None:
        if not isinstance(python, str) or not python.strip() or "\0" in python:
            raise PixelError("the path of the Python must be a text")
        python = os.path.abspath(python)
        if not os.path.isfile(python):
            raise PixelError(f"{python}: there is no such file")
        _probe(python)
    home.mkdir(parents=True, exist_ok=True)
    with locks.alone(path):  # read, change and write again: only this setting moves
        document = _machine(home)
        pixel = dict(document.get("pixel") or {})
        if python is None:
            pixel.pop("python", None)
        else:
            pixel["python"] = python
        document = {**document, "pixel": pixel}
        if not pixel:
            document.pop("pixel")
        formats.write(path, "machine", document)
    return status(home)


def methods() -> dict:
    """The methods that make a picture small and what each needs: the table of pixelart/catalogue.py."""
    return {"methods": _catalogue().listing()}


def _catalogue() -> Any:
    """pixelart.catalogue, which needs nothing, from the folder of the plugin."""
    if str(PLUGIN) not in sys.path:
        sys.path.append(str(PLUGIN))
    from pixelart import catalogue

    return catalogue


# The settings


def _overlay(base: dict, top: dict) -> dict:
    """top over base: objects are merged, anything else of top replaces. A step that is a command, or that replaces one, replaces whole."""
    result = copy.deepcopy(base)
    for key, value in top.items():
        mine = result.get(key)
        if isinstance(value, dict) and isinstance(mine, dict) and not ("command" in value or "command" in mine):
            result[key] = _overlay(mine, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _layers(pixel: Any, family: "str | None") -> "list[dict]":
    """What one document says: itself, then what it says for the family."""
    if not isinstance(pixel, dict):
        return []
    layers = [{key: value for key, value in pixel.items() if key != "families"}]
    inside = (pixel.get("families") or {}).get(family) if family else None
    if isinstance(inside, dict):
        layers.append(inside)
    return layers


def settings_for(project: "str | Path", style: "str | None", family: "str | None", subject: "str | None" = None, recipe: "str | None" = None) -> "tuple[dict, list[str]]":
    """The settings of the chain for a picture, merged (see the top of this file), and notes about what could not be read."""
    project, notes, layers = Path(project), [], []
    try:
        if style:
            layers += _layers(recipes.load_style(project, style).get("pixel"), family)
        documents = []
        if recipe:
            documents.append(recipes.load_recipe(project, recipe)[0])
        else:
            for name in recipes._names(recipes._folder(project, "recipe")):
                try:
                    document = recipes.load_recipe(project, name)[0]
                except recipes.RecipeError as error:
                    notes.append(f"the recipe {name} was not read: {error}")
                    continue
                if document["family"] == family and document.get("style") in (None, style):
                    documents.append(document)
        for document in documents:
            layers += _layers(document.get("pixel"), family)
            wanted = rounds.slug(subject) if subject else None
            for one in document["subjects"]:
                if wanted and rounds.slug(one["name"]) == wanted:
                    layers += _layers(one.get("pixel"), None)
    except recipes.RecipeError as error:
        raise PixelError(str(error)) from None
    merged: dict = {}
    for layer in layers:
        merged = _overlay(merged, layer)
    return merged, notes


def chosen_method(settings: dict, family: "str | None") -> "str | None":
    """The method that a person chose in the style, for the family if there is one for it, else the default."""
    methods_said = settings.get("methods") or {}
    return (methods_said.get("families") or {}).get(family) or methods_said.get("default") if family else methods_said.get("default")


def is_on(settings: dict, family: "str | None" = None, method: "str | None" = None) -> bool:
    """Whether settings turn the chain on, which is to say that a step is on (a size alone does nothing): the way process() decides."""
    return bool(_steps_on(settings, method or chosen_method(settings, family)))


def reduces(settings: dict) -> bool:
    """Whether settings turn the reduce step on, which is the step a choice of method acts on: a size alone, or other steps alone, do not reduce anything."""
    return (settings.get("steps") or {}).get("reduce") not in (None, False)


def _reducing_method(settings: dict, family: "str | None", method: "str | None") -> "str | None":
    """The method that reduces, as the settings or the caller say it; None if a command of the project does."""
    chosen = method or chosen_method(settings, family)
    reducing = (settings.get("steps") or {}).get("reduce")
    said = chosen or (reducing.get("method") if isinstance(reducing, dict) else None)
    return said if isinstance(said, str) else None


#: What the options of each step are when the settings leave them out: the same as DEFAULTS in the modules of pixelart (which cannot be imported here, as they need numpy; a test
#: compares the two). The method of the reduce step is told apart, as it also comes from a choice of a person.
STEP_DEFAULTS: "dict[str, dict[str, Any]]" = {
    "background": {"tolerance": 0.07, "uniform": 0.9, "colours": None, "max_colours": 1, "holes": False, "soft": 2, "min_hole": 4},
    "subject": {"alpha_min": 128, "share": 0.05, "dust": 0.0005, "keep": "all"},
    "reduce": {"alpha_threshold": 128, "colours": 3, "min_coverage": 0.5, "min_cell": 3.0, "max_cell": 64.0, "min_confidence": 0.2},
    "palette": {},
    "clean": {"isolated": True, "edges": True, "outline": False, "darker_by": 0.5, "same_within": 0.03},
}
DEFAULT_METHOD = "average"
_SIDES = ("left", "top", "right", "bottom")


def _plain(value: Any) -> Any:
    """The same value with every number a float, so that 3 and 3.0 are one thing."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return {key: _plain(each) for key, each in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(each) for each in value]
    return value


def _margins_of(margin: Any) -> Any:
    """The margin on each of the four sides, the way the reduce step reads it (a number is for all four, a side that is left out is 0); what is not a number or an object is kept as it is."""
    if isinstance(margin, dict):
        return {side: margin.get(side, 0) for side in _SIDES}
    if isinstance(margin, (int, float)) and not isinstance(margin, bool):
        return {side: margin for side in _SIDES}
    return margin


def settings_digest(settings: dict, family: "str | None", method: "str | None" = None) -> str:
    """A SHA-256 (in hex) of what the chain does with settings: the size, the margin, the anchor, the steps that run with their options, and the method that reduces.

    The same for the same work, whether the method is told or comes from the settings, and whatever else the style says; and whether what the chain does anyway (the default
    of a margin, an anchor, an option of a step, the method) is written out or left out. A picture keeps it in its origin, so that a later retouch can tell that the settings
    it finds are not the ones the picture was made with.
    """
    said = _reducing_method(settings, family, method)
    work: dict = {"margin": _margins_of(settings.get("margin", 0)), "anchor": settings.get("anchor", "bottom")}
    if "size" in settings:
        work["size"] = settings["size"]
    steps = []
    for name, how in _steps_on(settings, said):
        if isinstance(how, dict) and "command" not in how:
            how = {**STEP_DEFAULTS.get(name, {}), **how}
        steps.append([name, how])
    work["steps"] = steps
    reduced_here = any(name == "reduce" and isinstance(how, dict) and "command" not in how for name, how in steps)
    work["method"] = said or (DEFAULT_METHOD if reduced_here else None)
    return hashlib.sha256(json.dumps(_plain(work), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def applied(settings: dict, family: "str | None", method: "str | None" = None) -> dict:
    """What the chain does with settings, short enough for the origin of a picture: {"method": the one that reduces (None if a command of the project does), "steps": the names of the steps that run, "settings": settings_digest()}."""
    chosen = method or chosen_method(settings, family)
    return {"method": _reducing_method(settings, family, method), "steps": [name for name, _ in _steps_on(settings, chosen)], "settings": settings_digest(settings, family, method)}


def blocked(project: "str | Path", settings: dict, family: "str | None", method: "str | None", allowed: "Callable[[dict], bool]") -> "tuple[str, bool] | None":
    """Why process() would stop at once with these settings and this method, and whether a yes of the person to a command is all that is missing; None if nothing that can be seen without running it is wrong.

    The method must be one of the catalogue, and every step that a command of the project stands in for must name a command that the project has and approves.
    All the steps are looked at first: it is "a yes is all that is missing" (True) only if every command that a step names is there, and none but the approval is wrong.
    """
    chosen = method or chosen_method(settings, family)
    if chosen and chosen not in _catalogue().METHODS:
        return f'there is no method "{chosen}"; the methods are: {", ".join(_catalogue().METHODS)}', False
    needs_yes = None
    for kind, what in _stretches(_steps_on(settings, chosen)):  # all of the steps are looked at: a yes is not asked for while a later step is wrong in a way that a yes does not mend
        if kind != "command":
            continue
        step, name = what
        try:
            command = _command_named(Path(project), name)
        except (PixelError, TypeError) as error:
            return str(error), False
        if needs_yes is None and not allowed(command):
            needs_yes = f'the command "{name}" stands in for the step "{step}" and the project has not approved it: open the page with "python kc.py trust" to approve it'
    return (needs_yes, True) if needs_yes else None


def cannot_run(project: "str | Path", settings: dict, family: "str | None", method: "str | None", allowed: "Callable[[dict], bool]") -> "str | None":
    """Why process() would stop at once with these settings and this method, in words; None if nothing that can be seen without running it is wrong (see blocked())."""
    found = blocked(project, settings, family, method, allowed)
    return found[0] if found else None


def choose(project: "str | Path", style: str, method: str, family: "str | None" = None, clear_family: "str | None" = None) -> dict:
    """Writes the method a person chose into the style, for a family or for all, and nothing else of the style (it is read, changed and written again under a lock).

    clear_family: for a choice made for the whole style by somebody who was looking at one family, the method that this family has of its own is taken away too,
    or the family would go on using it. The method it had is told under "cleared".
    """
    if method not in _catalogue().METHODS:
        raise PixelError(f'there is no method "{method}"; the methods are: {", ".join(_catalogue().METHODS)}')
    try:
        path = recipes._located(recipes._project(project), "style", style)
    except recipes.RecipeError as error:
        raise PixelError(str(error)) from None
    path = inside.place(project, path)
    cleared = None
    with locks.alone(path):
        try:
            document = formats.read(path, "style")
        except formats.FormatError as error:
            raise PixelError(str(error)) from None
        pixel = dict(document.get("pixel") or {})
        said = dict(pixel.get("methods") or {})
        if family:
            families = dict(said.get("families") or {})
            before = families.get(family)
            families[family] = method
            said["families"] = families
        else:
            before = said.get("default")
            said["default"] = method
            if clear_family and isinstance((said.get("families") or {}).get(clear_family), str):
                families = dict(said["families"])
                cleared = families.pop(clear_family)
                if families:
                    said["families"] = families
                else:
                    del said["families"]
        pixel["methods"] = said
        formats.write(path, "style", {**document, "pixel": pixel})
    return {"style": style, "family": family, "method": method, "before": before, "file": str(path), **({"cleared": cleared} if cleared else {})}


# Inputs and outputs


def _natural(name: str) -> "list[Any]":
    return [int(part) if part.isdecimal() else part.lower() for part in re.split(r"(\d+)", name)]


def _check_picture(path: Path) -> None:
    """A file that may be read as a picture: a regular file, no link, not huge, and its content is a PNG, a JPEG or a WebP."""
    if inside.is_link(path):
        raise PixelError(f"{path}: this is a link, and links are not followed")
    try:
        if not path.is_file():
            raise PixelError(f"{path}: there is no such file")
        if path.stat().st_size > MOST_FILE_BYTES:
            raise PixelError(f"{path}: the file is larger than {MOST_FILE_BYTES // (1024 * 1024)} MiB")
        with open(path, "rb") as opened:
            kind = images.kind_of(opened.read(_LOOK))
    except OSError as error:
        raise PixelError(f"{path}: cannot be read ({error.strerror or error})") from None
    if kind not in PICTURE_KINDS:
        raise PixelError(f"{path}: this is not a PNG, JPEG or WebP picture" + (f" (it is {kind})" if kind else ""))


def _inputs(files: "list[str | Path]") -> "list[dict]":
    """What was given as pictures: {"name", "animation", "frames": [{"path", "name"}]}. A file is a still; a folder is the frames of one animation, its pictures in natural order."""
    pictures: "list[dict]" = []
    for given in files:
        path = Path(given)
        if "\0" in str(path):
            raise PixelError("a path has a NUL character in it")
        if inside.is_link(path):
            raise PixelError(f"{path}: this is a link, and links are not followed")
        if path.is_dir():
            try:
                entries = sorted((entry for entry in os.scandir(path) if entry.name.lower().endswith(PICTURE_SUFFIXES) and not entry.name.startswith(".")), key=lambda entry: _natural(entry.name))
            except OSError as error:
                raise PixelError(f"{path}: cannot be read ({error.strerror or error})") from None
            if not entries:
                raise PixelError(f"{path}: there is no picture in this folder (PNG, JPEG or WebP)")
            frames = []
            for entry in entries:
                _check_picture(Path(entry.path))
                frames.append({"path": Path(entry.path), "name": f"{path.name}/{Path(entry.name).stem}.png"})
            pictures.append({"name": path.name, "animation": True, "frames": frames})
        else:
            _check_picture(path)
            pictures.append({"name": path.name, "animation": False, "frames": [{"path": path, "name": f"{path.stem}.png"}]})
    if not pictures:
        raise PixelError("there is no picture to work on")
    if sum(len(picture["frames"]) for picture in pictures) > MOST_PICTURES:
        raise PixelError(f"more than {MOST_PICTURES} pictures at once")
    names: "dict[str, str]" = {}
    for picture in pictures:  # two animations in folders of one name would be one in the results: the first would be lost without a word
        first = names.setdefault(os.path.normcase(picture["name"]), str(picture["frames"][0]["path"]))
        if first != str(picture["frames"][0]["path"]):
            raise PixelError(f"{picture['frames'][0]['path']} and {first} are both called {picture['name']}: rename one of them")
    taken: "dict[str, str]" = {}
    for picture in pictures:
        for frame in picture["frames"]:
            key = os.path.normcase(frame["name"])
            if key in taken:
                raise PixelError(f"{frame['path']} and {taken[key]} would both be written as {frame['name']}: rename one of them")
            taken[key] = str(frame["path"])
    return pictures


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _writable_names(names: "list[str]") -> None:
    for name in names:
        for part in _SLASH.split(name):
            problem = formats.name_problem(part)
            if problem:
                raise PixelError(f"the name {name} cannot be used for a file: {problem}")


def _guard(project: Path, path: Path) -> None:
    """Refuses a path with a link on the way. In the project this is inside.place(), which sees a junction as well as a symbolic link; elsewhere the path itself is looked at."""
    try:
        if inside._below(project, Path(os.path.abspath(path))) is not None:
            inside.place(project, path)
    except inside.Outside as error:
        raise PixelError(str(error)) from None
    if inside.is_link(path):
        raise PixelError(f"{path}: this is a link, and the pictures are not written through links")


def _written_before(out: Path, planned: "dict[str, str]", project: Path) -> "dict[str, str]":
    """The files of the list of what an earlier run was about to write (NEXT) that are in out with the hash that was planned: that run wrote them before it stopped."""
    found: "dict[str, str]" = {}
    for name, planned_hash in planned.items():
        target = out / name
        try:
            _writable_names([name])
            _guard(project, target)
            if target.is_file() and _digest(target.read_bytes()) == planned_hash:
                found[name] = planned_hash
        except (PixelError, OSError):
            continue
    return found


def _publish(out: Path, made: "dict[str, Path]", project: Path) -> None:
    """Puts the pictures that were made (name inside out -> where it is now) into out. Nothing is written over a file that this chain did not make.

    The chain's own files are known by the list that it keeps in out (see MARKER): a name is replaced only if it is in the list and the
    file still has the hash it was written with. Everything is checked before the first file is written. What is about to be written is
    listed in a second file (NEXT) first, so that a stop in the middle (a full disk, a machine that goes off) leaves files that the next run
    still knows for its own. Every path is checked again when it is about to be written.
    """
    _writable_names(list(made))
    marker, upcoming = out / MARKER, out / NEXT
    _guard(project, out)
    for name in made:  # the folder of an animation may be a link too, and so may the lists
        here = out
        for part in Path(name).parts:
            here = here / part
            _guard(project, here)
    for path in (marker, upcoming):
        _guard(project, path)
    out.mkdir(parents=True, exist_ok=True)
    with locks.alone(marker):
        lists: "list[dict[str, str]]" = []
        for path in (marker, upcoming):
            try:
                lists.append(formats.read(path, "pixelmade")["files"])
            except FileNotFoundError:
                lists.append({})
            except formats.FormatError as error:
                raise PixelError(f"{path}: {error} (the list of what this chain made here is damaged: use another folder)") from None
        known, planned = lists
        known = {**known, **_written_before(out, planned, project)}  # a file that an earlier run that stopped was about to write, and wrote, is this chain's own
        contents = {name: path.read_bytes() for name, path in made.items()}
        for name in made:
            target = out / name
            if target.is_dir():
                raise PixelError(f"{target}: this is a folder")
            if target.exists():
                try:
                    now = _digest(target.read_bytes())
                except OSError as error:
                    raise PixelError(f"{target}: cannot be read ({error.strerror or error})") from None
                if now not in (known.get(name), planned.get(name)):
                    raise PixelError(f"{target} is there already and this chain did not make it (or it was changed since): it is left as it is. Use another folder")
            elif target.parent.exists() and not target.parent.is_dir():
                raise PixelError(f"{target.parent}: this is not a folder")
        done = dict(known)
        if done != lists[0]:  # what the next list said is kept in the marker before that list is replaced, or a second stop would lose it
            formats.write(marker, "pixelmade", {"files": done})
        formats.write(upcoming, "pixelmade", {"files": {name: _digest(content) for name, content in contents.items()}})
        for name, content in contents.items():
            target = out / name
            _guard(project, target.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            _guard(project, target)
            if target.exists():
                formats._replace(target, content)
            else:
                try:
                    formats._create(target, content)
                except formats.AlreadyThere:
                    raise PixelError(f"{target} appeared while the pictures were being written, and was not made by this chain: it is left as it is") from None
            done[name] = _digest(content)
        formats.write(marker, "pixelmade", {"files": done})
        with contextlib.suppress(OSError):
            upcoming.unlink()


# Running the chain


def _command_named(project: Path, name: str) -> dict:
    path = project / "keepcool" / "keepcool.json"
    try:
        commands = formats.read(path, "config").get("commands", {}) if path.is_file() else {}
    except formats.FormatError as error:
        raise PixelError(str(error)) from None
    if name not in commands:
        raise PixelError(f'the settings name the command "{name}", and the project has no such command in keepcool/keepcool.json. It has: {", ".join(commands) or "none"}')
    return commands[name]


def _stretches(steps: "list[tuple[str, Any]]") -> "list[tuple[str, Any]]":
    """The steps that are on, in order, as stretches: ("chain", [names]) for steps that pixelart does, and ("command", (name, command name)) for one that the project does."""
    stretches: "list[tuple[str, Any]]" = []
    for name, how in steps:
        if isinstance(how, dict) and "command" in how:
            stretches.append(("command", (name, how["command"])))
        elif stretches and stretches[-1][0] == "chain":
            stretches[-1][1].append(name)
        else:
            stretches.append(("chain", [name]))
    return stretches


def _steps_on(settings: dict, method: "str | None") -> "list[tuple[str, Any]]":
    """The steps to run, in order: (name, how) with how as the settings say it ({"command": ...} or the options); and the method that reduces, if one is given, in place of a command."""
    steps = settings.get("steps") or {}
    on: "list[tuple[str, Any]]" = []
    for name in formats.PIXEL_STEPS:
        how = steps.get(name)
        if how is None or how is False:
            continue
        how = {} if how is True else how
        if name == "reduce" and method:
            how = {key: value for key, value in how.items() if key != "method"} if "command" not in how else {}
        elif name == "reduce" and isinstance(how.get("method"), dict):
            how = {"command": how["method"]["command"]}
        on.append((name, how))
    return on


def _call_chain(python: str, job: dict, work: Path) -> dict:
    """One run of pixelart on a job."""
    path = work / f"job-{len(list(work.glob('job-*.json'))) + 1}.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    code, text = _run([python, "-m", "pixelart", "run", str(path)], CHAIN_TIMEOUT_S, cwd=PLUGIN)
    try:
        answer = _last_json(text)
    except PixelError:
        raise PixelError(f"the pixel art program ended with {code} and did not say why. It said:\n{text.strip()[-1500:] or 'nothing'}") from None
    if "error" in answer:
        raise PixelError(answer["error"])
    return answer


def run_own_checks(job: dict, home: "str | Path | None" = None) -> dict:
    """The checks of KeepCool on the frames of animations (pixelart/framechecks.py), all of a round in one run of the environment.

    job is {"animations": {...}, "requests": [...]}, as framechecks.py says; the answer is its {"results": [...]}. PixelError, in words, if there is
    no environment (see setup()), or it cannot run, or it says it cannot do the job.
    """
    chosen = in_use(home)
    if chosen is None:
        raise PixelError("there is no environment for the pixel art chain")
    work = Path(tempfile.mkdtemp(prefix="keepcool-own-checks-")).resolve()
    try:
        path = work / "job.json"
        path.write_text(json.dumps(job), encoding="utf-8")
        code, text = _run([chosen[0], "-m", "pixelart", "check", str(path)], CHAIN_TIMEOUT_S, cwd=PLUGIN)
        try:
            answer = _last_json(text)
        except PixelError:
            raise PixelError(f"the pixel art program ended with {code} and did not say why. It said:\n{text.strip()[-1500:] or 'nothing'}") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if "error" in answer:
        raise PixelError(answer["error"])
    return answer


def _picture_in(folder: Path, given: Path) -> Path:
    """The picture that a command wrote into folder: the one named like the one it was given, or the only one."""
    found = sorted(path for path in folder.iterdir() if path.is_file() and not path.is_symlink() and path.suffix.lower() in PICTURE_SUFFIXES) if folder.is_dir() else []
    same = [path for path in found if path.stem == given.stem]
    chosen = same if same else found
    if len(chosen) != 1:
        raise PixelError(f"the command of the project must write one picture into {{out}}, named like the one it was given ({given.stem}) or alone; it wrote {len(found)}")
    _check_picture(chosen[0])
    return chosen[0]


def _run_stretches(
    project: Path, python: str, settings: dict, steps: "list[tuple[str, Any]]", method: "str | None", pictures: "list[dict]", work: Path, allowed: "Callable[[dict], bool]"
) -> "tuple[list[dict], dict, dict]":
    """Runs the steps over the pictures. Returns the pictures with the file each frame is now in, what each step said, and the pictures that were refused."""
    state = {picture["name"]: {"frames": [{"file": str(frame["path"]), "name": frame["name"]} for frame in picture["frames"]], "numbers": {}, "warnings": [], "animation": picture["animation"]} for picture in pictures}
    refused: "dict[str, str]" = {}
    for number, (kind, what) in enumerate(_stretches(steps), start=1):
        step_folder = work / f"stretch-{number}"
        live = [name for name in state if name not in refused]
        if kind == "chain":
            job = {
                "settings": {key: settings[key] for key in ("size", "margin", "anchor") if key in settings} | {"steps": {name: (settings.get("steps") or {}).get(name) for name in what}},
                "only": what,
                "method": method,
                "out": str(step_folder),
                "pictures": [{"name": name, "frames": state[name]["frames"]} for name in live],
            }
            for name in what:  # a step that is true is on with its options as they are
                job["settings"]["steps"][name] = {} if job["settings"]["steps"][name] is True else job["settings"]["steps"][name]
            answer = _call_chain(python, job, work)
            for result in answer["pictures"]:
                picture = state[result["name"]]
                picture["warnings"] += result["warnings"]
                for step, said in result["numbers"].items():
                    picture["numbers"][step] = said
                if result["refused"]:
                    refused[result["name"]] = result["refused"]
                    continue
                picture["frames"] = [{"file": made["file"], "name": made["name"]} for made in result["files"]]
        else:
            step, command_name = what
            command = _command_named(project, command_name)
            for name in live:
                for position, frame in enumerate(state[name]["frames"]):
                    folder = step_folder / name.replace("/", "_") / f"{position:04d}"
                    folder.mkdir(parents=True, exist_ok=True)
                    given = Path(frame["file"])
                    try:
                        rounds.run_command(command, project, folder, allowed, file=str(given), step=step)
                    except rounds.NotAllowed as error:
                        raise PixelError(f'{error}. The command "{command_name}" stands in for the step "{step}": open the page with "python kc.py trust" to approve it') from None
                    except rounds.RoundError as error:
                        raise PixelError(f'the command "{command_name}" (the step "{step}") failed on {given.name}: {error}') from None
                    made = _picture_in(folder, given)
                    state[name]["frames"][position] = {"file": str(made), "name": frame["name"] if made.suffix.lower() == ".png" else str(Path(frame["name"]).with_suffix(made.suffix.lower()))}
                state[name]["numbers"][step] = {"command": command_name}
    return [{"name": name, **state[name]} for name in state if name not in refused], {name: state[name]["numbers"] for name in state}, refused


def process(
    project: "str | Path",
    style: "str | None",
    family: "str | None",
    subject: "str | None",
    files: "list[str | Path]",
    out: "str | Path",
    home: "str | Path | None",
    allowed: "Callable[[dict], bool]",
    method: "str | None" = None,
    recipe: "str | None" = None,
    settings: "dict | None" = None,
) -> dict:
    """Makes the pictures small, if the settings of the style or the recipe turn the chain on. For generate.py to call after a download.

    files are the pictures (a file is a still, a folder is the frames of one animation). The small pictures are written into out, each with the
    name of the large one (and .png), in a folder of the animation's name for an animation. Returns
        {"files": [the small pictures], "large": [the large picture of each, in the same order], "numbers": {name: {step: what it did}},
         "warnings": [...], "applied": True, "refused": {name: why a picture was left large and not made small}}.
    A picture that was refused (a grid that is not there) is not in files: it is still large, and the warnings say it. If the chain is not on,
    nothing is done and files are the pictures as given, with no large ones. settings is for callers that have merged them already.
    """
    project, out = Path(project).resolve(), Path(out)
    notes: "list[str]" = []
    if settings is None:
        settings, notes = settings_for(project, style, family, subject, recipe)
    steps = _steps_on(settings, method or chosen_method(settings, family))
    if not steps:
        return {"files": [str(Path(given)) for given in files], "large": [], "numbers": {}, "warnings": notes, "applied": False, "refused": {}}
    return _process(project, settings, steps, family, files, out, home, allowed, method, notes)


def _process(project: Path, settings: dict, steps: "list[tuple[str, Any]]", family: "str | None", files: "list[str | Path]", out: Path, home: "str | Path | None", allowed: "Callable[[dict], bool]", method: "str | None", notes: "list[str]") -> dict:
    method = method or chosen_method(settings, family)
    if method and method not in _catalogue().METHODS:
        raise PixelError(f'there is no method "{method}"; the methods are: {", ".join(_catalogue().METHODS)}')
    chosen = in_use(home)
    if chosen is None:
        raise PixelError("the pixel art chain needs its environment (Pillow and numpy): run pixel setup to see what it would install, then pixel setup --yes; or pixel use --python PATH")
    pictures = _inputs(files)
    with tempfile.TemporaryDirectory(prefix="keepcool-pixel-") as folder:
        work = Path(folder)
        finished, numbers, refused = _run_stretches(project, chosen[0], settings, steps, method, pictures, work, allowed)
        made: "dict[str, Path]" = {}
        for picture in finished:
            for frame in picture["frames"]:
                made[frame["name"]] = Path(frame["file"])
        if made:
            _publish(out, made, project)
    ordered = [frame["name"] for picture in finished for frame in picture["frames"]]
    warnings = list(notes)
    for picture in finished:
        warnings += [f"{picture['name']}: {text}" for text in picture["warnings"]]
    warnings += [f"{name}: left large: {why}" for name, why in refused.items()]
    originals = {}
    for picture in pictures:
        for frame in picture["frames"]:
            originals[str(Path(frame["name"]).with_suffix(""))] = str(frame["path"])
    return {
        "files": [str(out / name) for name in ordered],
        "large": [originals[str(Path(name).with_suffix(""))] for name in ordered],
        "numbers": {name: numbers[name] for name in numbers if name not in refused},
        "warnings": warnings,
        "applied": True,
        "refused": refused,
    }


def again(project: "str | Path", round_name: str, home: "str | Path | None", allowed: "Callable[[dict], bool]", method: "str | None" = None) -> dict:
    """Makes the pictures of a round small once more, from their large versions, with the settings as they are now (or with method): a new round.

    No picture is drawn. The new round has the same items with the same ids. An item that has a large picture is made small from it; one that
    has none is made small from its file, which then is its large picture. Each item takes the settings that its origin points to (its style and
    recipe). An animation, an item that the chain refused, and one for which the chain is not on come over as they were, and are listed. It is a
    plain new round (<family>-NN) and not one that replaces the old: only a round that nobody has seen can be replaced, and this is also for those
    that have been seen. The old round is not touched, and each new item says in its origin which round it came from ("again").
    """
    project = Path(project).resolve()
    folder = project / "keepcool" / "rounds" / round_name
    if not round_name or rounds.slug(round_name) != round_name or not (folder / "round.json").is_file():
        raise PixelError(f'there is no round "{round_name}" in this project')
    document = rounds.read(folder)
    try:
        votes._refuse_names(document)  # the ids of the items are put in paths below
    except votes.VotesError as error:
        raise PixelError(f"the round {round_name} cannot be made small again: {error}") from None
    if in_use(home) is None:
        raise PixelError("the pixel art chain needs its environment (Pillow and numpy): run pixel setup to see what it would install, then pixel setup --yes; or pixel use --python PATH")
    family = document["family"]
    keep, groups, skipped = {}, {}, []  # item -> [source, settings]; settings -> items
    for item in document["items"]:
        found = None
        if item.get("frames"):
            skipped.append({"item": item["id"], "why": "an animation is not made small here"})
        elif not isinstance(item.get("file"), str):
            skipped.append({"item": item["id"], "why": "it has no file"})
        else:
            origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
            if Path(item.get("large") or item["file"]).suffix.lower() not in rounds.LARGE_SUFFIXES:
                skipped.append({"item": item["id"], "why": "its picture is not a kind that a large version can be (PNG, JPEG or WebP): it comes over as it was"})
                continue
            style = origin.get("style") if isinstance(origin.get("style"), str) else None
            recipe = (origin.get("recipe") or {}).get("name") if isinstance(origin.get("recipe"), dict) else None
            try:
                settings, _ = settings_for(project, style, family, item["subject"], recipe)
            except PixelError as error:
                skipped.append({"item": item["id"], "why": str(error)})
                continue
            if is_on(settings, family, method):
                found = settings
            else:
                skipped.append({"item": item["id"], "why": "the pixel art chain is not on for it"})
        if found is not None:
            groups.setdefault(json.dumps([family, found], sort_keys=True), (found, []))[1].append(item)
    if not groups:
        raise PixelError("the pixel art chain is not on for any picture of this round: " + "; ".join(f"{entry['item']}: {entry['why']}" for entry in skipped))
    with tempfile.TemporaryDirectory(prefix="keepcool-again-") as parent:
        work = Path(parent) / f"{round_name}-pixel-again"
        for name in ("large", "small", "kept"):
            (work / name).mkdir(parents=True)
        reduced, refused, warnings = {}, [], []
        for settings, items in groups.values():
            copies = []
            for item in items:
                source = _in_round(folder, item.get("large") or item["file"])
                copies.append(work / "large" / f"{item['id']}{source.suffix.lower()}")
                shutil.copyfile(source, copies[-1])
            made = process(project, None, family, items[0]["subject"], copies, work / "small", home, allowed, method, settings=settings)
            small = {Path(name).stem: name for name in made["files"]}
            for item, copy_of in zip(items, copies):
                if copy_of.name in made["refused"] or copy_of.stem not in small:
                    refused.append({"item": item["id"], "why": made["refused"].get(copy_of.name) or "the chain made no picture of it"})
                    continue
                reduced[item["id"]] = {"small": f"small/{copy_of.stem}.png", "large": f"large/{copy_of.name}", "pixel": {**applied(settings, family, method), "numbers": made["numbers"].get(copy_of.name, {})}}
            warnings += [text for text in made["warnings"] if text not in warnings]
        if not reduced:
            raise PixelError("no picture was made small: " + "; ".join(f"{entry['item']}: {entry['why']}" for entry in refused))
        listed = []
        for item in document["items"]:
            carried = {name: value for name, value in item.items() if name not in ("id", "type", "subject", "file", "frames", "large", "origin", "before", "parts")}
            origin = dict(item["origin"]) if isinstance(item.get("origin"), dict) else {}
            entry = {**carried, "id": item["id"], "subject": item["subject"], "family": family}
            if item["id"] in reduced:
                said = reduced[item["id"]]
                entry.update(file=said["small"], large=said["large"])
                origin.update(pixel=said["pixel"], again={"of": round_name})
            elif item.get("frames"):
                entry["frames"] = [{"file": _carry(folder, frame["file"], work / "kept" / item["id"] / f"{position:03d}{Path(frame['file']).suffix}", work), "ms": frame["ms"]} for position, frame in enumerate(item["frames"])]
                if item.get("parts") is not None:  # the frames are as they were, so the parts still fit them
                    try:
                        entry["parts"] = _carry(folder, item["parts"], work / "kept" / item["id"] / "parts.json", work)
                    except PixelError:
                        raise PixelError(f'the parts of "{item["id"]}" are not in the round any more: {item["parts"]}') from None
            else:
                entry["file"] = _carry(folder, item["file"], work / "kept" / f"{item['id']}{Path(item['file']).suffix}", work)
                if item.get("large"):
                    entry["large"] = _carry(folder, item["large"], work / "kept-large" / f"{item['id']}{Path(item['large']).suffix}", work)
            if origin:
                entry["origin"] = origin
            listed.append(entry)
        formats.write(work / "sources.json", "sources", {"items": listed, **({"sequences": document["sequences"]} if document.get("sequences") else {})})
        made_round = rounds.create(project, kind=document["kind"], source={"folder": str(work), "family": family}, family=family, label=f"pixel art again, of {round_name}", home=home)
    _restore_origins(project, made_round, {each["id"]: each["origin"] for each in listed if isinstance(each.get("origin"), dict)})
    return {
        "round": made_round.name,
        "of": round_name,
        "made": len(reduced),
        "refused": refused,
        "skipped": skipped,
        "warnings": warnings,
        "note": f"this is a new round, {made_round.name}, and does not replace {round_name}, which is as it was",
    }


def _restore_origins(project: Path, folder: Path, given: "dict[str, dict]") -> None:
    """A round made from a folder says "from folder" of every item; what an item said of itself (a command, a file, ComfyUI) wins over that."""
    document = rounds.read(folder)
    for item in document["items"]:
        told = {name: value for name, value in given.get(item["id"], {}).items() if name not in ("file", "pixel", "again")}
        if told:
            item["origin"] = {**item["origin"], **told}
    formats.write(inside.place(project, folder / "round.json"), "round", document)


def _in_round(folder: Path, name: Any) -> Path:
    """A picture that round.json names: a regular file inside the folder of the round, no link."""
    path = folder / str(name)
    if not isinstance(name, str) or not formats.is_project_path(name) or inside.is_link(path) or not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():
        raise PixelError(f"{name}: not a picture inside the round")
    return path


def _carry(folder: Path, name: str, target: Path, work: Path) -> str:
    """Copies a file of the round next to the others of the new round, and says where it is, by a name inside work."""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_in_round(folder, name), target)
    return target.relative_to(work).as_posix()


def compare(
    project: "str | Path",
    style: str,
    family: "str | None",
    subject: "str | None",
    files: "list[str | Path]",
    out: "str | Path",
    home: "str | Path | None",
    allowed: "Callable[[dict], bool]",
    which: "list[str] | None" = None,
    recipe: "str | None" = None,
) -> dict:
    """The same pictures with each method, a folder for each (out/<method>), for the page where the methods are compared.

    The settings are those of the style and recipe, except that the reduce step is always on and its method is each one in turn. A method that
    needs a size that is not there, or a library that is not installed, is left out and says why under "skipped"; a picture that a method
    refuses is told under that method's "refused". Nothing is changed in the style.
    """
    project, out = Path(project).resolve(), Path(out)
    settings, notes = settings_for(project, style, family, subject, recipe)
    if not settings:
        raise PixelError(f'the style "{style}" has no "pixel" settings: add at least a size, like {{"pixel": {{"size": {{"height": 32}}}}}}')
    table = _catalogue().METHODS
    wanted = which or [name for name in table]
    unknown = [name for name in wanted if name not in table]
    if unknown:
        raise PixelError(f'there is no method "{unknown[0]}"; the methods are: {", ".join(table)}')
    steps_said = dict(settings.get("steps") or {})
    steps_said["reduce"] = {key: value for key, value in (steps_said["reduce"] if isinstance(steps_said.get("reduce"), dict) and "command" not in steps_said["reduce"] else {}).items() if key != "method"}
    settings = {**settings, "steps": steps_said}
    result: dict = {"methods": {}, "skipped": {}, "large": [], "warnings": list(notes)}
    for name in wanted:
        method = table[name]
        lacking = _catalogue().missing(method)
        if lacking:
            result["skipped"][name] = f"needs {', '.join(lacking)}" + (f" ({method.licence})" if method.licence else "")
            continue
        if method.fixed_size and not settings.get("size"):
            result["skipped"][name] = 'it needs a size: say it in "size" of the style, like {"height": 32}'
            continue
        done = _process(project, settings, _steps_on(settings, name), family, files, out / name, home, allowed, name, [])
        result["methods"][name] = {"folder": str(out / name), "files": done["files"], "numbers": done["numbers"], "warnings": done["warnings"], "refused": done["refused"]}
        result["large"] = done["large"] if not result["large"] else result["large"]
    return result


# The command line


def _json(command: Callable[[], dict]) -> int:
    try:
        result = command()
    except (PixelError, formats.FormatError, recipes.RecipeError, rounds.RoundError, locks.Busy, OSError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


def main(arguments: "list[str] | None" = None) -> int:
    """Sets up the environment of the chain, runs it, compares its methods, saves the choice of one. Says, in JSON, what happened."""
    parser = argparse.ArgumentParser(prog="python kc.py pixel", description="Pixel art: make large pictures small.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("setup", "say what the environment would be, or with --yes make it"),
        ("status", "say whether the chain can run, with what"),
        ("use", "use a Python that has Pillow and numpy already"),
        ("methods", "list the methods that make a picture small"),
        ("run", "make pictures small, as the style or the recipe says"),
        ("compare", "the same pictures with each method, a folder for each"),
        ("choose", "keep the method that was chosen, in the style"),
        ("again", "make the pictures of a round small once more, from their large versions: a new round"),
    ):
        one = actions.add_parser(action, help=words)
        if action in ("setup", "status", "use", "run", "compare", "again"):
            one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "setup":
            one.add_argument("--yes", action="store_true", help="install: without it nothing is installed")
        if action == "use":
            group = one.add_mutually_exclusive_group(required=True)
            group.add_argument("--python", help="a Python that has Pillow and numpy")
            group.add_argument("--clear", action="store_true", help="go back to the separate environment")
        if action == "again":
            one.add_argument("--project", default=".", help="the folder of the project")
            one.add_argument("--round", required=True, help="the round whose pictures are made small again")
        if action in ("run", "compare", "choose"):
            one.add_argument("--project", default=".", help="the folder of the project")
            one.add_argument("--style", required=True, help="the style")
            one.add_argument("--family", help="the family of the pictures")
        if action in ("run", "compare"):
            one.add_argument("--subject", help="the subject of the pictures, to find what a recipe says of it")
            one.add_argument("--recipe", help="the recipe, if not the one that its family and style say")
            one.add_argument("--in", dest="inputs", action="append", required=True, help="a picture, or a folder that is the frames of an animation; may be repeated")
            one.add_argument("--out", required=True, help="the folder to write into")
        if action in ("run", "again"):
            one.add_argument("--method", help="a method, in place of the one the settings give")
        if action == "compare":
            one.add_argument("--methods", help="the methods to compare, separated by commas (all if not given)")
        if action == "choose":
            one.add_argument("--method", required=True, help="the method")
    options = parser.parse_args(arguments)
    home = getattr(options, "home", None)
    if options.action in ("run", "compare", "again"):
        allowed = trust.allowed(options.project, Path(home) if home else None)
    if options.action == "setup":
        return _json(lambda: setup(home, options.yes))
    if options.action == "status":
        return _json(lambda: status(home))
    if options.action == "use":
        return _json(lambda: use(home, None if options.clear else options.python))
    if options.action == "methods":
        return _json(methods)
    if options.action == "run":
        return _json(lambda: process(options.project, options.style, options.family, options.subject, options.inputs, options.out, home, allowed, options.method, options.recipe))
    if options.action == "again":
        return _json(lambda: again(options.project, options.round, home, allowed, options.method))
    if options.action == "compare":
        which = [name.strip() for name in options.methods.split(",") if name.strip()] if options.methods else None
        return _json(lambda: compare(options.project, options.style, options.family, options.subject, options.inputs, options.out, home, allowed, which, options.recipe))
    return _json(lambda: choose(options.project, options.style, options.method, options.family))


if __name__ == "__main__":
    sys.exit(main())
