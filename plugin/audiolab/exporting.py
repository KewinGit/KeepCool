"""Exported sounds: a sound read, brought to the channels, the sample rate and the loudness asked for, and written in the format asked for.

This is the work of the export of approved sounds (keepcool/soundexport.py): all the sounds of an export are done in one run, into a folder that the
caller made, and the caller decides what to do with the files. Nothing here is written anywhere else, and no original is opened for writing.

What it guarantees:

- The sound is changed in four ways only, each asked for, and in this order: channels (mono by averaging the channels, stereo from mono by copying
  the channel), sample rate (scipy.signal.resample_poly, which has no random part), one gain, and the encoding. There is no limiter, no compression,
  no filter and no normalisation of the peaks. A sound that no change is asked for is only re-encoded.
- The gain is the one that brings the sound to target_lufs (its active RMS in dBFS, if it is too short for LUFS: see listening.level()), and it is
  never so much that the true peak goes over the ceiling. If the ceiling stops it, the sound is stopped short of the target, "limited" says so, and the
  level that was reached is told. A sound that is louder than the target is brought down to it.
- The level and the true peak are measured on the file as written and read back, because a lossy encoder moves both a little. If the true peak went
  over the ceiling the gain is lowered and the file written again (up to four more times); if the level is off by more than 0.1 dB and the ceiling
  allows it, the gain is corrected once. What is told of a sound is what the file has.
- The same sound and the same options give the same bytes on one machine and one build of libsndfile, in any process. For Ogg that takes more than
  the encoder: libsndfile picks a random serial number for the stream, so the serial number of every page is replaced by one that comes from the
  bytes of the sound and the options, and the CRC of each page is worked out again (oggpages.py).
- Samples that would go past full scale (a sound that is brought to another sample rate may) are cut at full scale, and the note says how many.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np
import soundfile
from scipy import signal

from . import listening, measures, oggpages, reading
from .errors import JobError, SoundProblem
from .reading import to_db

FORMATS = {"ogg": ("OGG", "VORBIS"), "mp3": ("MP3", "MPEG_LAYER_III"), "wav": ("WAV", None)}
EXTENSIONS = {"ogg": "ogg", "mp3": "mp3", "wav": "wav"}
VORBIS_QUALITY = 0.5  # soundfile's scale: 0 is the smallest and 1 the best. 0.5 is about 160 kbit/s for stereo
BLOCK_FRAMES = 65536  # frames handed to the encoder at a time
WRITES = 5  # how many times a sound is written at most: once, and again for the ceiling and for the level
CLOSE_DB = listening.CLOSE_DB
_ROOM_DB = 0.02  # taken off over what the encoder overshot, so that the next try does not land on the ceiling again


def options_of(given: object) -> dict:
    """The options of a job, checked: format, bits (of a WAV), channels (1, 2 or None), rate (or None), target_lufs (or None) and true_peak_ceiling_db."""
    if not isinstance(given, dict):
        raise JobError('an export job needs "options", an object')
    unknown = [name for name in given if name not in ("format", "bits", "channels", "rate", "target_lufs", "true_peak_ceiling_db")]
    if unknown:
        raise JobError(f'"{unknown[0]}" is not an option of the export')
    kind = given.get("format")
    if kind not in FORMATS:
        raise JobError(f'"format" must be one of {", ".join(FORMATS)}, found {kind!r}')
    bits = given.get("bits", 16)
    if bits not in (16, 24) or type(bits) is not int:
        raise JobError(f'"bits" must be 16 or 24, found {bits!r}')
    channels = given.get("channels")
    if channels not in (None, 1, 2) or type(channels) is bool:
        raise JobError(f'"channels" must be 1, 2 or null, found {channels!r}')
    rate = given.get("rate")
    if rate is not None and (type(rate) is not int or not 8000 <= rate <= 192000):
        raise JobError(f'"rate" must be a whole number from 8000 to 192000 or null, found {rate!r}')
    target = given.get("target_lufs")
    ceiling = given.get("true_peak_ceiling_db", -1.0)
    for name, value in (("target_lufs", target), ("true_peak_ceiling_db", ceiling)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not -70 <= value <= 0):
            raise JobError(f'"{name}" must be a number from -70 to 0, found {value!r}')
    if kind == "mp3" and not listening.mp3_writable():
        raise JobError("this libsndfile cannot write MP3: ask for ogg or wav")
    if kind == "ogg" and not soundfile.check_format("OGG", "VORBIS"):
        raise JobError("this libsndfile cannot write OGG Vorbis: ask for mp3 or wav")
    return {"format": kind, "bits": bits, "channels": channels, "rate": rate, "target_lufs": None if target is None else float(target), "true_peak_ceiling_db": float(ceiling)}


def _channels(data: np.ndarray, wanted: "int | None") -> np.ndarray:
    """Mono is the average of the channels, stereo from mono is the channel twice; a sound that has the channels asked for is not touched."""
    if wanted is None or data.shape[1] == wanted:
        return data
    if wanted == 1:
        return data.mean(axis=1, keepdims=True)
    return np.repeat(data, 2, axis=1)


def _resampled(data: np.ndarray, rate: int, wanted: int) -> np.ndarray:
    divisor = math.gcd(rate, wanted)
    return signal.resample_poly(data, wanted // divisor, rate // divisor, axis=0)


def _write(path: Path, data: np.ndarray, rate: int, options: dict, seed: bytes) -> int:
    """Writes the samples as the options say. Samples past full scale are cut; how many were is the answer."""
    kind = options["format"]
    cut = int(np.count_nonzero(np.abs(data) > 1.0))
    data = np.clip(data, -1.0, 1.0) if cut else data
    container, subtype = FORMATS[kind]
    if kind == "wav":
        subtype = "PCM_24" if options["bits"] == 24 else "PCM_16"
    extra: dict = {}
    if kind == "mp3":
        extra = {"compression_level": listening.MP3_COMPRESSION, "bitrate_mode": "CONSTANT"}
    elif kind == "ogg":
        extra = {"compression_level": VORBIS_QUALITY}
    with soundfile.SoundFile(str(path), "w", rate, data.shape[1], format=container, subtype=subtype, **extra) as file:
        # In blocks: libsndfile's Vorbis encoder overflows the stack when it is handed more than about half a million frames in one call.
        for start in range(0, len(data), BLOCK_FRAMES):
            file.write(data[start : start + BLOCK_FRAMES])
    if kind == "ogg":
        try:
            path.write_bytes(oggpages.rewrite_serials(path.read_bytes(), oggpages.serial_from(seed, json.dumps(options, sort_keys=True).encode("utf-8"))))
        except ValueError as error:
            raise SoundProblem(f"the encoder did not write an Ogg file: {error}") from None
    return cut


def export_one(entry: dict, folder: Path, options: dict, settings: dict) -> dict:
    """One sound, made and measured as written. Raises SoundProblem if it cannot be used or cannot be kept under the ceiling."""
    data, rate, _ = reading.read(entry["file"], settings)
    seed = hashlib.sha256(Path(entry["file"]).read_bytes()).digest()
    notes: "list[str]" = []
    data = _channels(data, options["channels"])
    wanted = options["rate"] or rate
    if options["format"] == "mp3" and wanted not in listening.MP3_RATES:
        notes.append(f"MP3 has no place for {wanted} Hz: the sound is at {listening.MP3_FALLBACK_RATE} Hz")
        wanted = listening.MP3_FALLBACK_RATE
    if wanted != rate:
        data, rate = _resampled(data, rate, wanted), wanted
    if not np.all(np.isfinite(data)):
        raise SoundProblem("the sound has values that are not numbers after the change of rate")
    target, ceiling = options["target_lufs"], options["true_peak_ceiling_db"]
    method, before, why = listening.level(data, rate, settings)
    peak = measures.true_peak(data)
    silent = before is None or peak <= 0
    path = folder / f"{entry['name']}.{EXTENSIONS[options['format']]}"
    most, gain, used, corrected, written, cut = math.inf, 0.0, 0.0, False, None, 0
    if target is not None and not silent:
        most = ceiling - 20.0 * math.log10(peak)  # the most gain that the true peak of the sound allows
        gain = min(target - before, most)
    elif target is not None:
        notes.append("the sound is silent: no gain is applied")
    for _ in range(WRITES):
        used = gain
        cut = _write(path, data * 10 ** (gain / 20.0), rate, options, seed)
        written, written_rate, _ = reading.read(path, settings)
        if target is None or silent:
            break
        over = to_db(measures.true_peak(written))
        over = (over if over is not None else -math.inf) - ceiling
        if over > 1e-9:  # the encoder overshot: less gain, and never more than this again
            most = gain = min(most, gain - over - _ROOM_DB)
            continue
        _, now, _ = listening.level(written, written_rate, settings, method)
        if now is None:
            raise SoundProblem("the sound came out silent")
        better = min(gain + target - now, most)  # the file as written is what is measured
        if not corrected and abs(better - gain) > CLOSE_DB:
            gain, corrected = better, True
            continue
        break
    else:
        raise SoundProblem(f"the sound could not be kept under the ceiling of {ceiling:g} dBFS after {WRITES} writes")
    assert written is not None
    _, reached, _ = listening.level(written, written_rate, settings, method)
    limited = target is not None and not silent and reached is not None and target - reached > CLOSE_DB * 2 and used >= most - 0.01
    if limited:
        notes.append(f"stopped short of the target: the true peak would have gone over {ceiling:g} dBFS; the sound is at {reached} instead of {target:g}")
    if method == "active-rms" and target is not None and not silent:
        notes.append(f"brought to the target by its active RMS in dBFS, because LUFS is {why}")
    if cut:
        notes.append(f"{cut} samples went past full scale and were cut")
    return {
        "out_file": str(path),
        "format": options["format"],
        "sample_rate": int(written_rate),
        "channels": int(written.shape[1]),
        "duration_s": round(written.shape[0] / written_rate, 6),
        "method": method,
        "level": reached,
        "source_level": before,
        "target": target,
        "gain_db": round(used, 3) if target is not None and not silent else 0.0,
        "limited": bool(limited),
        "true_peak_dbfs": to_db(measures.true_peak(written)),
        "notes": notes,
    }


def run(job: dict, settings: dict) -> dict:
    """Every sound of the job, into the folder "out" (which must be there): {"results": [{"name", "file", "ok", ...}]}, in order. One bad sound never stops the others."""
    out = job.get("out")
    if not isinstance(out, str) or not out or not os.path.isdir(out):
        raise JobError('an export job needs "out", a folder that is there')
    options = options_of(job.get("options"))
    names = [entry["name"] for entry in job["files"]]
    if len(set(names)) != len(names) or any(not name.replace("-", "").replace("_", "").isalnum() for name in names):
        raise JobError("the names of the sounds of an export must differ, and be letters, digits, - and _")
    folder = Path(out)
    results = []
    for entry in job["files"]:
        shown = {"name": entry["name"], "file": entry["file"]}
        try:
            results.append({**shown, "ok": True, **export_one(entry, folder, options, settings)})
        except SoundProblem as problem:
            results.append({**shown, "ok": False, "problem": str(problem)})
        except Exception as error:  # one sound's surprise is that sound's problem, not the loss of the export
            results.append({**shown, "ok": False, "problem": f"unexpected {type(error).__name__}: {error}"})
    return {"results": results}
