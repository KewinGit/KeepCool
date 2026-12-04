"""Pitch of voiced material: the fundamental frequency by YIN, written in NumPy.

YIN (de Cheveigne and Kawahara, 2002): in each frame the difference function d(t) = sum over the window of (x[j] - x[j + t])^2 says how
badly the frame matches itself shifted by t samples; it is divided by its running mean (so that it starts at 1 and does not favour t = 0),
and the first t whose value falls under a threshold, followed down to its local minimum and refined with a parabola through three points,
is the period. A frame where no t falls under the threshold is not voiced. d(t) is worked out with an FFT, so a frame costs a few tens of
microseconds.

Only the frames that carry sound count: a frame is active if it is within "active_range_db" of the loudest frame and louder than
"silence_threshold_db". The voiced fraction is voiced frames over active frames, so a silence round a note does not lower it.
"""

from __future__ import annotations

import math

import numpy as np
from scipy import signal

TARGET_RATE = 16000  # the signal is brought down to about this before the search: the period is found as well, and the search is cheaper


def _decimation(rate: int, highest: float) -> int:
    """How many times the sample rate is divided: down to about TARGET_RATE, but never so far that the highest pitch has under 8 samples to a period."""
    return max(1, min(rate // TARGET_RATE, int(rate // (8 * highest))))


def _cmndf(segment: np.ndarray, window: int, longest: int) -> np.ndarray:
    """The cumulative mean normalised difference of a frame (window + longest samples), for periods 0 to longest."""
    size = 1 << int(math.ceil(math.log2(len(segment) + window)))
    head = segment[:window]
    cross = np.fft.irfft(np.conj(np.fft.rfft(head, size)) * np.fft.rfft(segment, size), size)[: longest + 1]
    squares = np.concatenate(([0.0], np.cumsum(segment * segment)))
    shifted = squares[window : window + longest + 1] - squares[: longest + 1]
    difference = np.maximum(squares[window] + shifted - 2.0 * cross, 0.0)
    running = np.cumsum(difference[1:])
    result = np.ones(longest + 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        result[1:] = np.where(running > 0, difference[1:] * np.arange(1, longest + 1) / running, 1.0)
    return result


def _period(values: np.ndarray, shortest: int, threshold: float) -> "float | None":
    """The period, in samples, that the cumulative difference of a frame points to, or None if the frame is not voiced."""
    below = np.flatnonzero(values[2:] < threshold)  # from the shortest period there is, not from pitch_max_hz: a tone above it would otherwise be found an octave down
    if below.size == 0:
        return None
    t = 2 + int(below[0])
    while t + 1 < len(values) and values[t + 1] < values[t]:
        t += 1
    if t < shortest:
        return None  # its period is shorter than the highest pitch asked for: not voiced in the range
    if 1 <= t < len(values) - 1:
        before, here, after = values[t - 1], values[t], values[t + 1]
        bend = before - 2.0 * here + after
        if bend > 0:
            return t + 0.5 * (before - after) / bend
    return float(t)


def fundamental(mono: np.ndarray, rate: int, settings: dict) -> dict:
    """Median, 10th and 90th percentile of the fundamental in Hz over the voiced frames, and the voiced fraction. A sound too short for a frame has no frames."""
    lowest, highest = settings["pitch_min_hz"], settings["pitch_max_hz"]
    step = _decimation(rate, highest)
    x = signal.resample_poly(mono, 1, step) if step > 1 else mono
    reduced = rate / step
    longest = int(math.ceil(reduced / lowest))
    shortest = max(2, int(reduced // highest))
    window = longest
    frame = window + longest
    hop = max(1, int(round(settings["pitch_hop_ms"] * reduced / 1000.0)))
    starts = range(0, len(x) - frame + 1, hop)
    powers = np.array([float(np.mean(x[s : s + frame] ** 2)) for s in starts])
    empty = {"f0_median_hz": None, "f0_p10_hz": None, "f0_p90_hz": None, "voiced_fraction": None, "frames_active": 0, "frames_voiced": 0}
    if powers.size == 0 or powers.max() <= 0:
        return empty
    floor = max(powers.max() * 10 ** (-settings["active_range_db"] / 10.0), 10 ** (settings["silence_threshold_db"] / 10.0))
    found = []
    active = 0
    for s, power in zip(starts, powers):
        if power < floor:
            continue
        active += 1
        period = _period(_cmndf(x[s : s + frame], window, longest), shortest, settings["yin_threshold"])
        if period is not None:
            found.append(reduced / period)
    if active == 0:
        return empty
    result = dict(empty, frames_active=active, frames_voiced=len(found), voiced_fraction=round(len(found) / active, 4))
    if found:
        p10, median, p90 = np.percentile(found, [10, 50, 90])
        result.update(f0_median_hz=round(float(median), 3), f0_p10_hz=round(float(p10), 3), f0_p90_hz=round(float(p90), 3))
    return result
