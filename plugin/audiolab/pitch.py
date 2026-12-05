"""Pitch of voiced material: the fundamental frequency by probabilistic YIN (pYIN), written in NumPy.

What it guarantees: the same samples and settings give the same numbers (nothing random, nothing that depends on time); the median,
10th and 90th percentile are over the frames that carry sound and that the search finds voiced, the voiced fraction is the share of the
frames that carry sound that it finds voiced, and a sound shorter than two periods of "pitch_min_hz" has no frames (a sound shorter than a
frame is still measured: the frames are centred on their instants and padded with silence). It follows pYIN (Mauch and Dixon, "pYIN: a
fundamental frequency estimator using probabilistic threshold distributions", 2014) as the common implementations do, so that the pitch
of a voice measured here is the one pYIN gives it, within half a semitone, unless the voice wanders so widely that a few frames more or
less move its median, or ends quieter and lower than it speaks, where pYIN counts the frames that do not carry sound (README.md, "Sounds:
measures and listening copies", has the comparison).

How:
1. Frames of "pitch_frame_ms", one every "pitch_hop_ms", each centred on its instant. Each is compared with itself shifted by t samples:
   d(t) = sum over the frame of (x[j] - x[j + t])^2, the samples past its end taken as silence, so that a long t pays for what falls off
   the end (a mild preference for the shorter period). d(t) is divided by its running mean, as YIN does, and worked out with an FFT.
2. The troughs (local minima) of that curve are the candidate periods. YIN takes the first one under a threshold; pYIN tries 100
   thresholds, weighted by a beta distribution whose mean is "yin_threshold". Under each threshold the first trough is the likeliest
   and each later one e^-2 times less (a period twice as long is the usual mistake), and when no trough is under it, the deepest one gets
   1 % of it. A threshold that a trough above the band passes (a period shorter than "pitch_max_hz" allows) gives nothing to the band:
   a tone over the band is not found an octave down. A trough is above the band if its period, refined between samples, is too short, so
   a tone just over the band is not held at its edge either. Only true minima count; the ends of the band are not troughs.
3. A hidden Markov model over pitch bins of a tenth of a semitone, each voiced or not, finds the likeliest path (Viterbi): the pitch
   moves at most 35.92 octaves a second, and from one frame to the next voiced turns unvoiced, or back, with probability 0.01. The
   unvoiced states share what the candidates leave, spread as over four octaves whatever the band, so that a wider band does not make
   more frames voiced.
4. A run of voiced frames that rests on the fallback of step 2 alone is not voiced (its troughs, without the fallback, carry under
   EVIDENCE: with the default thresholds, none is under about 0.47): it is a steady shape of noise, such as a whoosh, not a voice.
5. Each voiced frame has the frequency of the candidate in its bin. Only the frames that carry sound count, for the pitch and for the
   voiced fraction: a frame is active if it is within "active_range_db" of the loudest frame and louder than "silence_threshold_db". So a
   silence round a note does not lower the voiced fraction, a hum far under a voice is not its pitch, and a sound with no active frame
   has no pitch.
"""

from __future__ import annotations

import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import fft, signal, special

TARGET_RATE = 16000  # the signal is brought down to about this before the search: the period is found as well, and the search is cheaper
THRESHOLDS = 100  # pYIN's thresholds: 0.01, 0.02 ... 1
FIRST_TROUGH = 2.0  # under a threshold each later trough is e^-2 times less likely than the one before (pYIN's Boltzmann prior)
FALLBACK = 0.01  # the share of a threshold that no trough passes given to the deepest trough (pYIN)
BINS_PER_SEMITONE = 10
OCTAVES_PER_SECOND = 35.92  # how fast the pitch may move between frames (pYIN)
SWITCH = 0.01  # probability that voiced turns unvoiced, or back, from one frame to the next (pYIN)
UNVOICED_SPREAD = 4 * 12 * BINS_PER_SEMITONE  # what the candidates leave is spread as over four octaves of bins, whatever the band
EVIDENCE = 1e-4  # a run of voiced frames needs a frame whose troughs, without the fallback, carry at least this much
MAX_WALK = 16  # samples a period may move when it is refined on the overlap difference
BLOCK = 1 << 20  # samples of frames worked out at a time, so that a long sound does not need all its frames in memory at once
_FLOOR = math.log(np.finfo(float).tiny)  # the log of a probability that is zero


def _decimation(rate: int, highest: float) -> int:
    """How many times the sample rate is divided: down to about TARGET_RATE, but never so far that the highest pitch has under 8 samples to a period."""
    return max(1, min(rate // TARGET_RATE, int(rate // (8 * highest))))


def _threshold_weights(mean: float) -> np.ndarray:
    """The weight of each of the THRESHOLDS thresholds: a beta distribution with a = 2 and the mean asked (pYIN's default, 0.1, is beta(2, 18))."""
    edges = np.linspace(0.0, 1.0, THRESHOLDS + 1)
    return np.diff(special.betainc(2.0, 2.0 / mean - 2.0, edges))


def _normalise(difference: np.ndarray) -> np.ndarray:
    """d(t) divided by its running mean (YIN's cumulative mean normalised difference); 1 where the frame is silent."""
    running = np.cumsum(difference, axis=1) / np.arange(1, difference.shape[1] + 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(running > 0, difference / np.where(running > 0, running, 1.0), 1.0)


def _normalised_differences(frames: np.ndarray, last: int) -> "tuple[np.ndarray, np.ndarray]":
    """For each frame and t = 1 ... last (column t - 1), the normalised difference twice. First the one the candidates come from: the frame
    compared with itself shifted by t, whole, with silence after its end, d(t) = 2 (r(0) - r(t)) - (energy of its first t samples), r the
    autocorrelation. Then the one their periods are refined on: the overlap only, without the energy that falls off the end, which would
    pull a period a little short (0.07 of a semitone at 80 Hz)."""
    length = frames.shape[1]
    size = fft.next_fast_len(2 * length - 1, real=True)
    spectrum = fft.rfft(frames, size, axis=1)
    correlation = fft.irfft(spectrum.real**2 + spectrum.imag**2, size, axis=1)[:, : last + 1]
    squares = frames * frames
    head = np.cumsum(squares, axis=1)[:, :last]
    tail = np.cumsum(squares[:, ::-1], axis=1)[:, :last]
    whole = np.maximum(2.0 * (correlation[:, :1] - correlation[:, 1:]) - head, 0.0)
    return _normalise(whole), _normalise(np.maximum(whole - tail, 0.0))


def _parabola(before: np.ndarray, here: np.ndarray, after: np.ndarray) -> "tuple[np.ndarray, np.ndarray]":
    """The shift (within half a sample either way, else 0) and the value of the lowest point of the parabola through three values."""
    bend = before + after - 2.0 * here
    slope = (after - before) / 2.0
    with np.errstate(divide="ignore", invalid="ignore"):
        shift = np.where((bend > 0) & (np.abs(slope) < bend), -slope / np.where(bend > 0, bend, 1.0), 0.0)
    return shift, here + slope * shift / 2.0


def _candidates(values: np.ndarray, overlap: np.ndarray, shortest: int, longest: int, weights: np.ndarray, lowest: float, highest: float, reduced: float, bins: int) -> "tuple[np.ndarray, ...]":
    """The candidates of a block of frames: (frame, bin, probability, frequency) for each, and for each frame the probability that its
    troughs carry without the fallback (step 4 of the module docstring). values and overlap: the two normalised differences for
    t = 1 ... longest + 2 (see _normalised_differences)."""
    count = len(values)
    thresholds = np.arange(1, THRESHOLDS + 1) / THRESHOLDS
    trough = np.zeros(values.shape, dtype=bool)
    trough[:, 1:-1] = (values[:, 1:-1] < values[:, :-2]) & (values[:, 1:-1] <= values[:, 2:])
    # Troughs above the band: the thresholds they pass are not the band's. A trough is above it when the lowest point of the parabola through
    # it falls at a period shorter than pitch_max_hz allows, the one at the first period of the band too (a tone a little over the band has
    # its trough there); and its depth is that of the parabola, as the period of a tone over the band falls between two samples and its
    # first trough looks shallower than the next. Column k of these is the period k + 2.
    shift, depth = _parabola(values[:, :-2], values[:, 1:-1], values[:, 2:])
    over = trough[:, 1:-1] & (np.arange(2, values.shape[1])[None, :] + shift < reduced / highest)
    above = np.where(over, depth, np.inf).min(axis=1, initial=np.inf)
    allowed = thresholds[None, :] <= above[:, None]
    band = values[:, shortest - 1 : longest]
    in_band = trough[:, shortest - 1 : longest] & ~over[:, shortest - 2 : longest - 1]
    rows, columns = np.nonzero(in_band)
    heights = band[rows, columns]
    below = (heights[:, None] < thresholds[None, :]) & allowed[rows]
    # Among the troughs of a frame under a threshold, the place of each (0 for the first), and how many there are.
    running = np.cumsum(below, axis=0, dtype=np.int32)
    starts = np.searchsorted(rows, np.arange(count))
    ends = np.searchsorted(rows, np.arange(count), side="right")
    before = np.vstack([np.zeros((1, THRESHOLDS), dtype=np.int32), running])
    place = running - before[starts[rows]] - 1
    under = (before[ends] - before[starts])[rows]
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        prior = np.where(below, (1.0 - math.exp(-FIRST_TROUGH)) * np.exp(-FIRST_TROUGH * np.maximum(place, 0)) / (1.0 - np.exp(-FIRST_TROUGH * under)), 0.0)
    probability = prior @ weights
    evidence = np.bincount(rows, weights=probability, minlength=count)
    # The fallback: the thresholds no trough of the band passes (and none above it) go, at FALLBACK, to the deepest trough.
    masked = np.where(in_band, band, np.inf)
    deepest = masked.argmin(axis=1)
    lowest_height = masked[np.arange(count), deepest]
    passed = np.minimum(lowest_height, above)
    spare = FALLBACK * ((thresholds[None, :] <= passed[:, None]) * weights[None, :]).sum(axis=1)
    dense = np.zeros(band.shape)
    dense[rows, columns] = probability
    has = np.isfinite(lowest_height)
    dense[np.flatnonzero(has), deepest[has]] += spare[has]
    frame, column = np.nonzero(dense > 0)
    weight = dense[frame, column]
    # The period of a candidate: from its trough, down the overlap difference to the lowest point near it, refined by a parabola.
    t = shortest + column  # the period in samples; column t - 1 of the differences is its value
    for _ in range(MAX_WALK):  # within the band: the values beside its ends are there (t = shortest - 1 ... longest + 1)
        up = (t < longest) & (overlap[frame, t] < overlap[frame, t - 1])
        down = ~up & (t > shortest) & (overlap[frame, t - 2] < overlap[frame, t - 1])
        if not (up.any() or down.any()):
            break
        t = t + up - down
    shift, _ = _parabola(overlap[frame, t - 2], overlap[frame, t - 1], overlap[frame, t])
    frequency = np.clip(reduced / (t + shift), lowest, highest)
    where = np.clip(np.round(12 * BINS_PER_SEMITONE * np.log2(frequency / lowest)), 0, bins - 1).astype(np.int64)
    return frame, where, weight, frequency, evidence


def _path(observed: "list[tuple[np.ndarray, np.ndarray]]", unvoiced: np.ndarray, bins: int, reach: int) -> np.ndarray:
    """The likeliest sequence of states (Viterbi): for each frame, the bin of the path and whether it is voiced (bin, voiced) as one number,
    bin for voiced and bins + bin for unvoiced. observed[n]: the bins with a candidate in frame n and the log of their probability."""
    width = 2 * reach + 1
    window = 1.0 - np.abs(np.arange(width) - reach) / (reach + 1.0)  # triangular, as pYIN: a small step is likelier than a large one
    log_window = np.log(window)
    sums = np.array([window[max(0, reach - j) : width - max(0, j + reach + 1 - bins)].sum() for j in range(bins)])
    log_sums = np.log(sums)  # each row of the transition sums to 1: at the ends of the band it has fewer places to go
    stay, cross = math.log(1.0 - SWITCH), math.log(SWITCH)
    steps = len(observed)
    code_type = np.min_scalar_type(2 * width)
    back = np.empty((steps, 2, bins), dtype=code_type)
    voiced_row = np.full(bins, _FLOOR)
    score = np.empty((2, bins))
    voiced_row[observed[0][0]] = observed[0][1]
    score[0] = voiced_row
    score[1] = unvoiced[0]
    padded = np.full((2, bins + 2 * reach), -np.inf)
    for n in range(1, steps):
        padded[:, reach : reach + bins] = score - score.max() - log_sums
        moves = sliding_window_view(padded, width, axis=1) + log_window  # [source, target bin, offset]: from bin target + offset - reach
        best = moves.argmax(axis=2)
        value = np.take_along_axis(moves, best[:, :, None], axis=2)[:, :, 0]
        for target in (0, 1):
            kept, switched = value[target] + stay, value[1 - target] + cross
            change = switched > kept
            score[target] = np.where(change, switched, kept)
            back[n, target] = np.where(change, (1 - target) * width + best[1 - target], target * width + best[target])
        voiced_row[:] = _FLOOR
        voiced_row[observed[n][0]] = observed[n][1]
        score[0] += voiced_row
        score[1] += unvoiced[n]
    state = np.empty(steps, dtype=np.int64)
    voiced_or_not, where = divmod(int(np.argmax(score)), bins)
    for n in range(steps - 1, -1, -1):
        state[n] = voiced_or_not * bins + where
        if n:
            source, offset = divmod(int(back[n, voiced_or_not, where]), width)
            voiced_or_not, where = source, where + offset - reach
    return state


def _runs(flags: np.ndarray) -> "list[tuple[int, int]]":
    """The runs of True in a boolean array, as (start, end) with end excluded."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], flags.astype(np.int8), [0]))))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def fundamental(mono: np.ndarray, rate: int, settings: dict) -> dict:
    """Median, 10th and 90th percentile of the fundamental in Hz over the voiced frames that are active, the voiced fraction of the active
    frames, how many frames are active and how many of them voiced. A sound shorter than two periods of the lowest pitch has no frames, and
    one with no active frame has no pitch."""
    lowest, highest = settings["pitch_min_hz"], settings["pitch_max_hz"]
    step = _decimation(rate, highest)
    x = signal.resample_poly(mono, 1, step) if step > 1 else np.asarray(mono, dtype=float)
    reduced = rate / step
    shortest = max(2, int(reduced // highest))
    longest = int(math.ceil(reduced / lowest))
    frame = max(int(round(settings["pitch_frame_ms"] * reduced / 1000.0)), 2 * longest + 3)  # at least two periods of the lowest pitch
    hop = max(1, int(round(settings["pitch_hop_ms"] * reduced / 1000.0)))
    empty = {"f0_median_hz": None, "f0_p10_hz": None, "f0_p90_hz": None, "voiced_fraction": None, "frames_active": 0, "frames_voiced": 0}
    if len(x) < 2 * longest + 3:  # a shorter sound is still framed: the frames are centred and padded with silence
        return empty
    padded = np.concatenate([np.zeros(frame // 2), x, np.zeros(frame // 2)])
    starts = np.arange(0, len(padded) - frame + 1, hop)
    bins = int(math.floor(12 * BINS_PER_SEMITONE * math.log2(highest / lowest))) + 1
    weights = _threshold_weights(settings["yin_threshold"])
    powers = np.empty(len(starts))
    found: "list[tuple[np.ndarray, ...]]" = []
    evidence = np.empty(len(starts))
    block = max(1, BLOCK // frame)
    for first in range(0, len(starts), block):
        frames = padded[starts[first : first + block, None] + np.arange(frame)[None, :]]
        powers[first : first + len(frames)] = np.mean(frames * frames, axis=1)
        values, overlap = _normalised_differences(frames, longest + 2)
        at, where, weight, frequency, carried = _candidates(values, overlap, shortest, longest, weights, lowest, highest, reduced, bins)
        found.append((at + first, where, weight, frequency))
        evidence[first : first + len(frames)] = carried
    if powers.max() <= 0:
        return empty
    floor = max(powers.max() * 10 ** (-settings["active_range_db"] / 10.0), 10 ** (settings["silence_threshold_db"] / 10.0))
    active = powers >= floor
    if not active.any():
        return empty
    at, where, weight, frequency = (np.concatenate(parts) for parts in zip(*found))
    # One probability per bin and frame (two candidates of a frame can fall in one bin), and the frequency of the likelier one.
    order = np.lexsort((-weight, where, at))
    at, where, weight, frequency = at[order], where[order], weight[order], frequency[order]
    first_of = np.ones(len(at), dtype=bool)
    first_of[1:] = (at[1:] != at[:-1]) | (where[1:] != where[:-1])
    groups = np.cumsum(first_of) - 1
    summed = np.bincount(groups, weights=weight)
    at, where, frequency = at[first_of], where[first_of], frequency[first_of]
    voiced_probability = np.minimum(np.bincount(at, weights=summed, minlength=len(starts)), 1.0)
    unvoiced = np.log((1.0 - voiced_probability) / UNVOICED_SPREAD + np.finfo(float).tiny)
    splits = np.searchsorted(at, np.arange(1, len(starts)))
    observed = list(zip(np.split(where, splits), np.split(np.log(summed + np.finfo(float).tiny), splits)))
    reach = max(1, min(bins, int(round(OCTAVES_PER_SECOND * 12 * hop / reduced)) * BINS_PER_SEMITONE // 2))
    state = _path(observed, unvoiced, bins, reach)
    voiced = state < bins
    for start, end in _runs(voiced):
        if evidence[start:end].max() < EVIDENCE:
            voiced[start:end] = False
    # A voiced frame has the frequency of its candidate in the bin of the path; the centre of the bin if the path crossed a bin without one.
    # Only the active ones count: the path runs through the quiet frames too, but a hum far under a voice is not its pitch.
    chosen = np.flatnonzero(voiced & active)
    keys = at * bins + where
    wanted = chosen * bins + state[chosen]
    place = np.minimum(np.searchsorted(keys, wanted), max(0, len(keys) - 1))
    own = (keys[place] == wanted) if len(keys) else np.zeros(len(chosen), dtype=bool)
    centre = lowest * 2 ** (state[chosen] / (12 * BINS_PER_SEMITONE))
    heard = np.where(own, frequency[place] if len(keys) else centre, centre)
    result = dict(empty, frames_active=int(active.sum()), frames_voiced=int(len(chosen)), voiced_fraction=round(len(chosen) / int(active.sum()), 4))
    if len(heard):
        p10, median, p90 = np.percentile(heard, [10, 50, 90])
        result.update(f0_median_hz=round(float(median), 3), f0_p10_hz=round(float(p10), 3), f0_p90_hz=round(float(p90), 3))
    return result
