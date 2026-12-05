"""Reading a file of sound: what soundfile can open, as floating point numbers between -1 and 1, one column for each channel."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile

from .errors import SoundProblem

MOST_CHANNELS = 2


#: The bit depth that each subtype of soundfile holds its samples in; a compressed subtype (Vorbis, Opus, MP3) has none.
_BITS = {"PCM_S8": 8, "PCM_U8": 8, "PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "FLOAT": 32, "DOUBLE": 64}


def header(path: "str | Path") -> dict:
    """What a file says of itself in its header, without decoding it: {"format" (the container, such as WAV), "subtype", "sample_rate", "channels",
    "bit_depth" (None for a compressed subtype), "encoding" ("pcm", "float" or None)}. Raises SoundProblem, in words, if it is not there or not a
    sound that soundfile opens."""
    path = Path(path)
    if not path.is_file():
        raise SoundProblem("there is no such file")
    try:
        info = soundfile.info(str(path))
    except (soundfile.LibsndfileError, RuntimeError, OSError) as error:
        raise SoundProblem(f"this is not a sound that can be read: {_why(error)}") from None
    encoding = "pcm" if info.subtype.startswith("PCM_") else "float" if info.subtype in ("FLOAT", "DOUBLE") else None
    return {"format": info.format, "subtype": info.subtype, "sample_rate": int(info.samplerate), "channels": int(info.channels), "bit_depth": _BITS.get(info.subtype), "encoding": encoding}


def read(path: "str | Path", settings: dict) -> "tuple[np.ndarray, int, dict]":
    """The samples of a file as float64 with shape (frames, channels), its sample rate, and what the file says of itself.

    Raises SoundProblem, in words, for a file that is not there, is not sound that soundfile reads, has nothing in it, has more than two
    channels, is longer than the limit (checked from the header, before anything is decoded), or has values that are not numbers.
    """
    path = Path(path)
    if not path.is_file():
        raise SoundProblem("there is no such file")
    try:
        header = soundfile.info(str(path))
    except (soundfile.LibsndfileError, RuntimeError, OSError) as error:
        raise SoundProblem(f"this is not a sound that can be read: {_why(error)}") from None
    if header.channels > MOST_CHANNELS:
        raise SoundProblem(f"it has {header.channels} channels; only mono and stereo are measured")
    if header.samplerate <= 0 or header.frames <= 0:
        raise SoundProblem("there is no sound in it")
    if header.frames / header.samplerate > settings["max_seconds"]:
        raise SoundProblem(f"it lasts {header.frames / header.samplerate:.0f} s, more than the {settings['max_seconds']:g} s that are read")
    try:
        data, rate = soundfile.read(str(path), dtype="float64", always_2d=True)
    except (soundfile.LibsndfileError, RuntimeError, OSError, ValueError) as error:
        raise SoundProblem(f"it could not be read to the end: {_why(error)}") from None
    if data.shape[0] == 0:
        raise SoundProblem("there is no sound in it")
    if not np.all(np.isfinite(data)):
        raise SoundProblem("it holds values that are not numbers (NaN or infinite)")
    return data, int(rate), {"format": header.format, "subtype": header.subtype}


def full_scale(subtype: str) -> float:
    """The largest positive value a file of this subtype can hold, as a fraction of 1.0: 127/128 for 8 bit PCM, whose top step is below 1.0."""
    return 127 / 128 if subtype in ("PCM_S8", "PCM_U8") else 1.0


def _why(error: Exception) -> str:
    """What libsndfile said, without its own line breaks."""
    text = " ".join(str(error).split())
    return text[:300] if text else type(error).__name__


def to_db(value: float) -> "float | None":
    """A level (linear, 1.0 is full scale) in dBFS, to 3 decimals; None for silence, which JSON cannot say as minus infinity."""
    return round(20.0 * math.log10(value), 3) if value > 0 else None
