"""What the page of a round needs to let a person judge sounds: their measures, and copies of them at one loudness.

Two sounds that differ in loudness are hard to compare: the louder one tends to win. So the page plays a listening copy of each
sound, made by the audio environment (audio.py, "listen") at the same loudness, and shows next to it the measures of the original:
its length, its loudness, its true peak and, for a voice, its pitch (median, the 10th and 90th percentile, the spread between them in semitones, and the voiced fraction). This module makes both, when the page of a round is built.

What it guarantees:

- The originals are never written to, and a copy never takes the place of an original: the copies are in the folder "listening" of
  the round, under the id of the item, and the item of the round still says its own file. The page asks for the copy and, if it is
  not there, plays the original and says so.
- The work is done once for a sound. What was made is kept in listening/listening.json, with the SHA-256 of the file it was made from
  and the loudness it was brought to, and is reused as long as the file and the target are the same and the copy is there.
- A loop is given a copy in WAV, whatever the audio program prefers: a lossy encoder adds a little silence at the start and the end,
  and a loop that is heard again and again would have a gap at its seam that its original does not have.
- It never fails the page. With no audio environment, or a program that fails, the answer says it is not ready and why, and the
  page plays the originals and tells the person. A sound that cannot be read has its own problem and the others go on.

Nothing here judges a sound: the numbers are shown, and a person listens.

Standard library only; the work itself is done by audiolab, through audio.py.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from . import audio, formats, inside

#: The folder of the round that holds the copies and the list of what was made.
FOLDER = "listening"
LIST = "listening.json"

#: The loudness of the copies, in LUFS: the default of the audio program, said here so that the page and the cache agree on it.
TARGET = -18.0


def before_id(item: dict) -> str:
    """The name under which the sound that an item replaced has its measures and its copy."""
    return f"{item['id']}-before"


def _is_loop(item: dict) -> bool:
    return isinstance(item.get("sound"), dict) and item["sound"].get("loop") is True


def _is_voice(item: dict) -> bool:
    return isinstance(item.get("sound"), dict) and item["sound"].get("genre") == "voice"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _kept(path: Path) -> dict:
    """What was made before, as the list in the folder says; nothing if it is not there or cannot be read."""
    try:
        document = formats.read(path, "listening")
    except (OSError, formats.FormatError):
        return {}
    return document["items"] if document.get("target") == TARGET else {}


def pitch_measures(found: dict) -> "dict | None":
    """The pitch of a measured sound as it is kept and shown: {"median_hz", "p10_hz", "p90_hz", "voiced", "spread_semitones"?}; None if it was measured without a pitch.

    The spread (10th to 90th percentile, in semitones) is left out for a voice with no steady pitch: it has no percentiles."""
    pitch = found.get("pitch")
    if not isinstance(pitch, dict):
        return None
    shown = {"median_hz": pitch.get("f0_median_hz"), "p10_hz": pitch.get("f0_p10_hz"), "p90_hz": pitch.get("f0_p90_hz"), "voiced": pitch.get("voiced_fraction")}
    spread = formats.pitch_spread(shown["p10_hz"], shown["p90_hz"])
    if spread is not None:
        shown["spread_semitones"] = spread
    return shown


def _with_spread(entry: dict) -> dict:
    """A kept entry whose pitch was measured before the spread was kept, with the spread worked out from its percentiles (as approvals and the export do)."""
    pitch = entry["measures"].get("pitch")
    if isinstance(pitch, dict) and "spread_semitones" not in pitch:
        spread = formats.pitch_spread(pitch.get("p10_hz"), pitch.get("p90_hz"))
        if spread is not None:
            return {**entry, "measures": {**entry["measures"], "pitch": {**pitch, "spread_semitones": spread}}}
    return entry


def _measures_of(found: dict) -> dict:
    """The numbers the page shows of a measured sound."""
    shown: dict = {name: found.get(name) for name in ("duration_s", "loudness_lufs", "active_rms_dbfs", "true_peak_dbfs")}
    pitch = pitch_measures(found)
    if pitch is not None:
        shown["pitch"] = pitch
    return shown


def prepare(project: "str | Path", folder: "str | Path", document: dict, home: "str | Path | None" = None) -> "dict | None":
    """The measures and the listening copies of the sounds of a round, for the page; None if the round has no sound.

    The sound that an item replaced (its "before") is given the same, under before_id(item). The answer is {"ready": bool, "target": LUFS, "items": {id: {"measures": {...}, "copy": {"file", "format", "level", "limited"}}},
    "problems": {id: why}, "why": why it is not ready}. "ready" is false when the audio environment is not there ("environment": false) or the program failed ("environment": true): then
    there are no copies, and the page plays the originals. A sound that has a problem has no measures or no copy, and the problem says why.
    """
    sounds = [item for item in document["items"] if item.get("type") == "audio" and isinstance(item.get("file"), str)]
    if not sounds:
        return None
    # What a sound was before it was made again (a round that corrects another) is listened to next to the new one, so it is brought to the same loudness too.
    sounds += [{"id": before_id(item), "type": "audio", "file": item["before"]["file"], "sound": item.get("sound")} for item in sounds if isinstance(item.get("before"), dict) and isinstance(item["before"].get("file"), str)]
    project, folder = Path(project).resolve(), Path(folder).resolve()
    if audio.in_use(home) is None:
        return {"ready": False, "environment": False, "target": TARGET, "items": {}, "why": "there is no environment for sounds on this machine (python kc.py audio setup says what it would install)"}
    try:
        return _prepare(project, folder, sounds, home)
    except (audio.AudioError, formats.FormatError, OSError) as error:
        return {"ready": False, "environment": True, "target": TARGET, "items": {}, "why": f"the audio program could not make the copies: {error}"}


def _prepare(project: Path, folder: Path, sounds: "list[dict]", home: "str | Path | None") -> dict:
    out = inside.place(project, folder / FOLDER)
    out.mkdir(exist_ok=True)
    listed = out / LIST
    before = _kept(listed)
    made: "dict[str, dict]" = {}
    problems: "dict[str, str]" = {}
    wanted: "list[tuple[dict, Path, str]]" = []
    fresh: "dict[str, dict]" = {}  # what was made in this call, whole or not
    for item in sounds:
        source = (folder / item["file"]).resolve()
        if not source.is_relative_to(folder) or not source.is_file():
            problems[item["id"]] = f"the file {item['file']} is not in the round"
            continue
        digest = _sha256(source)
        old = before.get(item["id"])
        copy = old.get("copy") if isinstance(old, dict) else None
        if isinstance(old, dict) and old.get("sha256") == digest and isinstance(copy, dict) and isinstance(old.get("measures"), dict) and (folder / str(copy.get("file"))).is_file() and old.get("loop") == _is_loop(item):
            made[item["id"]] = _with_spread(old)
        else:
            wanted.append((item, source, digest))
    if wanted:
        measured = audio.measure([{"name": item["id"], "file": str(source)} for item, source, _ in wanted if not _is_voice(item)], home=home)["results"] if any(not _is_voice(item) for item, _, _ in wanted) else []
        pitched = audio.measure([{"name": item["id"], "file": str(source)} for item, source, _ in wanted if _is_voice(item)], pitch=True, home=home)["results"] if any(_is_voice(item) for item, _, _ in wanted) else []
        found = {result["name"]: result for result in [*measured, *pitched]}
        copies: "dict[str, dict]" = {}
        for loops, settings in ((False, None), (True, {"format": "wav"})):
            files = [{"name": item["id"], "file": str(source)} for item, source, _ in wanted if _is_loop(item) == loops]
            if files:
                copies.update({result["name"]: result for result in audio.listening_copies(files, out, settings, home=home)["results"]})
        for item, _, digest in wanted:
            number, heard = found.get(item["id"], {}), copies.get(item["id"], {})
            entry: dict = {"sha256": digest, "loop": _is_loop(item)}
            if number.get("ok"):
                entry["measures"] = _measures_of(number)
            else:
                problems[item["id"]] = str(number.get("problem") or "it could not be measured")
            if heard.get("ok") and Path(heard["out_file"]).is_file():
                level = (heard.get("reached") or {}).get("level")
                entry["copy"] = {"file": f"{FOLDER}/{Path(heard['out_file']).name}", "format": heard.get("format"), "level": level, "limited": bool(heard.get("limited"))}
            else:
                problems.setdefault(item["id"], str(heard.get("problem") or "no copy was made"))
            fresh[item["id"]] = entry
            if "measures" in entry and "copy" in entry:  # only a sound that was made whole is kept: the half of one is made again next time
                made[item["id"]] = entry
    formats.write(listed, "listening", {"target": TARGET, "items": made})
    shown: "dict[str, dict]" = {}
    for name, entry in {**made, **fresh}.items():
        if any(part in entry for part in ("measures", "copy")):
            shown[name] = {part: entry[part] for part in ("measures", "copy") if part in entry}
    return {"ready": True, "target": TARGET, "items": shown, **({"problems": problems} if problems else {})}
