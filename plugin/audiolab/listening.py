"""Listening copies: sounds brought to one loudness, so that a person can judge them one after the other without reaching for the volume.

What it guarantees:

- The originals are never opened for writing. A copy goes into the folder the job names, under a name made from the name the job gives;
  one that would land on any sound of the job, on a link, on another copy of the same job, or on a file that this program did not make (the
  copies it made are listed with their hash in .keepcool-audio.json in that folder) is a problem of that item. A copy made earlier is
  replaced only if it is unchanged, and only by a copy that holds the ceiling: a copy that fails leaves what was there.
- A copy is brought to target_lufs (default -18 LUFS: loud enough to hear on a phone speaker, with room for the peaks of game sounds under
  the ceiling, and between the -23 of broadcast and the -14 to -16 of streaming). A sound too short for BS.1770 is brought to the same number
  in dBFS of active RMS, which for the middle of the spectrum is about the same thing.
- The true peak of a copy is never above true_peak_ceiling_db (default -1 dBFS, the usual margin for a lossy encoder). If reaching the
  target would need more than that, the copy stops short, says so ("limited") and says the level it reached. The ceiling is checked on the
  file as written and read back, not on the numbers before encoding, because an MP3 can overshoot a little: the gain is lowered and the file
  written again until it holds. A lossy encoder also moves the level a little, so the level is measured on the file as written and, if it is
  off by more than 0.1 dB, the gain is corrected and the file written again (up to six times).
- MP3 (constant bitrate, through soundfile) if the libsndfile that soundfile carries can write it, else 16 bit WAV. Rates that MP3 has no
  place for are brought to 48 kHz first.
- The same file and settings give the same bytes on one machine and one build of libsndfile (the same MP3 twice, in two processes, was
  checked byte for byte). A different libsndfile may encode differently, and then the bytes differ and the sound is the same.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path

import numpy as np
import soundfile
from scipy import signal

from . import measures, reading
from .errors import JobError, SoundProblem
from .reading import to_db

MP3_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
MP3_FALLBACK_RATE = 48000
MP3_COMPRESSION = 0.5  # soundfile's scale: 0 is the biggest and best, 1 the smallest. 0.5 is about 128 kbit/s a channel
MANIFEST = ".keepcool-audio.json"  # in the folder of the copies: the copies this program made, with the SHA-256 of each, so that it never replaces a file that is not its own
TRIES = 6  # how many times a copy is written again with less gain, if the encoder overshot the ceiling
CLOSE_DB = 0.1  # a copy within this many dB of the target is left as it is; the gain is not chased any closer
_ROOM_DB = 0.02  # taken off over what the encoder overshot, so that the next try does not land on the ceiling again


def mp3_writable() -> bool:
    """Whether the libsndfile of soundfile can write MP3."""
    return bool(soundfile.check_format("MP3", "MPEG_LAYER_III"))


def level(data: np.ndarray, rate: int, settings: dict, method: "str | None" = None) -> "tuple[str, float | None, str | None]":
    """What a sound is brought to the target by: (method, number, why not LUFS).

    The method is "lufs" (the number is LUFS) or "active-rms" (dBFS) when LUFS is not defined for the sound: too short for a BS.1770 block, or
    silent for its gates; the third item says which. With method given, that method is used and no other, so that a copy is measured the way its
    original was. The number is None for silence.
    """
    why = None
    if method != "active-rms":
        lufs, why = measures.integrated_loudness(data, rate, settings)
        if lufs is not None:
            return "lufs", lufs, None
    return "active-rms", measures.active_rms_db(data, rate, settings), why


def _file_stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("._") or "sound"


def _for_mp3(data: np.ndarray, rate: int) -> "tuple[np.ndarray, int]":
    """The samples at a rate that MP3 has, resampled to 48 kHz if it is not one."""
    if rate in MP3_RATES:
        return data, rate
    divisor = math.gcd(MP3_FALLBACK_RATE, rate)
    return signal.resample_poly(data, MP3_FALLBACK_RATE // divisor, rate // divisor, axis=0), MP3_FALLBACK_RATE


def _write(path: Path, data: np.ndarray, rate: int, kind: str) -> None:
    """Writes the samples to a file of the kind ("mp3" or "wav") at path."""
    if kind == "mp3":
        data, rate = _for_mp3(data, rate)
        file = soundfile.SoundFile(str(path), "w", rate, data.shape[1], format="MP3", subtype="MPEG_LAYER_III", compression_level=MP3_COMPRESSION, bitrate_mode="CONSTANT")
    else:
        file = soundfile.SoundFile(str(path), "w", rate, data.shape[1], format="WAV", subtype="PCM_16")
    with file:
        file.write(data)


def _db(value: float) -> float:
    return 20.0 * math.log10(value) if value > 0 else -math.inf


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(folder: Path) -> "dict[str, str]":
    """The copies this program made in the folder, by name, with the SHA-256 of what it wrote. Anything unreadable says nothing was made."""
    try:
        found = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        files = found["files"]
        return {str(name): str(digest) for name, digest in files.items()}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def _save_manifest(folder: Path, made: "dict[str, str]") -> None:
    temporary = folder / f".writing-{MANIFEST}"
    temporary.write_text(json.dumps({"files": made}, sort_keys=True), encoding="utf-8")
    os.replace(temporary, folder / MANIFEST)


def _target_path(folder: Path, entry: dict, kind: str, taken: "set[str]", originals: "set[Path]", made: "dict[str, str]") -> Path:
    """Where a copy goes, or a SoundProblem if nothing may be written there: not over any original of the job, not through a link, not over a
    file that this program did not make (or that somebody changed since), not over another copy of the same job."""
    path = folder / f"{_file_stem(entry['name'])}.{kind}"
    if str(path).lower() in taken:
        raise SoundProblem(f"another copy of this job is already called {path.name}: the names of the job must differ")
    if path.is_symlink():
        raise SoundProblem(f"{path.name} in the folder of the copies is a link, and nothing is written through a link")
    if path.exists():
        if path.resolve() in originals or any(_same(path, original) for original in originals):
            raise SoundProblem(f"the copy would be written over {path.name}, which is a sound of this job: name another folder for the copies")
        if made.get(path.name) != _sha256(path):
            raise SoundProblem(f"{path.name} is in the folder of the copies and was not made by this program (or was changed since): nothing is written over it")
    taken.add(str(path).lower())
    return path


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def copy_one(entry: dict, folder: Path, settings: dict, kind: str, taken: "set[str]", originals: "set[Path]", made: "dict[str, str]") -> dict:
    """One listening copy. Raises SoundProblem if the file cannot be used. See the top of this file for what is promised.

    The copy is written under a name of its own and put in place only once it holds the ceiling; if it never does, nothing is left, and a copy
    made earlier under the same name is still there.
    """
    data, rate, _ = reading.read(entry["file"], settings)
    target = _target_path(folder, entry, kind, taken, originals, made)
    temporary = target.with_name(f".writing-{target.name}")
    method, before, why = level(data, rate, settings)
    ceiling = settings["true_peak_ceiling_db"]
    notes: "list[str]" = []
    result = {"out_file": str(target), "format": kind, "method": method, "target": settings["target_lufs"], "ceiling_db": ceiling}
    peak = measures.true_peak(data)
    try:
        if before is None or peak <= 0:
            _write(temporary, data, rate, kind)
            os.replace(temporary, target)
            made[target.name] = _sha256(target)
            return {**result, "source_level": None, "gain_db": 0.0, "limited": False, "reached": {"level": None, "true_peak_dbfs": None}, "notes": ["the sound is silent: copied as it is"]}
        most = ceiling - _db(peak)  # the most gain the true peak of the original allows
        gain = min(settings["target_lufs"] - before, most)
        holds = False
        used = gain
        reached = None
        for _ in range(TRIES):
            used = gain
            _write(temporary, data * 10 ** (gain / 20.0), rate, kind)
            written, written_rate, _ = reading.read(temporary, settings)
            over = _db(measures.true_peak(written)) - ceiling
            if over > 1e-9:  # the encoder overshot: less gain, and never more than this again
                most = gain = min(most, gain - over - _ROOM_DB)
                holds = False
                continue
            holds = True
            _, reached, _ = level(written, written_rate, settings, method)  # the way the original was measured
            if reached is None:
                raise SoundProblem("the copy came out silent")
            better = min(gain + settings["target_lufs"] - reached, most)  # the file as written is what is measured: a lossy encoder moves the level a little
            if abs(better - gain) <= CLOSE_DB:
                break
            gain = better
        if not holds:
            raise SoundProblem(f"the copy could not be kept under the ceiling of {ceiling:g} dBFS after {TRIES} tries")
        final_peak = measures.true_peak(written)
        os.replace(temporary, target)
        made[target.name] = _sha256(target)
    finally:
        if temporary.exists():
            temporary.unlink()
    limited = settings["target_lufs"] - reached > CLOSE_DB * 2 and used >= most - 0.01
    if limited:
        notes.append(f"stopped short of the target: the true peak would have gone over {ceiling:g} dBFS; the copy is at {reached} instead of {settings['target_lufs']:g}")
    if method == "active-rms":
        notes.append(f"brought to the target by its active RMS in dBFS, because LUFS is {why}")
    return {**result, "source_level": before, "gain_db": round(used, 3), "limited": limited, "reached": {"level": reached, "true_peak_dbfs": to_db(final_peak)}, "notes": notes}


def copy_all(files: "list[dict]", out: "str | Path", settings: dict) -> "list[dict]":
    """A listening copy of each file of the list, into the folder out (made if it is not there), in order, each as {"name", "file", "ok", ...} or with a "problem". One bad file never stops the others."""
    folder = Path(out)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise JobError(f"the folder for the copies cannot be made: {error.strerror or error}") from None
    if not folder.is_dir():
        raise JobError("the folder for the copies is not a folder")
    wanted = settings["format"]
    kind = "mp3" if wanted in ("auto", "mp3") and mp3_writable() else "wav"
    note = ["this libsndfile cannot write MP3: the copies are WAV"] if wanted == "mp3" and kind == "wav" else []
    taken: "set[str]" = set()
    originals = {Path(entry["file"]).resolve() for entry in files}
    made = _manifest(folder)
    results = []
    try:
        for entry in files:
            shown = {"name": entry["name"], "file": entry["file"]}
            try:
                done = copy_one(entry, folder, settings, kind, taken, originals, made)
                done["notes"] = note + done["notes"]
                results.append({**shown, "ok": True, **done})
            except SoundProblem as problem:
                results.append({**shown, "ok": False, "problem": str(problem)})
            except Exception as error:  # one file's surprise is that file's problem, not the loss of the batch
                results.append({**shown, "ok": False, "problem": f"unexpected {type(error).__name__}: {error}"})
    finally:
        try:
            _save_manifest(folder, made)
        except OSError:
            pass
    return results
