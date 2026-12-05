"""What can be measured of a sound: length, loudness, levels, peaks, offset, silences, clipping and, if asked, pitch.

Every threshold is a setting with a default (settings.py); every number is worked out from the samples alone, so the same file gives the
same numbers. A level that does not exist (the peak of digital silence) is None, in the answer null.

Loudness follows ITU-R BS.1770 (K-weighting, 400 ms blocks, absolute and relative gates), done by pyloudnorm, and is in LUFS. It is not
defined for a sound shorter than one block; for those, and for every sound, the active RMS is given too: the RMS of the 10 ms frames (the powers of the channels added, as BS.1770 does) that
are within 30 dB of the loudest frame, in dBFS, which for sound of the middle of the spectrum is close to the loudness.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pyloudnorm
from scipy import signal

from . import pitch, reading
from .errors import SoundProblem
from .reading import to_db

OVERSAMPLING = 4  # true peak: the samples are brought to four times the rate, as BS.1770 annex 2 does
_CHUNK = 1 << 20  # samples at a time through the oversampling, so that a long file does not need four times its size in memory
_CONTEXT = 512  # samples on each side of a chunk, for the filter of the oversampling to have what it needs


def frame_powers(data: np.ndarray, rate: int, frame_ms: float) -> np.ndarray:
    """The power of each whole frame, the powers of the channels added (as BS.1770 does, so that a stereo sound is 3 dB above a mono one with the same signal in each channel). A sound shorter than a frame is one frame; a partial frame at the end is left out."""
    size = max(1, int(round(frame_ms * rate / 1000.0)))
    power = np.sum(data * data, axis=1)
    count = len(power) // size
    if count == 0:
        return np.array([float(np.mean(power))])
    return power[: count * size].reshape(count, size).mean(axis=1)


def active_rms_db(data: np.ndarray, rate: int, settings: dict) -> "float | None":
    """The RMS, in dBFS, of the frames within active_range_db of the loudest frame. None for digital silence."""
    powers = frame_powers(data, rate, settings["frame_ms"])
    loudest = float(powers.max())
    if loudest <= 0:
        return None
    active = powers[powers >= loudest * 10 ** (-settings["active_range_db"] / 10.0)]
    return round(10.0 * math.log10(float(active.mean())), 3)


def integrated_loudness(data: np.ndarray, rate: int, settings: dict) -> "tuple[float | None, str | None]":
    """(LUFS, None), or (None, why not). Not defined under loudness_min_s, and not defined for sound that the gates of BS.1770 all throw away (silence)."""
    if len(data) < int(math.ceil(settings["loudness_min_s"] * rate)):
        return None, f"not defined: the sound is shorter than {settings['loudness_min_s']:g} s, the block that BS.1770 measures"
    try:
        value = float(pyloudnorm.Meter(rate).integrated_loudness(data))
    except ValueError:
        return None, "not defined: the sound is shorter than the block that BS.1770 measures"
    if not math.isfinite(value):
        return None, "not defined: the sound is silent, or under the absolute gate of BS.1770 (-70 LUFS)"
    return round(value, 3), None


def sample_peak(data: np.ndarray) -> float:
    """The largest absolute sample, linear (1.0 is full scale)."""
    return float(np.max(np.abs(data)))


def true_peak(data: np.ndarray) -> float:
    """The largest absolute value of the signal at four times the sample rate, linear. Never under the sample peak."""
    best = sample_peak(data)
    for channel in range(data.shape[1]):
        x = data[:, channel]
        for start in range(0, len(x), _CHUNK):
            lo, hi = max(0, start - _CONTEXT), min(len(x), start + _CHUNK + _CONTEXT)
            up = signal.resample_poly(x[lo:hi], OVERSAMPLING, 1)
            inside = up[(start - lo) * OVERSAMPLING : (min(len(x), start + _CHUNK) - lo) * OVERSAMPLING]
            best = max(best, float(np.max(np.abs(inside))))
    return best


def runs(mask: np.ndarray) -> "tuple[np.ndarray, np.ndarray]":
    """Where the runs of True in a boolean array start and end (the end is one past the last): two arrays of positions."""
    edges = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    return np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)


def silences(data: np.ndarray, rate: int, settings: dict) -> dict:
    """The silences: head, tail and inner runs of samples whose level (the loudest channel) is under the threshold, at least silence_min_ms long.

    A sound that is silent all through has all_silent true, the head as long as itself, and nothing else. Lengths are in seconds.
    """
    level = np.max(np.abs(data), axis=1)
    quiet = level < 10 ** (settings["silence_threshold_db"] / 20.0)
    smallest = max(1, int(round(settings["silence_min_ms"] * rate / 1000.0)))
    count = len(level)
    if quiet.all():  # silent all through, however short: the minimum length is for silences inside a sound
        return {"threshold_db": settings["silence_threshold_db"], "min_ms": settings["silence_min_ms"], "all_silent": True, "head_s": round(count / rate, 6), "tail_s": 0.0, "inner": []}
    starts, ends = runs(quiet)
    keep = (ends - starts) >= smallest
    starts, ends = starts[keep], ends[keep]
    result: dict = {"threshold_db": settings["silence_threshold_db"], "min_ms": settings["silence_min_ms"], "all_silent": False, "head_s": 0.0, "tail_s": 0.0, "inner": []}
    for start, end in zip(starts, ends):
        if start == 0 and end == count:
            result.update(all_silent=True, head_s=round(count / rate, 6))
        elif start == 0:
            result["head_s"] = round(end / rate, 6)
        elif end == count:
            result["tail_s"] = round((end - start) / rate, 6)
        else:
            result["inner"].append({"start_s": round(start / rate, 6), "length_s": round((end - start) / rate, 6)})
    return result


def clipping(data: np.ndarray, rate: int, settings: dict, full_scale: float = 1.0) -> dict:
    """Samples at or beyond clip_threshold of full scale (full_scale is the largest value the file can hold, under 1.0 for 8 bit PCM): how many, and the longest run of consecutive ones of the same sign in any channel (a run of two or more is what clipping sounds like; a jump from the top to the bottom, as a square wave makes, ends a run). clipped_per_channel is that count divided by the number of channels. The longest run of samples at or beyond the threshold of either sign, a jump from the top to the bottom included, is given too, as longest_run_any_sign_samples and _ms."""
    threshold = settings["clip_threshold"] * full_scale
    longest = 0
    longest_any = 0
    total = 0
    for channel in range(data.shape[1]):
        starts, ends = runs(np.abs(data[:, channel]) >= threshold)
        if starts.size:
            longest_any = max(longest_any, int((ends - starts).max()))
        for mask in (data[:, channel] >= threshold, data[:, channel] <= -threshold):
            total += int(mask.sum())
            starts, ends = runs(mask)
            if starts.size:
                longest = max(longest, int((ends - starts).max()))
    return {"threshold": settings["clip_threshold"], "clipped_samples": total, "clipped_per_channel": round(total / data.shape[1], 4), "longest_run_samples": longest, "longest_run_ms": round(longest * 1000.0 / rate, 4), "longest_run_any_sign_samples": longest_any, "longest_run_any_sign_ms": round(longest_any * 1000.0 / rate, 4)}


def dc_offset(data: np.ndarray) -> dict:
    """The mean of the samples of each channel (linear, 1.0 is full scale); "offset" is the channel mean that is furthest from zero, with its sign."""
    means = [float(value) for value in data.mean(axis=0)]
    return {"offset": round(max(means, key=abs), 6) + 0.0, "by_channel": [round(value, 6) + 0.0 for value in means]}


def measure_data(data: np.ndarray, rate: int, settings: dict, with_pitch: bool = False, full_scale: float = 1.0) -> dict:
    """All the measures of samples already read."""
    loudness, note = integrated_loudness(data, rate, settings)
    peak = sample_peak(data)
    result = {
        "duration_s": round(len(data) / rate, 6),
        "sample_rate": rate,
        "channels": data.shape[1],
        "loudness_lufs": loudness,
        "loudness_note": note,
        "active_rms_dbfs": active_rms_db(data, rate, settings),
        "sample_peak_dbfs": to_db(peak),
        "true_peak_dbfs": to_db(true_peak(data)),
        "dc_offset": dc_offset(data),
        "silence": silences(data, rate, settings),
        "clipping": clipping(data, rate, settings, full_scale),
    }
    if with_pitch:
        result["pitch"] = pitch.fundamental(data.mean(axis=1), rate, settings)
    return result


def measure_file(path: "str | Path", settings: dict, with_pitch: bool = False) -> dict:
    """The measures of one file, with what the file says of itself. Raises SoundProblem if it cannot be used."""
    data, rate, about = reading.read(path, settings)
    return {**about, **measure_data(data, rate, settings, with_pitch, reading.full_scale(about["subtype"]))}


def measure_all(files: "list[dict]", settings: dict, with_pitch: bool = False) -> "list[dict]":
    """Each file of the list, in order: {"name", "file", "ok": true, ...measures} or {"name", "file", "ok": false, "problem": words}. One bad file never stops the others."""
    results = []
    for entry in files:
        shown = {"name": entry["name"], "file": entry["file"]}
        try:
            results.append({**shown, "ok": True, **measure_file(entry["file"], settings, with_pitch)})
        except SoundProblem as problem:
            results.append({**shown, "ok": False, "problem": str(problem)})
        except Exception as error:  # a surprise in one file is told as that file's problem: a batch of a hundred is not lost to it
            results.append({**shown, "ok": False, "problem": f"unexpected {type(error).__name__}: {error}"})
    return results
