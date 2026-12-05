"""The thresholds of the audio program, each with its default and its meaning, and the checking of what a job says about them."""

from __future__ import annotations

from typing import Any

from .errors import JobError

#: name: (default, lowest, highest, what it is). A job may give any of them under "settings"; what it leaves out is the default.
SETTINGS: "dict[str, tuple[float, float, float, str]]" = {
    "frame_ms": (10.0, 1.0, 1000.0, "length of the frames the active RMS is made from, in milliseconds"),
    "active_range_db": (30.0, 1.0, 120.0, "a frame is active, for the active RMS, if it is within this many dB of the loudest frame"),
    "loudness_min_s": (0.4, 0.4, 60.0, "a sound shorter than this has no integrated loudness (BS.1770 measures blocks of 0.4 s); it gets the active RMS only"),
    "silence_threshold_db": (-60.0, -140.0, 0.0, "a sample is silent when its level, the loudest channel, is under this, in dBFS"),
    "silence_min_ms": (100.0, 0.0, 600000.0, "a run of silent samples is a silence only if it lasts at least this long, in milliseconds"),
    "clip_threshold": (0.999, 0.1, 1.0, "a sample is clipped when its absolute value reaches this fraction of full scale"),
    "pitch_min_hz": (40.0, 20.0, 2000.0, "the lowest fundamental that the pitch search looks for, in Hz (a low voice goes under 50 Hz where it creaks)"),
    "pitch_max_hz": (1000.0, 40.0, 5000.0, "the highest fundamental that the pitch search looks for, in Hz"),
    "yin_threshold": (0.1, 0.01, 0.9, "pYIN: the mean of the thresholds the normalised difference is compared with, spread as a beta distribution (lower is stricter)"),
    "pitch_frame_ms": (85.0, 10.0, 1000.0, "length of the frames the pitch is looked for in, in milliseconds; a frame always holds two periods of pitch_min_hz"),
    "pitch_hop_ms": (10.0, 1.0, 1000.0, "step between the frames the pitch is looked for in, in milliseconds"),
    "max_seconds": (600.0, 1.0, 36000.0, "a file longer than this is not read (a small compressed file can hold hours of sound)"),
    "target_lufs": (-18.0, -60.0, 0.0, "listening copies: the integrated loudness they are brought to, in LUFS (see listening.py for why -18)"),
    "true_peak_ceiling_db": (-1.0, -30.0, 0.0, "listening copies: the true peak is never raised past this, in dBFS"),
}

#: Options that are not numbers: name: (default, allowed values).
CHOICES: "dict[str, tuple[str, tuple[str, ...]]]" = {
    "format": ("auto", ("auto", "mp3", "wav")),
}


def defaults() -> dict:
    """Every setting with its default, and what each means: what `python -m audiolab defaults` prints."""
    numbers = {name: {"default": value[0], "min": value[1], "max": value[2], "meaning": value[3]} for name, value in SETTINGS.items()}
    return {"settings": numbers, "choices": {name: {"default": value[0], "allowed": list(value[1])} for name, value in CHOICES.items()}}


def resolve(given: Any) -> dict:
    """The settings of a job: the defaults, with what the job gives over them. A name that is not a setting, or a value outside its range, is a JobError."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise JobError('"settings" must be an object')
    result: dict = {name: value[0] for name, value in SETTINGS.items()} | {name: value[0] for name, value in CHOICES.items()}
    for name, value in given.items():
        if name in SETTINGS:
            _, low, high, _ = SETTINGS[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise JobError(f'setting "{name}" must be a number from {low:g} to {high:g}, found {value!r}')
            result[name] = float(value)
        elif name in CHOICES:
            if value not in CHOICES[name][1]:
                raise JobError(f'setting "{name}" must be one of {", ".join(CHOICES[name][1])}, found {value!r}')
            result[name] = value
        else:
            raise JobError(f'"{name}" is not a setting. The settings are: {", ".join([*SETTINGS, *CHOICES])}')
    if result["pitch_min_hz"] >= result["pitch_max_hz"]:
        raise JobError('"pitch_min_hz" must be lower than "pitch_max_hz"')
    return result
