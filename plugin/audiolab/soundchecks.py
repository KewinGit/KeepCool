"""KeepCool's own checks of sounds, from the samples and the measures of audiolab: where they are told, and what each one marks.

A check looks at one sound of a round (or, for the variants, at the sounds of one subject) and says, when something is wrong, one short
sentence with the numbers in it, and the measures that led to it. It only marks: the person judges. Nothing here writes anywhere. The checks,
with their parameters and the defaults used when a rule gives none (the names and the ranges that rules may use are the ones of
keepcool/ownchecks.py, which a test keeps in step with this table):

- sound-duration: "min_s" and "max_s" (seconds). Without either, the duration the item says of itself (sound.duration) with a "tolerance"
  of 0.1: a tenth of it, and never under 20 ms. A sound that has neither is a problem of that item: there is nothing to compare with.
- sound-true-peak: the true peak (4 times oversampled) is above "ceiling_dbtp" (-1).
- sound-clipping: a run of consecutive samples of the same sign, in one channel, at or beyond "threshold" (0.999) of full scale, longer than
  "most_run" (3) samples or, if "most_run_ms" is given, than that many milliseconds (which holds at every sample rate: a square wave at full
  scale has runs of half its period, and is not clipping). With "any_sign": true the run may change sign, so that samples that jump from the
  top to the bottom count as one run. With "most_clipped" the samples at or beyond the threshold are counted wherever they are, in a row or
  not, as the mean over the channels (what an ffmpeg astats "Peak count" of a whole file is: a stereo file with 101 samples at full scale in
  each channel has 101, not 202), and more than that many are marked; a rule that gives only "most_clipped" looks at that count and at no run, unless it gives a run
  limit too.
- sound-near-silence: the whole sound is under "peak_db" (-60) as a sample peak, or is digital silence.
- sound-silences: a silence (samples under "threshold_db", -60, the loudest channel) at the head longer than "head_s", at the tail longer than
  "tail_s", or inside longer than "inner_s"; and the silences that are seen, all together (head, tail and inside), longer than "total_s". The
  limits that are given are the ones that are looked at; with none of the four, 0.05, 0.25 and 0.5 s for the three places and no total.
  A sound that is silent all through is marked once. Silences shorter than "min_s" are not seen (neither alone nor in the total); without
  it, shorter than the smallest limit, or than 100 ms if that is less (a rule with only a total sees from 100 ms).
- sound-edges: the start or the end of the sound has a peak above a level: a sound that starts or stops with no fade, which is heard as a
  click. The window is "ms" (1) milliseconds, or "samples" samples (down to the first or the last one), or "percent" of the duration; at most
  one of the three, and the same window at both ends. The level is "level_db" (-30), for either end unless "start_level_db" or
  "end_level_db" says another; "only": "start" or "end" looks at that end alone. A sound meant to begin on its attack is not for this
  check: a rule turns it on for the sounds that must fade.
- sound-attack: the first sample whose level reaches half of the reference peak (-6 dB) comes later than "most_ms" (50) milliseconds from the
  start of the sound or, if "onset_db" is given, from its onset (the first sample over that level; a sound that never rises over it is
  marked). The reference peak is the peak of the sound, or, with "peak_window_ms" (which needs "onset_db"), the peak within that many milliseconds of where the
  count starts, so that a second, louder hit long after the first does not make the first one a slow attack.
- sound-format: what the header of the file says (it is not decoded) is not what the rule asks: "container" (a libsndfile name such as WAV, FLAC, OGG; WAVEX and RF64 are WAV), "sample_rate"
  (Hz), "channels", "bit_depth" (8, 16, 24, 32 or 64; a compressed file has none) and "encoding" ("pcm" or "float"). At least one is given;
  those that are not given are not looked at. A file with more than two channels, which the other checks do not read, is still looked at.
- sound-dc-offset: the mean of a channel is further than "most" (0.02, of full scale) from zero.
- sound-loudness: the integrated loudness (LUFS) is further than "tolerance" (3 dB) from "target"; a sound too short for LUFS (under 0.4 s)
  is judged by its active RMS (dBFS) against "target_rms_db" or, if there is none, "target". Without a target, sound.loudness of the item (a
  number) is the target; if there is none either, it is a problem of that item.
- sound-variants: among the sounds of the request that have the same subject, one that is too like an earlier one. Each sound is first cut to
  where it is sounding (what is more than 40 dB under its peak, at the head and at the tail, is dropped), so that a copy that starts a few
  milliseconds later, or has silence or a noise floor after it, is the same sound. Then: the largest normalised correlation (within 10 ms of
  shift) is at least "most_correlation" (0.9), the distance between the third-octave spectra is at most "least_spectral_db" (2 dB: the root
  mean square of the differences of the levels of the bands, each spectrum without its own mean, over the bands that both have within
  "band_range_db" (40) of their strongest, so that leakage and noise far under the sound do not count), and the times of the peaks, from the
  start of the sounding part, are within "least_peak_ms" (10). The later of the two is marked, and the mark names the other.
- sound-pitch: the median fundamental (pYIN, see pitch.py) is outside the band, or the spread (10th to 90th percentile) is over "most_spread"
  (2) semitones. The band is "around_hz" plus or minus "semitones" (1), or "between_hz": [low, high]; exactly one of them. The pitch is looked
  for over the band of the settings (pitch_min_hz to pitch_max_hz), widened when the rule's band comes near its ends, so that a voice that
  fits the settings has the pitch "audio measure --pitch" gives it. A sound with no steady pitch is marked: a rule that asks for a pitch says
  that there should be one.
- sound-loop-seam: for sounds with sound.loop true, or all the sounds of the request when the rule says "every": true. The jump between the
  last and the first sample (the larger of the channels) is over "most_steps" (5) times the root mean square of the step between neighbouring
  samples of the sound, and over -60 dBFS. A sound that is not a loop is skipped.

Every file is read at most twice (once for the checks on one sound, once for the variants). The same job gives the same answer. A sound that
cannot be read is a problem of that item, in words, and the others are checked. Run as: python -m audiolab check JOB.json, which answers
{"results": [{"rule", "items": {id: [{"text", "measures": {...}}]}, "skipped"?: {id: why}, "problems"?: {id: why it could not be looked at},
"problem"?: why the request could not be run at all}]} for the job
{"sounds": {id: {"file": path, "subject"?: text, "genre"?: text, "class"?: text, "duration"?: seconds, "loudness"?: number, "loop"?: bool}},
 "requests": [{"rule", "check", "with": {...}, "items": [id, ...]}], "settings"?: {...}} (the settings of settings.py).
"""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np
from scipy import signal

from . import measures, pitch, reading, settings as settings_module
from .errors import JobError, SoundProblem
from .reading import to_db

#: The most marks that one sound gets from one request.
MOST_MARKS = 10

#: What each check uses when a rule does not say.
DEFAULTS: "dict[str, dict]" = {
    "sound-duration": {"min_s": None, "max_s": None, "tolerance": 0.1},
    "sound-true-peak": {"ceiling_dbtp": -1.0},
    "sound-clipping": {"threshold": 0.999, "most_run": None, "most_run_ms": None, "any_sign": False, "most_clipped": None},
    "sound-near-silence": {"peak_db": -60.0},
    "sound-silences": {"head_s": None, "tail_s": None, "inner_s": None, "total_s": None, "min_s": None, "threshold_db": -60.0},
    "sound-edges": {"ms": None, "samples": None, "percent": None, "level_db": -30.0, "start_level_db": None, "end_level_db": None, "only": None},
    "sound-attack": {"most_ms": 50.0, "onset_db": None, "peak_window_ms": None},
    "sound-format": {"container": None, "sample_rate": None, "channels": None, "bit_depth": None, "encoding": None},
    "sound-dc-offset": {"most": 0.02},
    "sound-loudness": {"target": None, "target_rms_db": None, "tolerance": 3.0},
    "sound-variants": {"most_correlation": 0.9, "least_spectral_db": 2.0, "least_peak_ms": 10.0, "band_range_db": 40.0},
    "sound-pitch": {"around_hz": None, "semitones": 1.0, "between_hz": None, "most_spread": 2.0},
    "sound-loop-seam": {"most_steps": 5.0, "every": False},
}

#: The run that sound-clipping looks for when a rule gives no run limit and no count; and the window of sound-edges when it gives none (milliseconds).
_CLIPPING_RUN = 3
_EDGES_MS = 1.0

#: The checks that read the header of the file and never decode it.
HEADER_ONLY = ("sound-format",)

#: The limits of silences that are looked at when a rule gives none.
_SILENCE_LIMITS = {"head_s": 0.05, "tail_s": 0.25, "inner_s": 0.5}

#: The tolerance of a duration is this fraction of it, and never less than this many seconds.
_LEAST_TOLERANCE_S = 0.02

#: The shift, in seconds, within which two variants are put on top of each other to find their correlation.
_LAG_S = 0.01

#: Silences shorter than this are not seen, if no limit asks for less.
_SILENCE_MIN_MS = 100.0

#: A jump at the joint of a loop under this (full scale is 1.0, this is -60 dBFS) is never marked, however still the rest of the sound is.
_SEAM_FLOOR = 0.001

#: Third-octave bands: nominal centres from 25 Hz up.
_BAND_CENTRES = [1000.0 * 2 ** (step / 3.0) for step in range(-16, 14)]

#: Variants are compared where they sound: what is this far under the loudest 2 ms of a sound, at its head and its tail, is left out.
_TRIM_DB = 40.0
_TRIM_BLOCK_MS = 2.0


class _Skipped(Exception):
    """This check does not apply to this sound; the message says why. It is not a problem and not a mark."""


class _Cannot(Exception):
    """This check cannot be run on this sound (it lacks what the rule leaves to it). A problem of that sound only."""


Mark = "tuple[str, dict]"


def _n(value: "float | None", digits: int = 4) -> "float | None":
    """A number as a measure of a mark: rounded, and None where it is not a finite number, which JSON cannot say."""
    if value is None or not math.isfinite(float(value)):
        return None
    return round(float(value), digits)


def _s(value: "float | None", digits: int = 3) -> str:
    return "none" if value is None else f"{value:.{digits}f}".rstrip("0").rstrip(".")


class Sound:
    """One sound of the round: what the item says of itself, and the samples, read when they are first wanted and let go when done with."""

    def __init__(self, identifier: str, entry: dict, settings: dict) -> None:
        self.id = identifier
        self.file = entry["file"]
        self.subject = entry.get("subject") if isinstance(entry.get("subject"), str) and entry.get("subject") else None
        self.genre = entry.get("genre") if isinstance(entry.get("genre"), str) else None
        self.sound_class = entry.get("class") if isinstance(entry.get("class"), str) else None
        self.duration = _number(entry.get("duration"))
        self.loudness = _number(entry.get("loudness"))
        self.loop = entry.get("loop") is True
        self.settings = settings
        self.data: "np.ndarray | None" = None
        self.rate = 0
        self.full_scale = 1.0
        self.problem: "str | None" = None
        self._memo: "dict[Any, Any]" = {}

    def load(self) -> None:
        """Reads the file once. SoundProblem, in words, if it cannot be used (the same words the second time, without reading again)."""
        if self.problem is not None:
            raise SoundProblem(self.problem)
        if self.data is None:
            try:
                self.data, self.rate, about = reading.read(self.file, self.settings)
            except SoundProblem as problem:
                self.problem = str(problem)
                raise
            self.full_scale = reading.full_scale(about["subtype"])

    def header(self) -> dict:
        """What the header of the file says, without reading the samples. SoundProblem, in words, if it cannot be used."""
        return self.memo("header", lambda: reading.header(self.file))

    def release(self) -> None:
        self.data, self._memo = None, {}

    def memo(self, key: Any, make: Callable[[], Any]) -> Any:
        """What was worked out already on these samples, so that several rules about one sound read them once."""
        if key not in self._memo:
            self._memo[key] = make()
        return self._memo[key]

    @property
    def x(self) -> np.ndarray:
        assert self.data is not None
        return self.data

    def mono(self) -> np.ndarray:
        return self.memo("mono", lambda: self.x.mean(axis=1))

    def level(self) -> np.ndarray:
        """The level of each sample: the loudest channel, absolute."""
        return self.memo("level", lambda: np.max(np.abs(self.x), axis=1))


def _number(value: Any) -> "float | None":
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


# The checks on one sound. Each returns [(text, measures)], and raises _Skipped or _Cannot.


def _duration(sound: Sound, p: dict) -> "list[Mark]":
    length = len(sound.x) / sound.rate
    low, high = p["min_s"], p["max_s"]
    shown = {"duration_s": _n(length, 6)}
    if low is None and high is None:
        if sound.duration is None:
            raise _Cannot("the rule gives no min_s or max_s and the item says no duration, so there is nothing to compare the duration with")
        allowed = max(p["tolerance"] * sound.duration, _LEAST_TOLERANCE_S)
        shown.update(expected_s=_n(sound.duration, 6), tolerance_s=_n(allowed, 6))
        if abs(length - sound.duration) > allowed:
            return [(f"lasts {_s(length)} s, and the item says {_s(sound.duration)} s (tolerance {_s(allowed)} s)", shown)]
        return []
    marks = []
    if low is not None and length < low:
        marks.append((f"lasts {_s(length)} s, under the minimum of {_s(low)} s", {**shown, "min_s": low}))
    if high is not None and length > high:
        marks.append((f"lasts {_s(length)} s, over the maximum of {_s(high)} s", {**shown, "max_s": high}))
    return marks


def _true_peak(sound: Sound, p: dict) -> "list[Mark]":
    peak = to_db(sound.memo("true_peak", lambda: measures.true_peak(sound.x)))
    if peak is not None and peak > p["ceiling_dbtp"]:
        return [(f"true peak {_s(peak, 2)} dBTP, over the ceiling of {_s(p['ceiling_dbtp'], 2)} dBTP", {"true_peak_dbtp": peak, "ceiling_dbtp": p["ceiling_dbtp"]})]
    return []


def _clipping(sound: Sound, p: dict) -> "list[Mark]":
    found = sound.memo(("clipping", p["threshold"]), lambda: measures.clipping(sound.x, sound.rate, {"clip_threshold": p["threshold"]}, sound.full_scale))
    by_time = p["most_run_ms"] is not None
    by_samples = p["most_run"] is not None
    by_count = p["most_clipped"] is not None
    marks = []
    if by_time or by_samples or not by_count:  # a rule that gives only a count looks at no run: the runs of the default are for the rule that says nothing
        most_run = p["most_run"] if by_samples else _CLIPPING_RUN
        kind = "any_sign_" if p["any_sign"] else ""
        run_samples, run_ms = found[f"longest_run_{kind}samples"], found[f"longest_run_{kind}ms"]
        if run_ms > p["most_run_ms"] if by_time else run_samples > most_run:
            limit = f"{_s(p['most_run_ms'])} ms" if by_time else f"{most_run} samples"
            shown = {"longest_run_samples": run_samples, "longest_run_ms": run_ms, "clipped_samples": found["clipped_samples"], "threshold": p["threshold"], "any_sign": p["any_sign"]}
            shown["most_run_ms" if by_time else "most_run"] = p["most_run_ms"] if by_time else most_run
            sign = "" if p["any_sign"] else " (of one sign)"
            marks.append((f"{run_samples} samples in a row{sign} at or beyond {_s(p['threshold'])} of full scale ({_s(run_ms)} ms; more than {limit} is clipping)", shown))
    if by_count and found["clipped_per_channel"] > p["most_clipped"]:
        shown = {"clipped_samples": found["clipped_samples"], "clipped_per_channel": found["clipped_per_channel"], "most_clipped": p["most_clipped"], "threshold": p["threshold"]}
        marks.append((f"{_s(found['clipped_per_channel'])} samples at or beyond {_s(p['threshold'])} of full scale, in a row or not, more than the {p['most_clipped']} that are allowed (the mean of the channels)", shown))
    return marks


def _near_silence(sound: Sound, p: dict) -> "list[Mark]":
    peak = to_db(measures.sample_peak(sound.x))
    if peak is None:
        return [("digital silence: every sample is zero", {"sample_peak_dbfs": None, "peak_db": p["peak_db"]})]
    if peak < p["peak_db"]:
        return [(f"nearly silent: the loudest sample is at {_s(peak, 2)} dBFS, under {_s(p['peak_db'], 2)} dBFS", {"sample_peak_dbfs": peak, "peak_db": p["peak_db"]})]
    return []


def _silences(sound: Sound, p: dict) -> "list[Mark]":
    limits = {name: p[name] for name in _SILENCE_LIMITS if p[name] is not None}
    if not limits and p["total_s"] is None:
        limits = dict(_SILENCE_LIMITS)
    if p["min_s"] is not None:
        smallest_ms = max(1.0, 1000.0 * p["min_s"])
    else:
        smallest_ms = max(1.0, min(_SILENCE_MIN_MS, 1000.0 * min(limits.values()))) if limits else _SILENCE_MIN_MS
    found = sound.memo(("silences", p["threshold_db"], smallest_ms), lambda: measures.silences(sound.x, sound.rate, {"silence_threshold_db": p["threshold_db"], "silence_min_ms": smallest_ms}))
    if found["all_silent"]:
        return [(f"silent all through, under {_s(p['threshold_db'], 1)} dBFS", {"all_silent": True, "threshold_db": p["threshold_db"], "duration_s": _n(len(sound.x) / sound.rate, 6)})]
    marks = []
    for name, where in (("head_s", "head"), ("tail_s", "tail")):
        if name in limits and found[name] > limits[name]:
            marks.append((f"a silence of {_s(found[name])} s at the {where}, longer than {_s(limits[name])} s", {f"{where}_silence_s": found[name], name: limits[name], "threshold_db": p["threshold_db"]}))
    if "inner_s" in limits:
        longer = [one for one in found["inner"] if one["length_s"] > limits["inner_s"]]
        if longer:
            worst = max(longer, key=lambda one: one["length_s"])
            more = f" (and {len(longer) - 1} more)" if len(longer) > 1 else ""
            marks.append(
                (
                    f"a silence of {_s(worst['length_s'])} s inside, from {_s(worst['start_s'])} s, longer than {_s(limits['inner_s'])} s{more}",
                    {"inner_silence_s": worst["length_s"], "inner_silence_at_s": worst["start_s"], "inner_silences_over": len(longer), "inner_s": limits["inner_s"], "threshold_db": p["threshold_db"]},
                )
            )
    if p["total_s"] is not None:
        parts = [length for length in (found["head_s"], found["tail_s"]) if length > 0] + [one["length_s"] for one in found["inner"]]
        total = round(sum(parts), 6)
        if total > p["total_s"]:
            marks.append(
                (
                    f"the silences add up to {_s(total)} s ({len(parts)} of them, at least {_s(smallest_ms / 1000.0)} s each), more than {_s(p['total_s'])} s",
                    {"total_silence_s": total, "silences": len(parts), "total_s": p["total_s"], "min_s": _n(smallest_ms / 1000.0, 6), "threshold_db": p["threshold_db"]},
                )
            )
    return marks


def _edge_window(p: dict, length: int, rate: int) -> "tuple[int, str, dict]":
    """The number of samples of the window of sound-edges at each end, how to say it, and what it adds to the measures of a mark."""
    if p["samples"] is not None:
        count, said, shown = p["samples"], f"{p['samples']} sample{'' if p['samples'] == 1 else 's'}", {"samples": p["samples"]}
    elif p["percent"] is not None:
        count = int(length * p["percent"] / 100.0)  # whole samples, rounded down
        said, shown = f"{_s(p['percent'])}% of the duration ({max(1, count)} sample{'' if max(1, count) == 1 else 's'})", {"percent": p["percent"]}
    else:
        milliseconds = p["ms"] if p["ms"] is not None else _EDGES_MS
        count, said, shown = int(round(milliseconds * rate / 1000.0)), f"{_s(milliseconds)} ms", {"ms": milliseconds}
    used = min(length, max(1, count))
    if used < count:  # the window asked for is longer than the sound: say the window that was looked at
        said = f"the whole sound ({used} sample{'' if used == 1 else 's'})"
    return used, said, shown


def _edges(sound: Sound, p: dict) -> "list[Mark]":
    level = sound.level()
    count, said, extra = _edge_window(p, len(level), sound.rate)
    marks = []
    for where, part in (("start", level[:count]), ("end", level[-count:])):
        if p["only"] not in (None, where):
            continue
        limit = p[f"{where}_level_db"] if p[f"{where}_level_db"] is not None else p["level_db"]
        peak = float(part.max())
        if peak > 10 ** (limit / 20.0):
            marks.append(
                (
                    f"a peak of {_s(to_db(peak), 1)} dBFS within {said} of the {where} of the sound, over {_s(limit, 1)} dBFS (a click)",
                    {f"{where}_peak_dbfs": to_db(peak), **extra, "window_samples": count, "level_db": limit},
                )
            )
    return marks


def _attack(sound: Sound, p: dict) -> "list[Mark]":
    level = sound.level()
    peak = float(level.max())
    if peak <= 0:
        raise _Skipped("the sound is silent, so it has no attack")
    start = 0
    if p["onset_db"] is not None:
        over = np.flatnonzero(level > 10 ** (p["onset_db"] / 20.0))
        if over.size == 0:
            return [(f"never rises over the onset level of {_s(p['onset_db'], 1)} dBFS (its peak is {_s(to_db(peak), 1)} dBFS), so it has no attack to count from", {"sample_peak_dbfs": to_db(peak), "onset_db": p["onset_db"]})]
        start = int(over[0])
    reference = peak
    if p["peak_window_ms"] is not None:
        reference = float(level[start : start + max(1, int(round(p["peak_window_ms"] * sound.rate / 1000.0)))].max())
    first = start + int(np.argmax(level[start:] >= 0.5 * reference))
    milliseconds = (first - start) * 1000.0 / sound.rate
    if milliseconds > p["most_ms"]:
        shown = {"attack_ms": _n(milliseconds, 3), "most_ms": p["most_ms"], "sample_peak_dbfs": to_db(peak)}
        if p["onset_db"] is not None:
            shown.update(onset_db=p["onset_db"], onset_ms=_n(start * 1000.0 / sound.rate, 3))
        if p["peak_window_ms"] is not None:
            shown.update(peak_window_ms=p["peak_window_ms"], reference_peak_dbfs=to_db(reference))
        origin = "the start" if p["onset_db"] is None else f"the onset (over {_s(p['onset_db'], 1)} dBFS, at {_s(start * 1000.0 / sound.rate, 1)} ms)"
        return [(f"takes {_s(milliseconds, 1)} ms from {origin} to reach half of its peak, more than {_s(p['most_ms'], 1)} ms", shown)]
    return []


def _dc_offset(sound: Sound, p: dict) -> "list[Mark]":
    found = measures.dc_offset(sound.x)
    if abs(found["offset"]) > p["most"]:
        return [(f"a mean of {_s(found['offset'], 4)} (of full scale), further from zero than {_s(p['most'], 4)}", {"dc_offset": found["offset"], "most": p["most"]})]
    return []


def _loudness(sound: Sound, p: dict) -> "list[Mark]":
    lufs, _ = sound.memo("lufs", lambda: measures.integrated_loudness(sound.x, sound.rate, sound.settings))
    if lufs is not None:
        value, unit, target = lufs, "LUFS", p["target"]
    else:
        value, unit, target = sound.memo("rms", lambda: measures.active_rms_db(sound.x, sound.rate, sound.settings)), "dBFS active RMS", p["target_rms_db"] if p["target_rms_db"] is not None else p["target"]
    if target is None:
        target = sound.loudness
    if target is None:
        raise _Cannot("the rule gives no target and the item says no loudness, so there is nothing to compare the loudness with")
    if value is None:
        return [("no loudness can be measured: the sound is silent", {"loudness": None, "unit": unit, "target": target})]
    if abs(value - target) > p["tolerance"]:
        return [(f"loudness {_s(value, 1)} {unit}, {_s(value - target, 1)} dB from the target of {_s(target, 1)} (tolerance {_s(p['tolerance'], 1)} dB)", {"loudness": value, "unit": unit, "target": target, "tolerance_db": p["tolerance"]})]
    return []


def _container(name: str) -> str:
    """The container as sound-format compares it: libsndfile calls a WAV with the extensible header WAVEX (ffmpeg and many tools write it above 16 bits) and a WAV over 4 GB RF64; all are WAV."""
    return "WAV" if name.upper() in ("WAVEX", "RF64") else name.upper()


def _format(sound: Sound, p: dict) -> "list[Mark]":
    about = sound.header()
    differs = []
    if p["container"] is not None and _container(about["format"]) != _container(p["container"]):
        differs.append(f"the container is {about['format']}, not {p['container']}")
    if p["sample_rate"] is not None and about["sample_rate"] != p["sample_rate"]:
        differs.append(f"the sample rate is {about['sample_rate']} Hz, not {p['sample_rate']} Hz")
    if p["channels"] is not None and about["channels"] != p["channels"]:
        differs.append(f"it has {about['channels']} channel{'' if about['channels'] == 1 else 's'}, not {p['channels']}")
    if p["bit_depth"] is not None and about["bit_depth"] != p["bit_depth"]:
        differs.append(f"it has {about['bit_depth']} bits, not {p['bit_depth']}" if about["bit_depth"] else f"it has no fixed bit depth ({about['subtype']}), not {p['bit_depth']} bits")
    if p["encoding"] is not None and about["encoding"] != p["encoding"]:
        differs.append(f"its samples are {about['encoding'] or 'compressed (' + about['subtype'] + ')'}, not {p['encoding']}")
    if not differs:
        return []
    wanted = {f"wanted_{key}": p[key] for key in ("container", "sample_rate", "channels", "bit_depth", "encoding") if p[key] is not None}  # flat: the measures of a mark are plain values
    return [("the format is not the one asked for: " + "; ".join(differs), {**about, **wanted})]


def _pitch_band(p: dict) -> "tuple[float, float]":
    if p["between_hz"] is not None:
        return float(p["between_hz"][0]), float(p["between_hz"][1])
    factor = 2 ** (p["semitones"] / 12.0)
    return p["around_hz"] / factor, p["around_hz"] * factor


def _pitch(sound: Sound, p: dict) -> "list[Mark]":
    low, high = _pitch_band(p)
    lowest = max(20.0, min(sound.settings["pitch_min_hz"], low * 0.7))
    highest = min(5000.0, max(sound.settings["pitch_max_hz"], high * 1.3))
    found = sound.memo(("pitch", lowest, highest), lambda: pitch.fundamental(sound.mono(), sound.rate, {**sound.settings, "pitch_min_hz": lowest, "pitch_max_hz": highest}))
    if found["f0_median_hz"] is None:
        return [(f"no steady pitch found (voiced in {_s(found['voiced_fraction'] or 0.0, 2)} of its active frames)", {"voiced_fraction": found["voiced_fraction"], "band_low_hz": _n(low, 2), "band_high_hz": _n(high, 2)})]
    median, p10, p90 = found["f0_median_hz"], found["f0_p10_hz"], found["f0_p90_hz"]
    spread = 12.0 * math.log2(p90 / p10) if p10 > 0 else 0.0
    shown = {"f0_median_hz": median, "f0_p10_hz": p10, "f0_p90_hz": p90, "spread_semitones": _n(spread, 3), "voiced_fraction": found["voiced_fraction"], "band_low_hz": _n(low, 2), "band_high_hz": _n(high, 2)}
    marks = []
    if not low <= median <= high:
        away = 12.0 * math.log2(median / (low if median < low else high))
        marks.append((f"the pitch is {_s(median, 1)} Hz, {_s(abs(away), 2)} semitones {'under' if median < low else 'over'} the band of {_s(low, 1)} to {_s(high, 1)} Hz", shown))
    if spread > p["most_spread"]:
        marks.append((f"the pitch wanders over {_s(spread, 2)} semitones ({_s(p10, 1)} to {_s(p90, 1)} Hz), more than {_s(p['most_spread'], 2)}", {**shown, "most_spread": p["most_spread"]}))
    return marks


def _loop_seam(sound: Sound, p: dict) -> "list[Mark]":
    if not (sound.loop or p["every"]):
        raise _Skipped("the item is not a loop")
    x = sound.x
    if len(x) < 2:
        raise _Skipped("the sound has one sample: there is no joint")
    jump = float(np.max(np.abs(x[0] - x[-1])))
    step = float(np.sqrt(np.mean(np.diff(x, axis=0) ** 2)))
    steps = jump / max(step, 1e-9)
    if jump > _SEAM_FLOOR and steps > p["most_steps"]:
        return [(f"a jump of {_s(jump, 4)} (of full scale) at the joint of the loop, {_s(steps, 1)} times the usual step between samples ({_s(step, 4)}); more than {_s(p['most_steps'], 1)} is audible as a click", {"jump": _n(jump, 6), "typical_step": _n(step, 6), "steps": _n(steps, 2), "most_steps": p["most_steps"]})]
    return []


SINGLE: "dict[str, Callable[[Sound, dict], list]]" = {
    "sound-duration": _duration,
    "sound-true-peak": _true_peak,
    "sound-clipping": _clipping,
    "sound-near-silence": _near_silence,
    "sound-silences": _silences,
    "sound-edges": _edges,
    "sound-attack": _attack,
    "sound-dc-offset": _dc_offset,
    "sound-loudness": _loudness,
    "sound-pitch": _pitch,
    "sound-loop-seam": _loop_seam,
    "sound-format": _format,
}

#: The checks that look at the sounds of one subject together.
GROUPED = ("sound-variants",)

CHECKS = (*SINGLE, *GROUPED)


# Variants


def _same_rate(x: np.ndarray, rate: int, wanted: int) -> np.ndarray:
    """The samples brought to another sample rate, so that two sounds can be compared sample by sample."""
    if rate == wanted:
        return x
    divisor = math.gcd(rate, wanted)
    return signal.resample_poly(x, wanted // divisor, rate // divisor)


def _band_levels(mono: np.ndarray, rate: int) -> np.ndarray:
    """The level, in dB, of each third-octave band under the Nyquist frequency (NaN where the sound is too short to have a bin in it), each as the power the band holds."""
    size = int(min(len(mono), 4096))  # a window that is not longer than most sounds' bodies, so that where a transient falls does not change the bands
    freqs, power = signal.welch(mono, fs=rate, nperseg=size, noverlap=size // 2 if size > 1 else 0)
    step = freqs[1] - freqs[0] if len(freqs) > 1 else rate
    levels = np.full(len(_BAND_CENTRES), np.nan)
    for place, centre in enumerate(_BAND_CENTRES):
        low, high = centre / 2 ** (1 / 6), centre * 2 ** (1 / 6)
        if high > 0.45 * rate:
            continue
        inside = (freqs >= low) & (freqs < high)
        if inside.any():
            levels[place] = 10.0 * math.log10(max(float(power[inside].sum() * step), 1e-30))
    return levels


def spectral_distance_db(a: np.ndarray, b: np.ndarray, rate: int, range_db: float = 40.0) -> "float | None":
    """The distance between the third-octave spectra of two sounds at one rate, in dB: the root mean square of the differences between the levels of the bands that both have, after each has lost its own mean (so that loudness does not count).

    Only the bands that are within range_db of the strongest band of their own sound count, in both: what is further under is leakage of the analysis and noise, and
    says nothing of the sound. None if they have no band in common.
    """
    one, two = _band_levels(a, rate), _band_levels(b, rate)
    both = np.isfinite(one) & np.isfinite(two)
    if not both.any():
        return None
    both &= (one >= np.nanmax(one) - range_db) & (two >= np.nanmax(two) - range_db)
    if not both.any():
        return None
    one, two = one[both], two[both]
    return float(np.sqrt(np.mean(((one - one.mean()) - (two - two.mean())) ** 2)))


def sounding(x: np.ndarray, rate: int) -> np.ndarray:
    """The part of a sound where it sounds: without the head and the tail that are more than 40 dB under its loudest 2 ms (silence, or a noise floor). A silent sound is returned as it is."""
    size = max(1, int(round(_TRIM_BLOCK_MS * rate / 1000.0)))
    count = len(x) // size
    if count == 0:
        return x
    power = (x[: count * size].reshape(count, size) ** 2).mean(axis=1)
    loudest = float(power.max())
    if loudest <= 0:
        return x
    live = np.flatnonzero(power >= loudest * 10 ** (-_TRIM_DB / 10.0))
    return x[int(live[0]) * size : (int(live[-1]) + 1) * size]


def correlation(a: np.ndarray, b: np.ndarray, rate: int) -> float:
    """The largest absolute normalised cross-correlation of two sounds at shifts of up to 10 ms. 0 if either is silent."""
    energy = math.sqrt(float(np.sum(a * a)) * float(np.sum(b * b)))
    if energy <= 0:
        return 0.0
    lag = max(1, int(_LAG_S * rate))
    full = signal.fftconvolve(a, b[::-1], mode="full")
    middle = len(b) - 1
    window = full[max(0, middle - lag) : middle + lag + 1]
    return min(1.0, float(np.max(np.abs(window))) / energy)


def _alike(first: Sound, second: Sound, p: dict) -> "tuple[bool, dict]":
    """Whether the second is too like the first, and the three numbers that say it."""
    rate = first.rate
    a = sounding(first.mono(), rate)
    b = sounding(_same_rate(second.mono(), second.rate, rate), rate)
    cor = correlation(a, b, rate)
    spectral = spectral_distance_db(a, b, rate, p["band_range_db"])
    peaks = abs(int(np.argmax(np.abs(a))) - int(np.argmax(np.abs(b)))) * 1000.0 / rate
    shown = {"other": first.id, "correlation": _n(cor, 4), "spectral_distance_db": _n(spectral, 3), "peak_difference_ms": _n(peaks, 3), "most_correlation": p["most_correlation"], "least_spectral_db": p["least_spectral_db"], "least_peak_ms": p["least_peak_ms"]}
    alike = cor >= p["most_correlation"] and spectral is not None and spectral <= p["least_spectral_db"] and peaks <= p["least_peak_ms"]
    return alike, shown


def _variants(group: "list[Sound]", p: dict) -> "dict[str, list[Mark]]":
    """The marks of the sounds of one subject: each one that is too like an earlier one of the group."""
    marks: "dict[str, list[Mark]]" = {}
    for place, second in enumerate(group):
        for first in group[:place]:
            alike, shown = _alike(first, second, p)
            if alike:
                marks.setdefault(second.id, []).append(
                    (f"too like {first.id}: correlation {_s(shown['correlation'], 2)}, spectrum {_s(shown['spectral_distance_db'], 1)} dB apart, peaks {_s(shown['peak_difference_ms'], 1)} ms apart", shown)
                )
    return marks


# Running


def _parameters(request: dict) -> dict:
    """What a request gives, over the defaults of its check. JobError, in words, for what it cannot be run with."""
    name = request.get("check")
    if name not in DEFAULTS:
        raise JobError(f'"{name}" is not a check of KeepCool on sounds (they are {", ".join(DEFAULTS)})')
    given = request.get("with") or {}
    if not isinstance(given, dict):
        raise JobError(f'{name}: "with" must be an object')
    unknown = [key for key in given if key not in DEFAULTS[name]]
    if unknown:
        raise JobError(f'{name}: "{unknown[0]}" is not a parameter of it (they are {", ".join(DEFAULTS[name])})')
    chosen = {**DEFAULTS[name], **given}
    if name == "sound-pitch" and (chosen["around_hz"] is None) == (chosen["between_hz"] is None):
        raise JobError("sound-pitch: exactly one of around_hz and between_hz is needed")
    if name == "sound-edges" and sum(chosen[key] is not None for key in ("ms", "samples", "percent")) > 1:
        raise JobError('sound-edges: at most one of "ms", "samples" and "percent" is allowed')
    if name == "sound-edges" and chosen["only"] not in (None, "start", "end"):
        raise JobError('sound-edges: "only" is "start" or "end"')
    if name == "sound-attack" and chosen["peak_window_ms"] is not None and chosen["onset_db"] is None:
        raise JobError('sound-attack: "peak_window_ms" needs "onset_db": without an onset the window is counted from the first sample of the file, where there may be only silence')
    if name == "sound-format" and all(chosen[key] is None for key in DEFAULTS[name]):
        raise JobError(f"sound-format: at least one of {', '.join(DEFAULTS[name])} is needed")
    return chosen


def _show(marks: "list[Mark]") -> "list[dict]":
    shown = [{"text": text, "measures": values} for text, values in marks[:MOST_MARKS]]
    if len(marks) > MOST_MARKS:
        shown.append({"text": f"and {len(marks) - MOST_MARKS} more marks that are not told here"})
    return shown


def run(job: dict) -> dict:
    """Runs every request of a job. A request that cannot be run says why, a sound that cannot be read says why, and the others go on."""
    if not isinstance(job.get("sounds"), dict) or not isinstance(job.get("requests"), list):
        raise JobError('a check job needs "sounds" (an object of id to {"file", ...}) and "requests" (a list)')
    chosen = settings_module.resolve(job.get("settings"))
    sounds = {identifier: Sound(identifier, entry, chosen) for identifier, entry in job["sounds"].items()}
    results: "list[dict]" = [{"rule": request["rule"], "items": {}, "skipped": {}} for request in job["requests"]]
    prepared: "list[dict | None]" = []
    for request, result in zip(job["requests"], results):
        try:
            prepared.append(_parameters(request))
        except JobError as error:
            prepared.append(None)
            result["problem"] = str(error)

    def told(result: dict, identifier: str, why: str) -> None:
        result.setdefault("problems", {})[identifier] = why

    wanted = list(dict.fromkeys(item for request in job["requests"] for item in request["items"] if item in sounds))
    for identifier in wanted:
        sound = sounds[identifier]
        for request, result, parameters in zip(job["requests"], results, prepared):
            if parameters is None or identifier not in request["items"] or request["check"] in GROUPED:
                continue
            try:
                if request["check"] not in HEADER_ONLY:
                    sound.load()
                marks = SINGLE[request["check"]](sound, parameters)
            except SoundProblem as problem:
                told(result, identifier, str(problem))
                continue
            except _Skipped as why:
                result["skipped"][identifier] = str(why)
                continue
            except _Cannot as error:
                told(result, identifier, str(error))
                continue
            except Exception as error:  # a surprise (memory, a library) in one sound is told as its problem: the other sounds and checks are not lost to it
                told(result, identifier, f"unexpected {type(error).__name__}: {error}")
                continue
            if marks:
                result["items"][identifier] = _show(marks)
        sound.release()
    for request, result, parameters in zip(job["requests"], results, prepared):
        if parameters is None or request["check"] not in GROUPED:
            continue
        groups: "dict[str, list[Sound]]" = {}
        for identifier in request["items"]:
            if identifier in sounds and sounds[identifier].subject:
                groups.setdefault(sounds[identifier].subject, []).append(sounds[identifier])
        for group in groups.values():
            if len(group) < 2:
                continue
            readable = []
            for sound in group:
                try:
                    sound.load()
                    readable.append(sound)
                except SoundProblem as problem:
                    told(result, sound.id, str(problem))
                except Exception as error:
                    told(result, sound.id, f"unexpected {type(error).__name__}: {error}")
            try:
                for identifier, marks in _variants(readable, parameters).items():
                    result["items"][identifier] = _show(marks)
            except Exception as error:
                for sound in readable:
                    told(result, sound.id, f"unexpected {type(error).__name__}: {error}")
            for sound in group:
                sound.release()
    return {"results": results}
