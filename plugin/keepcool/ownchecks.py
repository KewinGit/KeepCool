"""The checks of KeepCool itself: the names a rule may use to act as one, and what each may be given.

A rule acts as a check of KeepCool with {"as": "check", "keepcool": "<name>", "with": {...}}, instead of
{"as": "check", "command": "<name of a command of the project>"}: exactly one of the two. What the checks do is in
pixelart/framechecks.py (and pixelart/partchecks.py, for the checks on parts), which need Pillow and numpy and so runs in the environment of the pixel art chain; here
is only what has to be known without it, so that a rule is checked when it is written. A test keeps the two tables
in step. More checks are more entries in REGISTRY, with their run in the environment (or, for a check that needs no
pictures, here).

The checks on sounds (looks_at SOUNDS, run by audiolab/soundchecks.py in the audio environment) are named with "sound-" in front, and a rule
that names one holds for sounds only ("kinds": ["audio"], see formats.kinds_problems()). Of them, only the starter rules switch some on by default.
The exception is sound-provenance, which looks at no samples: checks.py runs it itself, with the standard library, and it needs no environment.

The checks on named parts and points (looks_at PARTS, run by pixelart/partchecks.py) are never on by default, and a rule names the parts or points
in "with" (the names of a parts file, see parts.py).

"with" is optional unless a check needs something that has no default (the pairs of a mirror, the row of the ground). What a
parameter means, and its default, is told in framechecks.py, or in partchecks.py for the checks on parts.

Standard library only; it imports nothing of KeepCool, so that formats.py can use it.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

#: Where a check gets its frames from. "frames": the frames of an animation, as they are in the round.
FRAMES = "frames"
#: "parts": the frames and also the parts and named points that the project gives for the animation (see parts.py). These checks are
#: never on by default: a rule names the parts or points and the threshold.
PARTS = "parts"
#: "sound": the sound file of an item of kind "audio" (and what the item says of itself: genre, duration, loudness, loop).
SOUNDS = "sound"


@dataclass(frozen=True)
class Own:
    """One check of KeepCool: its name, what it looks at, what it may be given and what it must be given."""

    name: str
    looks_at: str
    summary: str
    params: "dict[str, tuple]" = field(default_factory=dict)
    required: "tuple[str, ...]" = ()
    either: "tuple[str, ...]" = ()  # exactly one of these must be given
    needs: "dict[str, str]" = field(default_factory=dict)  # a parameter that means nothing without another: {parameter: the one it needs}
    at_most_one: "tuple[str, ...]" = ()  # these exclude one another: two of them say two things about the same window
    at_least_one: "tuple[str, ...]" = ()  # a check that has nothing to compare with needs one of these


#: The containers that libsndfile names; the file of a sound is told to be one of these. WAVEX (a WAV with the extensible header, which most tools
#: write above 16 bits) and RF64 are WAV for sound-format: the header says how the samples are held, not another container.
CONTAINERS = ("WAV", "AIFF", "AU", "RAW", "PAF", "SVX", "NIST", "VOC", "IRCAM", "W64", "MAT4", "MAT5", "PVF", "XI", "HTK", "SDS", "AVR", "WAVEX", "SD2", "FLAC", "CAF", "WVE", "OGG", "MPC2K", "RF64", "MP3")

#: Each parameter is ("integer", least, most), ("number", least, most), ("boolean",), ("range", least, most) (two numbers, the first under the second),
#: ("pairs",), ("name",) (the name of a part or point), ("names", 2) (two different ones), ("choice", (words...)) (one of the words; with a third item True, whatever the case of the word).
REGISTRY: "dict[str, Own]" = {
    entry.name: entry
    for entry in (
        Own("silhouette-jump", FRAMES, "the silhouette moves or changes too much between two neighbouring frames", {"shift": ("number", 0.01, 10), "overlap": ("number", 0, 1)}),
        Own(
            "colours",
            FRAMES,
            "a colour that only one frame has, too many colours in a frame, colours outside the palette of the style",
            {"most_colours": ("integer", 1, 4096), "elsewhere": ("integer", 0, 1000), "palette_distance": ("integer", 0, 255), "pixel_art_up_to": ("integer", 1, 4096)},
        ),
        Own("stray-pixels", FRAMES, "a few pixels apart from the silhouette", {"size": ("integer", 1, 64)}),
        Own("mirror", FRAMES, "frames of an animation that are not the mirror of those of another", {"pairs": ("pairs",), "tolerance": ("number", 0, 1)}, required=("pairs",)),
        Own("ground", FRAMES, "silhouette pixels below the row of the ground", {"row": ("integer", 0, 100000)}, required=("row",)),
        # The checks on named parts and points. They need the parts file of the animation, and are on only where a rule says so.
        Own("part-disappears", PARTS, "a part that is gone from a frame (under min_pixels) while a neighbouring frame has it", {"part": ("name",), "min_pixels": ("integer", 1, 16_000_000)}, required=("part",)),
        Own("part-jump", PARTS, "a part or a point that moves further than most_px between neighbouring frames", {"part": ("name",), "point": ("name",), "most_px": ("number", 0, 100000)}, either=("part", "point")),
        Own("parts-detached", PARTS, "two parts that touch in fewer than min_contact pixels in a frame", {"parts": ("names", 2), "min_contact": ("integer", 1, 16_000_000)}, required=("parts",)),
        Own("part-colour", PARTS, "colours of the own pixels of a part that only one frame has, beyond most_new pixels", {"part": ("name",), "most_new": ("integer", 0, 16_000_000)}, required=("part",)),
        Own("part-flip", PARTS, "the main axis of a part turns by more than most_degrees between neighbouring frames", {"part": ("name",), "most_degrees": ("number", 0, 90)}, required=("part",)),
        Own("point-distance", PARTS, "the distance between two points differs from its median by more than most_change_px", {"points": ("names", 2), "most_change_px": ("number", 0, 100000)}, required=("points",)),
        # The checks on sounds. They need the audio environment, and hold for sounds only.
        Own("sound-duration", SOUNDS, "the sound is shorter than min_s or longer than max_s; without them, further than a tolerance from the duration the item says", {"min_s": ("number", 0, 3600), "max_s": ("number", 0, 3600), "tolerance": ("number", 0, 1)}),
        Own("sound-true-peak", SOUNDS, "the true peak is above ceiling_dbtp", {"ceiling_dbtp": ("number", -60, 6)}),
        Own("sound-clipping", SOUNDS, "a run of more than most_run samples (or most_run_ms milliseconds) of one sign, or of any sign with any_sign, at or beyond threshold (a fraction of full scale); or more than most_clipped such samples in all", {"threshold": ("number", 0.1, 1), "most_run": ("integer", 1, 10_000_000), "most_run_ms": ("number", 0, 60000), "any_sign": ("boolean",), "most_clipped": ("integer", 0, 1_000_000_000)}),
        Own("sound-near-silence", SOUNDS, "the whole sound is under peak_db", {"peak_db": ("number", -140, 0)}),
        Own("sound-silences", SOUNDS, "a silence at the head longer than head_s, at the tail longer than tail_s, or inside longer than inner_s; or silences that add up to more than total_s", {"head_s": ("number", 0, 3600), "tail_s": ("number", 0, 3600), "inner_s": ("number", 0, 3600), "total_s": ("number", 0, 3600), "min_s": ("number", 0, 3600), "threshold_db": ("number", -140, 0)}),
        Own(
            "sound-edges",
            SOUNDS,
            "the start or the end (a window of ms milliseconds, of samples samples, or of percent of the duration) has a peak above level_db, or above start_level_db or end_level_db (a click)",
            {
                "ms": ("number", 0.001, 1000),
                "samples": ("integer", 1, 100_000_000),
                "percent": ("number", 0.001, 100),
                "level_db": ("number", -140, 0),
                "start_level_db": ("number", -140, 0),
                "end_level_db": ("number", -140, 0),
                "only": ("choice", ("start", "end")),
            },
            at_most_one=("ms", "samples", "percent"),
        ),
        Own(
            "sound-attack",
            SOUNDS,
            "the sound takes longer than most_ms to reach half of its peak, counted from the start or from the onset (the first sample over onset_db), the peak looked for within peak_window_ms of it",
            {"most_ms": ("number", 0, 60000), "onset_db": ("number", -140, 0), "peak_window_ms": ("number", 0.01, 60000)},
            needs={"peak_window_ms": "onset_db"},
        ),
        Own("sound-dc-offset", SOUNDS, "the mean of the samples is further than most from zero", {"most": ("number", 0, 1)}),
        Own("sound-loudness", SOUNDS, "the loudness (LUFS, or the active RMS of a sound too short for LUFS) is further than tolerance dB from the target", {"target": ("number", -70, 0), "target_rms_db": ("number", -70, 0), "tolerance": ("number", 0, 30)}),
        Own("sound-variants", SOUNDS, "variants of one subject that are too alike: correlation, third-octave spectrum and time of the peak all close", {"most_correlation": ("number", 0, 1), "least_spectral_db": ("number", 0, 60), "least_peak_ms": ("number", 0, 10000), "band_range_db": ("number", 1, 120)}),
        Own("sound-pitch", SOUNDS, "the median pitch is outside a band, or its spread is over most_spread semitones", {"around_hz": ("number", 20, 5000), "semitones": ("number", 0, 48), "between_hz": ("range", 20, 5000), "most_spread": ("number", 0, 48)}, either=("around_hz", "between_hz")),
        Own(
            "sound-format",
            SOUNDS,
            "the file is not in the container, at the sample rate, with the channels, the bit depth or the encoding that the rule asks for (read from the header, so it needs no decoding)",
            {"container": ("choice", CONTAINERS, True), "sample_rate": ("integer", 1000, 1_000_000), "channels": ("integer", 1, 64), "bit_depth": ("choice", (8, 16, 24, 32, 64)), "encoding": ("choice", ("pcm", "float"))},
            at_least_one=("container", "sample_rate", "channels", "bit_depth", "encoding"),
        ),
        Own("sound-loop-seam", SOUNDS, "the jump between the last and the first sample of a loop is over most_steps typical steps of the signal", {"most_steps": ("number", 0, 1000), "every": ("boolean",)}),
        # The one check on sounds that needs no audio library: it reads what the item says of where the sound came from, so checks.py runs it itself.
        Own("sound-provenance", SOUNDS, "the sound does not say where it came from, or says it incompletely: no generator; for ComfyUI no workflow, model file or seed; for a command or a folder no layer, or a layer without what its kind needs (source and licence if the maker made it, and file and address if it was taken); for a command also no seed"),
    )
}

#: What the name of a part or a point looks like in a parts file (see formats.py).
_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")

#: The most pairs a mirror may declare.
MOST_PAIRS = 100


def _shown(value: Any) -> str:
    return repr(value)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def problems(name: Any, given: Any) -> "list[str]":
    """What is wrong with the name of a check of KeepCool and the "with" given to it, in words; empty if it is fine. given None is "with" left out."""
    if not _text(name) or name not in REGISTRY:
        return [f'field "acts": "keepcool" must be the name of a check of KeepCool, one of: {", ".join(REGISTRY)}; found {_shown(name)}']
    if given is None:
        given = {}
    if not isinstance(given, dict):
        return [f'field "acts": "with" must be an object, found {_shown(given)}']
    entry, found = REGISTRY[name], []
    for key, value in given.items():
        kind = entry.params.get(key)
        if kind is None:
            found.append(f'field "acts": "{key}" is not a parameter of {name}' + (f" (they are {', '.join(entry.params)})" if entry.params else " (it has none)"))
        elif kind[0] == "pairs":
            found += _pairs_problems(value)
        elif kind[0] == "name" and not _is_name(value):
            found.append(f'field "acts": "{key}" of {name} must be the name of a part or point of the parts file (1 to 40 letters, digits, "-" or "_"), found {_shown(value)}')
        elif kind[0] == "names" and not (isinstance(value, list) and len(value) == 2 and all(_is_name(each) for each in value) and value[0] != value[1]):
            found.append(f'field "acts": "{key}" of {name} must be a list of two different names from the parts file, found {_shown(value)}')
        elif kind[0] == "choice" and not _one_of(value, kind):
            found.append(f'field "acts": "{key}" of {name} must be one of {", ".join(str(each) for each in kind[1])}, found {_shown(value)}')
        elif kind[0] == "boolean" and type(value) is not bool:
            found.append(f'field "acts": "{key}" of {name} must be true or false, found {_shown(value)}')
        elif kind[0] == "range" and not (
            isinstance(value, list) and len(value) == 2 and all(type(each) in (int, float) and math.isfinite(each) and kind[1] <= each <= kind[2] for each in value) and value[0] < value[1]
        ):
            found.append(f'field "acts": "{key}" of {name} must be two numbers from {kind[1]} to {kind[2]}, the first under the second, found {_shown(value)}')
        elif kind[0] == "integer" and not (type(value) is int and kind[1] <= value <= kind[2]):
            found.append(f'field "acts": "{key}" of {name} must be a whole number from {kind[1]} to {kind[2]}, found {_shown(value)}')
        elif kind[0] == "number" and not (type(value) in (int, float) and math.isfinite(value) and kind[1] <= value <= kind[2]):
            found.append(f'field "acts": "{key}" of {name} must be a number from {kind[1]} to {kind[2]}, found {_shown(value)}')
    if not found and name == "sound-duration" and "min_s" in given and "max_s" in given and given["min_s"] > given["max_s"]:
        found.append('field "acts": "min_s" of sound-duration cannot be over "max_s"')
    found += [f'field "acts": {name} needs "{key}" in "with"' for key in entry.required if key not in given]
    if entry.at_most_one and sum(key in given for key in entry.at_most_one) > 1:
        found.append(f'field "acts": {name} takes at most one of {" and ".join(chr(34) + key + chr(34) for key in entry.at_most_one)} in "with"')
    if entry.at_least_one and not any(key in given for key in entry.at_least_one):
        found.append(f'field "acts": {name} needs at least one of {" and ".join(chr(34) + key + chr(34) for key in entry.at_least_one)} in "with"')
    for key, other in entry.needs.items():
        if key in given and other not in given:
            found.append(f'field "acts": "{key}" of {name} needs "{other}" too: without it the count starts at the first sample of the file, and a window there can hold only silence')
    if entry.either and sum(key in given for key in entry.either) != 1:
        found.append(f'field "acts": {name} needs exactly one of {" and ".join(chr(34) + key + chr(34) for key in entry.either)} in "with"')
    return found


def pitch_band_problems(given: Any, where: str) -> "list[str]":
    """What is wrong with a band of pitch given outside a rule (the band of a voice recipe), which is the "with" of sound-pitch: the same parameters, the same limits.

    `where` replaces the place that the messages of a rule name ("field \"acts\"")."""
    if not isinstance(given, dict):
        return [f"{where} must be an object like {{\"between_hz\": [100, 200]}} or {{\"around_hz\": 150, \"semitones\": 4}}, found {_shown(given)}"]
    return [found.replace('field "acts"', where, 1) for found in problems("sound-pitch", given)]


def _one_of(value: Any, kind: tuple) -> bool:
    """Whether a value is one of the words of a "choice" (a number is never a word, and True is not 1)."""
    if len(kind) > 2 and kind[2] and isinstance(value, str):
        return value.upper() in kind[1]
    return any(type(value) is type(each) and value == each for each in kind[1])


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and bool(_NAME.fullmatch(value))


def _pairs_problems(value: Any) -> "list[str]":
    if not isinstance(value, list) or not value or len(value) > MOST_PAIRS:
        return [f'field "acts": "pairs" must be a list of 1 to {MOST_PAIRS} pairs, [name, its mirror], found {_shown(value)}']
    bad = [pair for pair in value if not (isinstance(pair, list) and len(pair) == 2 and all(_text(each) for each in pair) and pair[0] != pair[1])]
    if bad:
        return [f'field "acts": each of "pairs" must be two different names of animations (an id or a subject), [name, its mirror], found {_shown(bad[0])}']
    return []
