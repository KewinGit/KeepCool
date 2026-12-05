# KeepCool

A Claude Code plugin that keeps a project's images consistent with its style.
It takes images that already exist, or generates them with ComfyUI, lets you
pick and reject them in a local page, and turns repeated rejections into rules
you confirm.

> **Status: early development.** It works on Windows and Linux; commands and
> file formats can still change.

## What it does

| Skill | What it is for |
|---|---|
| `kc-setup` | set up a project: starter rules, rules taken from a style guide, old rounds to clean, ComfyUI, pixel art |
| `kc-review` | make a round of images, sounds, sequences or scenes, judge it in a local page, carry what was approved into the product |
| `kc-learn` | turn repeated rejections into a proposed rule, which counts only after you confirm it in its page |
| `kc-generate` | draw a family of images with ComfyUI from a recipe: a plan, your yes, a round to judge, the redoing of what did not pass |
| `kc-sound` | make sounds with ComfyUI or a command of the project from a recipe: a plan, your yes, the redoing of what the checks mark, a page where you listen at one loudness, and "almost" and series of sounds |
| `kc-fix` | correct one picture: mark what is wrong with a box or a line, then only that part is drawn again (or the code that made it is corrected), shown next to what it was |

Claude Code drives it: install the plugin, open your project and ask, for
example, "judge the icons in `out/icons`". The pages are served only on your
machine. ComfyUI is optional, and needed only to generate. It may run on
another machine that you reach with ssh (`python plugin/kc.py remote config ...`):
KeepCool starts it there, reaches it through a tunnel, and downloads its models
there. If that machine runs Windows, somebody must be logged in on it. Several
servers, on this machine and on others, can be listed in an order of priority
(see "Several ComfyUI servers").

## Install

```
claude plugin marketplace add KewinGit/KeepCool
claude plugin install keepcool@keepcool
```

From a local clone, give its folder instead:
`claude plugin marketplace add /path/to/this/clone`.

## First use

Open Claude Code in your project and ask for what you need, in your language:

1. "Set up KeepCool here." It makes the folder `keepcool/` and offers the
   starter rules. Nothing else in the project is touched.
2. "I want to judge the icons in `out/icons`." It makes a round and gives you
   the address of a page. You like, reject, or mark what is almost right; on a
   phone screen too. The page stays open for three days.
3. "I answered." It collects your choices, keeps what you approved in
   `keepcool/approved/`, and starts on the corrections you asked for.
4. When the same defect comes back three times, it proposes a rule on a page.
   The rule counts only if you accept it there.

To draw pictures you need [ComfyUI](https://github.com/comfyanonymous/ComfyUI)
on this machine or on one you reach with SSH: ask "set up image generation".
Nothing is downloaded or drawn before your yes to the exact list.

To make large pictures small (pixel art), ask "make these icons 16 pixels".
A page shows the same pictures reduced with each method, side by side, and you
pick one for a family of pictures or for a whole style. The large pictures are
kept, so the method can be changed later without drawing again.

An animation may come with its parts and named points: one optional JSON file
that your project provides (KeepCool never guesses it). For each frame it says
which pixels each named part covers (head, torso, sword; also the covered
ones) and where its named points are (shoulder, hand, origin):

```json
{
  "format": "keepcool/parts",
  "version": 1,
  "parts": ["head", "sword"],
  "frames": [
    {"size": [4, 3], "masks": {"head": [1, 2, 9], "sword": [0, 1]}, "points": {"shoulder": [1, 2], "origin": [0, 0]}},
    {"size": [4, 3], "masks": {"head": [5, 2]}, "points": {"origin": [3, 2]}}
  ]
}
```

- `parts` lists the names (1 to 40 letters A-Z, digits, `-` or `_`; at most 64 parts and 64 points).
- `frames` has one entry for each frame of the animation, in order. `size` is
  that frame's `[width, height]` in pixels and must be the real size of the picture.
- A mask is a run-length encoding over the width times height pixels, row by
  row: runs alternate outside, inside, outside... and start with outside (so a
  mask that starts inside begins with 0). The runs add up to at most width times
  height; what they do not cover is outside. A part with no mask in a frame is
  empty there. In the example, the head of the first frame is pixels 1 and 2 of
  the first row.
- `points` are `[x, y]` whole numbers inside the frame, counted from 0; a point
  may be missing from some frames.

Name the file in `sources.json` with `"parts": "walk.parts.json"` on the
animation item (a path inside that folder, without `..`), or, without
`sources.json`, call it `parts.json` and put it in the folder of the numbered
frames. The file is checked when the round is made (the number of entries and the
size of each frame too) and copied into the round.

## Exporting approved animations

The approved animations of a family can be exported as one sheet picture and one
JSON file, for the game or the product to read. For each subject of the family
the latest approved animation is exported; stills are not.

```
python kc.py export --project . --family knight --to game/sheets
python kc.py export --project . --all
```

`keepcool/keepcool.json` may have an `export` section; without it the command
needs `--to`:

```json
{"export": {"to": "game/sheets", "columns": 16, "formats": ["godot", "aseprite"], "on_approval": true}}
```

- `to` is the folder the sheets are written in: a relative path inside the
  project, with no `..`, not the project itself and not `keepcool/`. `--to`
  replaces it for one run, and is held to the same rules.
- `columns` (default 16) is the most cells in a row; a row is never wider than
  the longest animation. `--columns` replaces it for one run.
- `formats` (default both) says which descriptions of the sheet are written next
  to it, for Godot and Aseprite (see below): `["godot"]`, `["aseprite"]` or `[]`
  for only the sheet and its JSON. `--formats godot,aseprite` replaces it for one
  run (`--formats=` for none). A project that uses one tool has no use for the
  files of the other, and a file that is not written cannot be mistaken for the
  project's own, so each can be left out.
- `on_approval` (default false) exports a family by itself each time an
  animation of it is approved. The approval is kept whatever the export says.

For a family called `knight` this writes `knight.png` and `knight.json`:

```json
{
  "format": "keepcool/sheet",
  "version": 1,
  "image": "knight.png",
  "cell": [24, 32],
  "columns": 8,
  "origin": [12, 30],
  "animations": {
    "Knight walk": {
      "start": 0,
      "frames": [{"cell": 0, "ms": 100}, {"cell": 1, "ms": 120}],
      "loop": true,
      "signals": [{"frame": 1, "name": "footstep"}]
    }
  }
}
```

- The keys of `animations` are the subjects as they were written (spaces and
  capitals included), not folder names.
- Every cell has the same size, the smallest that holds every frame of the
  family with all the frames' origins on one point. Cell `i` is the rectangle
  whose top left pixel is `x = i % columns * cell[0]`, `y = i // columns * cell[1]`
  in the picture. `origin` is a pixel of the cell, `[x, y]` counted from the top
  left of the cell with y going down, and a frame is drawn with its own origin
  on it. The rest of the cell is transparent.
- The origin of a frame is the point named `origin` in the parts file of its
  animation, when the file has it for that frame; otherwise the bottom centre of
  the frame, `(width // 2, height - 1)`.
- Every animation starts at the first cell of a row; frame `k` of an animation is
  in cell `start + k`. Animations are in alphabetical order of their subject.
- `loop` and `signals` are written by your project on the item in
  `sources.json`: `"loop": false` for an animation that plays once, and
  `"signals": [{"frame": 3, "name": "hit"}]` for what the product should do at a
  frame (counted from 0; the name is a text of 1 to 64 characters). A round
  refuses a frame that is not in the animation. Without them an animation loops
  and has no signals. The `ms` of a frame is rounded to a whole number and kept
  between 1 and 60000 when the sheet is made. A round is not changed after it is made, so changing
  `loop` or `signals` of an animation that is approved already needs a new
  round and a new approval; the sheet then takes the latest.
- The same approved pictures give the same bytes (with the same build of zlib:
  another one may compress the same pixels to other bytes, which decode to the
  same picture). A `<family>.png` or `<family>.json` that is in the folder
  already is replaced only if it is the sheet of an earlier export; otherwise
  the export stops, and writes nothing (the same for the files for Godot and Aseprite). Frames are read when they are
  PNG or GIF; a frame in another kind of file stops the export and says which.

### For Godot and Aseprite

Next to `knight.png` and `knight.json`, the export writes two more files that say
the same thing for tools that read sprite sheets. All of them are made first and
written one after another: each file is replaced in one move, but the files of a
family are not replaced as a whole, so a disk that fails in the middle can leave
some new and some old. A `knight.tres` or `knight.aseprite.json` that is in the
folder already is replaced only if an earlier export of the family wrote it
(and, like the sheet, it stops the whole export otherwise). If a format is no
longer asked for, its file from an earlier export is removed, because it would
describe the old sheet (the answer lists it under `removed`); a file of that name
that the export did not write is left alone.

- `knight.tres` is a Godot 4 `SpriteFrames` resource: one animation for each
  animation of the sheet, named as the subject was written, each frame an
  `AtlasTexture` that is its cell of the picture, and `loop` as the sheet has it.
  A frame lasts `duration / speed` seconds, so each animation gets the speed
  `1000 / g` and each frame the duration `ms / g`, where `g` is the greatest
  common divisor of the `ms` of its frames and of 1000: frames of 100 ms each
  are speed 10 and duration 1, and every frame has its `ms` exactly. The editor
  of SpriteFrames does not take a speed above 120, so when `1000 / g` is more than
  that (frames of 83 ms, say) the speed is 10 and the duration is `ms / 100`, with
  two decimals at most (0.83). The `uid` in the header of a file written by an
  earlier export is kept, so scenes that name the resource by uid still find it. The
  picture is named by its file name alone, so Godot finds it next to the resource
  wherever the folder is in the project; the files can be moved together.
- `knight.aseprite.json` is the data Aseprite writes with `--data`, in the array
  variant (`--format json-array`): the order of the frames is part of the file
  there, and the tags count in it, where the hash variant leaves the order to
  the reader. Its `frames` are the cells of the picture with their `duration`
  (the cells that only complete a row are left out, so the position of a frame in
  the list is not its cell: the rectangle says which cell it is), and `meta` has
  `image`, `size`, `format` and `scale`, and one `frameTags` entry for each
  animation, direction `forward`, and `"repeat": "1"` on the tags that play once
  (`loop` false), as Aseprite 1.3 writes it. The `filename` of a frame is its
  position in the list as text (`"0"`, `"1"`, ...), what `--filename-format
  "{frame}"` gives and what readers that look frames up by number expect.

Neither tool has a field for the origin, the loop of Aseprite or the signals, so
they are kept where each tool keeps free data:

| | Godot | Aseprite |
|---|---|---|
| origin, cell | `metadata/keepcool`: `origin`, `cell` | `meta.keepcool`: `origin`, `cell`, `columns` |
| signals | `metadata/keepcool`: `animations` > name > `signals` | the `data` of the tag: JSON `{"loop": ..., "signals": [...]}` |

A game reads them from the resource itself. In Godot (the origin is where the
feet or the pivot of every frame are in a cell, `[x, y]` from the top left):

```gdscript
extends Node2D

@onready var sprite: AnimatedSprite2D = $AnimatedSprite2D
var info: Dictionary

func _ready() -> void:
    var frames: SpriteFrames = load("res://sprites/knight.tres")
    info = frames.get_meta("keepcool")
    var origin := Vector2(info["origin"][0], info["origin"][1])
    var cell := Vector2(info["cell"][0], info["cell"][1])
    sprite.sprite_frames = frames
    sprite.offset = cell / 2.0 - origin  # draws the origin of the frames on the node's position
    sprite.frame_changed.connect(_fire_signals)
    play_animation("walk")

func play_animation(animation: StringName) -> void:
    # frame_changed is not emitted for a frame 0 that was already the current frame,
    # so a signal on frame 0 is fired here when the frame does not change.
    var before := sprite.frame
    sprite.play(animation)
    if before == 0:
        _fire_signals()

func _fire_signals() -> void:
    for signal_info in info["animations"][str(sprite.animation)]["signals"]:
        if signal_info["frame"] == sprite.frame:
            print(signal_info["name"])  # here, do what the name says
```

The hook that carries one approved picture into the product (the `hook` of
`keepcool.json`) is separate and stays as it is.

## Exporting approved sounds

`python kc.py export` exports the approved sounds of a family as well as its
animations (same `--family`, `--all`, `--to` and the same `export` section). For each
subject it exports the latest sound that was approved: a single sound, or, if the
latest thing approved for the subject is a series, all its members. A family may
have a sheet, sounds or both; one that has neither (stills) is not exported.

```
python kc.py export --project . --family sfx --to game/audio
python kc.py export --project . --all --sound-format wav --bits 24 --target-lufs -16
```

**What the registry keeps.** When `approve store` keeps a sound, its entry in
`registry.json` says what the round said of it, under `sound`: `genre`, `class` (when the recipe gave one), `loop`
(false unless the item says so), `voice` (for a voice only), `measures` and `provenance`. The measures are the
ones the page of the round made when it was opened (`listening/listening.json`:
`duration_s`, `loudness_lufs`, `active_rms_dbfs`, `true_peak_dbfs`, and `pitch` for a
voice: `median_hz`, `p10_hz`, `p90_hz`, `spread_semitones` and `voiced`), and only if they were made from this very file; a round whose page was never
opened has none, and the entry says no measures. For a series, `sound` has the genre,
the class and the loop, and each member of `files.series` has its own `measures` and `provenance`.
The registry is version 4 when the `sound` of an entry has a `class` or a `voice` (an older
KeepCool cannot read them, so it asks for an update instead of reading a broken file), version 3
when an entry has any other `sound`, version 2 when it has only a
series and no `sound`, and version 1 for pictures only; files written before are read
as they were, and picture entries do not change.

**What is asked of the sounds**, in the `sounds` object of the `export` section (every
key may be left out), and on the command line (which wins):

```json
{"export": {"to": "game/audio", "sounds": {"format": "ogg", "channels": "mono", "sample_rate": 44100, "target_lufs": -16, "true_peak_ceiling_db": -1}}}
```

| Config | Command line | Meaning |
|---|---|---|
| `format` | `--sound-format` | `ogg` (Vorbis, the default), `mp3` or `wav` |
| `bits` | `--bits` | 16 (default) or 24; only for `wav` |
| `channels` | `--channels` | `mono` (the channels averaged) or `stereo` (a mono sound copied into both); each sound keeps its own if not said |
| `sample_rate` | `--sample-rate` | Hz, 8000 to 192000, resampled with `scipy.signal.resample_poly`; each sound keeps its own if not said. MP3 has no place for every rate: one it lacks becomes 48000 and the note of the sound says so |
| `target_lufs` | `--target-lufs` | bring each sound to this loudness (see below); no change of loudness if not said |
| `true_peak_ceiling_db` | `--ceiling` | the true peak the gain may not pass, default -1 dBTP; needs a target |

**Where the files go.** For a family `sfx`, in the destination folder: the folder
`sfx.sounds/` with a file for each sound (`<subject as a file name>.<ext>`; for a series
`<subject>-1.<ext>`, `-2`, ...) and `sfx.sounds.json`, next to the sheet files of the family.
Everything is made and checked, in memory and in a temporary folder, before the first
file is written. A file that is there already is replaced only if an earlier export of
the family wrote it (it is listed with its SHA-256 in `sfx.sounds.json`) and has not been
changed since; any other file in the way stops the export, and nothing is written, the
sheet included. A file of an earlier export that this one does not make any more (a
subject that went from a single sound to a series, say) is removed if it is unchanged
(the answer lists it under `removed`); other files in the folder are left alone.
`keepcool/` is refused as a destination by its name and by where it really is, and no
link is followed. The work on the sounds is done by the audio environment, in one call
for the whole export; without it the sounds are not exported and the answer says to run
`audio setup`, while the animations of the same export still are (the answer has
`sounds_not_exported`; if there is nothing else to export, the command fails).

**Loudness and the ceiling.** With a target, each sound gets one gain: the one that brings its
integrated loudness to `target_lufs` (its active RMS in dBFS, for a sound too short for
LUFS), and never more than the true-peak ceiling allows. There is no limiter, no
compression and no other change to the sound. A sound that is louder than the target is
brought down to it. If the ceiling stops the gain, the sound is stopped short of the
target: its `loudness.limited` is true, `loudness.level` is the level it reached, and the
answer lists it under `limited` with the target and the level reached. It is exported all
the same, because a check only marks. The level and the true peak are measured on the
file as written and read back, because a lossy encoder moves both a little: if the peak
went over the ceiling the gain is lowered and the file written again, and if the level is off
by more than 0.1 dB and the ceiling allows it, the gain is corrected once. Without a
target nothing is changed but what the options say, and the levels in the JSON are
those of the file as written.

**Same inputs, same bytes** (on one machine and one build of libsndfile), for OGG, MP3
and WAV, in any process. libsndfile gives each Ogg stream a random serial number, so
KeepCool replaces the serial number of every page by one worked out from the sound and the
options and works the page CRCs out again (CRC-32, polynomial 0x04C11DB7, no reflection,
start 0); the file decodes as before. Another libsndfile may encode other bytes for the
same sound, so do not compare exports across machines.

**The JSON** for a game, `<family>.sounds.json`, kind `keepcool/sounds`, version 1:

```json
{
  "format": "keepcool/sounds",
  "version": 1,
  "family": "sfx",
  "folder": "sfx.sounds",
  "encoding": {"format": "ogg", "channels": "mono", "sample_rate": 44100, "target_lufs": -16, "true_peak_ceiling_db": -1},
  "sounds": {
    "door": {
      "series": true,
      "variants": [
        {
          "file": "sfx.sounds/door-1.ogg",
          "sha256": "9b1c...",
          "format": "ogg",
          "duration_s": 0.82,
          "sample_rate": 44100,
          "channels": 1,
          "loop": false,
          "genre": "effect",
          "class": "impact",
          "loudness": {"method": "lufs", "level": -16.02, "target": -16, "limited": false},
          "true_peak_dbfs": -3.2,
          "gain_db": 2.4,
          "seed": 1234,
          "provenance": {"version": 1, "generator": "comfyui", "...": "..."},
          "notes": []
        }
      ]
    }
  }
}
```

- The keys of `sounds` are the subjects as they were written, in alphabetical order. A
  game that wants a sound picks the subject; if `series` is true it picks one of
  `variants` at random each time, otherwise there is exactly one variant.
- `file` is from the folder the JSON is in, with `/`. `sha256` is that of the file.
- `duration_s`, `sample_rate`, `channels`, `loudness` and `true_peak_dbfs` are measured on the
  exported file. `loudness.method` is `lufs` or `active-rms` (dBFS; for a sound too short
  for LUFS); `level` is the level reached (null for silence); `target` is the target or
  null; `limited` says the sound stopped short of it. `gain_db` is the one gain applied.
- `loop` is what the project said of the sound (`"loop": true` in its `sound`); play it
  round and round. MP3 adds a little silence at both ends, so a loop in MP3 has a gap
  at its seam (the note of the variant says so): use OGG or WAV for loops.
- `genre`, `seed` and `provenance` come from the registry (null where the sound has none,
  for instance a registry written before they were kept). `class` is the class of the sound
  (see "Rules for sounds"); it is there only for a sound that has one, so that the file of a
  project that names no classes is the same as before. `notes` are texts, for a person.
- A voice (`genre` `voice`) has two more fields, `voice` and `pitch` (see "Designing a voice").

With `"on_approval": true` the sounds of a family are exported as well when one is approved;
the approval is kept whatever the export says (`export_problem` in the answer of
`approve store`).

## What you approve, and what that covers

KeepCool has checks of its own on animations, from the frames alone: a silhouette
that jumps between neighbouring frames, a colour that only one frame has (or
colours outside the palette of the style), stray pixels, and, when a rule says
where, pixels below the ground or a frame that is not the mirror of another
animation. The first three are on by default, with thresholds that mark only
evident defects, and a project switches one off or changes its numbers with a
rule (`{"as": "check", "keepcool": "ground", "with": {"row": 15}}`). They only
mark, they run in the pixel art environment (without it they are reported as not
run), and they need no approval.

When an animation comes with a parts file (see above), six more checks can use
it. None is on by default: a rule turns each on, naming the parts or points and
the threshold, and holds for the families and subjects its scope says.
`part-disappears` (`part`, `min_pixels`) marks the first and the last frame in which a part is gone (or
shrinks under `min_pixels`) next to a frame that has it; `part-jump` (`part` or `point`, `most_px`) a part's centre or a
point that moves too far between neighbouring frames; `parts-detached` (`parts`:
two names, `min_contact`) the frames where two parts touch in too few pixels;
`part-colour` (`part`, `most_new`) colours of a part's own pixels that only one
frame has; `part-flip` (`part`, `most_degrees`) a part whose main axis turns too
much; `point-distance` (`points`: two names, `most_change_px`) two points whose
distance changes too much from its median. An animation without a parts file, or
whose parts no longer fit its frames (another number of frames, or another size
after a pixel art reduction), is not looked at: its entry in `checks.json` says
that the check did not run for it and why, and the other animations keep their
marks. A part or point that the file does not have is told the same way.

```json
{"as": "check", "keepcool": "part-disappears", "with": {"part": "head", "min_pixels": 4}}
```

### Rules for sounds: kinds, genres and classes

A rule says which kinds of item it holds for: `"kinds"` is a list of `"image"`,
`"animation"` and `"audio"` (the types of the items of a round). A rule with no
`"kinds"` holds for pictures and animations, as every rule did before sounds, and
never for a sound; a rule about sounds never reaches a picture either. For sounds
a rule may also list `"genres"`, some of `"music"`, `"effect"`, `"voice"` and
`"ambience"`: it then holds for a sound whose genre is known and listed
(`sound.genre` of the item in `round.json`), and not for one whose genre is
missing. A rule proposed from the notes or the rejections of sounds is made for
sounds by itself (`learn propose` takes `"kinds"` and `"genres"` when the
proposal needs to say them). `rules.json` is version 3 when a rule says its kinds
or genres, and version 4 when a rule says its classes (see below); older files read as
they are, and a file with no such rule is still written in the older version. What the rules add to a prompt is asked of a kind
(and genre) too, so that the words for a picture and the words for a sound stay
apart: a recipe of sounds takes the active rules that act on the prompt and name
`"audio"` (and its genre and class, if they list genres or classes), and never the rules of pictures, such as
"plain background". A rule of sounds that says "no reverb" for effects looks like this:

```json
{"id": "r-020", "text": "Effects are dry.", "state": "active", "kinds": ["audio"], "genres": ["effect"],
 "scope": {"level": "project"}, "acts": {"as": "prompt", "prompt": "dry, close", "negative": "reverb, echo"},
 "defect": "reverb", "evidence": [], "origin": "note", "created": "2026-01-31T09:00:00Z",
 "history": [{"at": "2026-01-31T09:00:00Z", "state": "active"}]}
```

A project that judges some sorts of sounds differently (impacts, interface sounds,
ambiences, music stingers) names them with a **class**. A recipe, or one of its
subjects (the subject's field wins, as for the other fields of a sound), says
`"class": "impact"`: a short name of 1 to 40 letters, digits, `-` and `_`. The class
goes where the genre goes: in the `sound` of the job that a command receives, of the
item in `round.json` (so a later round that corrects it keeps it), of the entry of an
approved sound in `registry.json`, and of the variant in the `sounds` file of an
export. A rule of sounds may list `"classes"`, like `"genres"`: it holds only for a
sound whose class is one of them, and not for a sound with no class. `"classes"` and
`"genres"` and `"kinds"` together all have to fit. A rule with no `"classes"` acts as
it always did. The rule needs `"kinds"` with `"audio"`, and `recipe check` and the
validation of the rules say what is wrong with a class that is not a name, with
`"classes"` that is not a list of names, and with `"classes"` on a rule of pictures.
`"classes"` is a field of version 4 of the rules: an older KeepCool refuses such a file
instead of holding the rule for every sound. The registry is written in version 4 when an entry
has a class (or a voice), so that an older KeepCool asks for an update. A recipe or
a round that says a class stays in its version, and an older KeepCool reads it without
error and ignores the class, so the rules of that machine do not see it. Like a mark, a class never hides or blocks a sound:

```json
{"id": "r-021", "text": "Impacts are short.", "state": "active", "kinds": ["audio"], "classes": ["impact"],
 "scope": {"level": "project"}, "acts": {"as": "check", "keepcool": "sound-duration", "with": {"max_s": 1.5}},
 "defect": "too long", "evidence": [], "origin": "note", "created": "2026-01-31T09:00:00Z",
 "history": [{"at": "2026-01-31T09:00:00Z", "state": "active"}]}
```

### KeepCool's checks on sounds

Like the checks on frames, these only mark, and run in one call of the audio
environment for all the sounds of a round (without it they are reported as not run,
with the command to set it up: `audio setup`). A rule names one with `"kinds":
["audio"]`, which a rule that names a check on sounds must say. Each mark carries
`"measures"` in `checks.json`: the numbers that led to it, which the reviewer
agent, who cannot listen, reads. A sound that cannot be read is a problem of that
item and the others are still checked.

| Check | Marks | Parameters (default) |
|---|---|---|
| `sound-duration` | shorter or longer than allowed | `min_s`, `max_s`; with neither, the item's `sound.duration` with a `tolerance` of a fraction of it (0.1, never under 20 ms) |
| `sound-true-peak` | true peak over a ceiling | `ceiling_dbtp` (-1) |
| `sound-clipping` | a run of consecutive samples of the same sign at or beyond a threshold, longer than N samples or than a time; with `any_sign` the run may change sign; with `most_clipped`, more than N such samples in all, in a row or not | `threshold` (0.999 of full scale), `most_run` (3 samples), `most_run_ms` (a time; replaces `most_run`), `any_sign` (false), `most_clipped` (none: a rule that gives only this looks at the count and at no run; the count is the mean over the channels, so a stereo file with 101 samples at full scale in each channel has 101, as the peak count of a whole file in ffmpeg's `astats` is) |
| `sound-near-silence` | the whole sound under a level | `peak_db` (-60, as a sample peak) |
| `sound-silences` | silence at the head, at the tail or inside, longer than a length; or silences that add up to more than a total | `head_s`, `tail_s`, `inner_s`, `total_s` (the sum of all the silences that are seen; only the ones given are looked at; with none of the four, 0.05, 0.25 and 0.5 for the three places), `min_s` (silences shorter than this are not seen, nor counted in the total; by default the smallest limit or 0.1), `threshold_db` (-60) |
| `sound-edges` | the start or the end of the sound above a level (a click). The window is `ms` milliseconds, `samples` samples (down to the first or the last one) or `percent` of the duration, the same at both ends: at most one of the three | `ms` (1), `samples`, `percent`, `level_db` (-30), `start_level_db` and `end_level_db` (one end's own level, over `level_db`), `only` (`"start"` or `"end"`: look at that end alone) |
| `sound-attack` | time to reach half of the peak over a value, counted from the start of the file, or from the onset | `most_ms` (50), `onset_db` (count from the first sample over this level; a sound that never rises over it is marked), `peak_window_ms` (needs `onset_db`: the peak to halve is the one within this time of the onset, not the peak of the whole sound; without an onset the window would start at the first sample, where there may be only silence) |
| `sound-dc-offset` | mean of the samples away from zero | `most` (0.02 of full scale) |
| `sound-loudness` | loudness away from a target, in LUFS, or in active RMS for a sound under 0.4 s | `target` (else the item's `sound.loudness`), `target_rms_db`, `tolerance` (3 dB) |
| `sound-variants` | a variant of a subject too like an earlier one, by correlation, third-octave spectrum and time of the peak all together; each sound is first cut to where it sounds (more than 40 dB under its loudest 2 ms is dropped at the head and the tail), so a copy that starts later or has silence or a noise floor after it is still a copy | `most_correlation` (0.9, within 10 ms of shift), `least_spectral_db` (2, over the bands within `band_range_db` of the strongest), `band_range_db` (40), `least_peak_ms` (10) |
| `sound-pitch` | median pitch (pYIN) out of a band, or spread over a number of semitones | exactly one of `around_hz` (with `semitones`, 1) and `between_hz` (`[low, high]`); `most_spread` (2 semitones) |
| `sound-loop-seam` | the jump between the end and the start of a loop over a number of the usual steps of the signal (and over -60 dBFS) | `most_steps` (5), `every` (false: only sounds with `sound.loop`) |
| `sound-format` | the header of the file (not decoded) is not what is asked for | at least one of `container` (a name of libsndfile, in any case: WAV, AIFF, AU, RAW, PAF, SVX, NIST, VOC, IRCAM, W64, MAT4, MAT5, PVF, XI, HTK, SDS, AVR, WAVEX, SD2, FLAC, CAF, WVE, OGG, MPC2K, RF64, MP3; a WAV with the extensible header, which ffmpeg and many tools write above 16 bits, is called WAVEX by libsndfile, and WAVEX and RF64 count as WAV), `sample_rate` (Hz), `channels`, `bit_depth` (8, 16, 24, 32 or 64; a compressed file has none) and `encoding` (`"pcm"` or `"float"`); those not given are not looked at |
| `sound-provenance` | the sound does not say where it came from, or says it incompletely (see "Where a sound came from") | none. It looks at what the item says, not at the samples, so it runs without the audio environment |

Five are on by default, as starter rules for sounds. Four have wide thresholds, so that
sounds that were approved are not marked: `sounds-clipping` (a flat run of more
than 8 ms at or beyond 0.999 of full scale, with the same sign: a square wave at
full scale of 62 Hz or more, which is a normal chiptune sound, is not marked), `sounds-near-silence` (the loudest sample under -60
dBFS), `sounds-dc-offset` (a mean over 0.05) and `sounds-long-silence` (a silence
inside, under -60 dBFS, of more than 5 s). The fifth is `sounds-provenance`: every sound
says where it came from. A project changes or switches one off by
taking it (`setup accept --rule sounds-clipping`) and changing or retiring the rule. The
others run only where a rule asks for them, for example sound effects that must
be short and must not click:

```json
{"id": "r-012", "text": "Sound effects are short.", "state": "active",
 "scope": {"level": "family", "name": "effects"}, "kinds": ["audio"], "genres": ["effect"],
 "acts": {"as": "check", "keepcool": "sound-duration", "with": {"max_s": 1.5}},
 "defect": "too long", "evidence": [], "origin": "note", "created": "2026-01-31T09:00:00Z",
 "history": [{"at": "2026-01-31T09:00:00Z", "state": "active"}]}
```

#### Saying what another pipeline already checks

A project that came with its own acceptance checks can write them as rules. A few
that need more than one parameter:

- **Edges as three tests.** "The first sample is under -60 dB, the last 5% of the
  sound under -60 dB, the last sample under -80 dB" is two rules, because each rule
  has one window per end: `{"keepcool": "sound-edges", "with": {"samples": 1,
  "start_level_db": -60, "end_level_db": -80}}` and `{"keepcool": "sound-edges",
  "with": {"percent": 5, "only": "end", "level_db": -60}}`. The window of `percent` is
  a whole number of samples rounded down, and at least one. The old `ms` and
  `level_db` still mean what they meant (a window of `ms` at both ends, at one
  level).
- **An attack counted from where the sound starts.** `{"keepcool": "sound-attack",
  "with": {"most_ms": 10, "onset_db": -50, "peak_window_ms": 150}}` (the window needs the onset) counts from the
  first sample over -50 dBFS, and halves the peak found within 150 ms of it. A silence
  at the head does not make the attack slow, and neither does a louder second hit
  later. Without `onset_db` the count starts at the first sample of the file, and
  without `peak_window_ms` the peak is the loudest of the whole sound, as before.
- **Music: long silences and clipping.** "No silence over 5 s and all the silences
  under -50 dB of 2 s or more adding up to 8 s at most" is `{"head_s": 5, "tail_s": 5,
  "inner_s": 5, "total_s": 8, "min_s": 2, "threshold_db": -50}`. "More than 200
  samples at the peak" is `{"keepcool": "sound-clipping", "with": {"threshold": 0.99426,
  "most_clipped": 200}}`: it counts the samples at or beyond the threshold wherever
  they are (the mean over the channels), and it looks at no run unless the rule also gives `most_run` or
  `most_run_ms`. For a run that may change sign (`+1, -1, +1` is three samples at
  full scale) add `"any_sign": true`.
- **The format of the file.** `{"keepcool": "sound-format", "with": {"container": "WAV",
  "sample_rate": 48000, "channels": 1, "bit_depth": 24, "encoding": "pcm"}}` marks a
  file that is not a mono 24 bit PCM WAV at 48 kHz, and says each difference in one
  mark. It reads only the header, so it also works on a file the other checks
  cannot read, such as one with more than two channels.
- **"Or" between criteria of the variants.** One `sound-variants` rule marks a pair
  only when all three of its criteria hold: the correlation is `most_correlation` or more,
  the spectral distance is `least_spectral_db` or less, and the peaks are `least_peak_ms`
  or less apart (all three comparisons include the limit: at exactly 20 ms a pair is
  marked). A pipeline that refuses a pair when "the correlation is 0.9 or more, or the spectra
  are under 1.2 dB apart and the peaks under 20 ms apart" is written as two rules,
  each of which marks alone: `{"most_correlation": 0.9, "least_spectral_db": 60,
  "least_peak_ms": 10000}` and `{"most_correlation": 0, "least_spectral_db": 1.2,
  "least_peak_ms": 20}`. The first has two criteria that are not always true: a pair whose
  peaks are more than 10 s apart is not marked, and a pair that has no band in common (no
  spectral distance) is never marked, by either rule. The second marks at exactly 1.2 dB
  or 20 ms where the pipeline described accepts, since its limits are strict; use a
  limit a little under (1.19, 19.9) to say "under". A pair is marked when either rule marks
  it, and each mark is under the rule that made it.
- **Different thresholds for different classes of sound.** Give each sort of sound
  a `"class"` in its recipe or subject (`"class": "impact"`, `"class": "ui"`) and
  write the rule of each class once, with `"kinds": ["audio"], "classes": ["impact"]`
  (see "Rules for sounds"). Rules can also be limited by genre, and by scope: a rule holds
  for the project, a style, a family or a subject (`"scope": {"level": "subject", "name":
  "sword-swing"}`, or with a `"family"` to name the subject of that family only), which
  suits a class that is already a family or a single subject. The rules of a more
  specific scope do not replace the broader ones: both hold, and both may mark. A
  threshold that is looser for one class than for the rest therefore has to be put in
  rules that list the other classes, not in an exception to a rule that holds for all.

A project can name commands: to draw its pictures, check them, or carry an
approved one into the product. A command runs only after you approved its
exact line on a local page, and is asked again when the line changes.

**An approval covers the line, not the scripts it starts.** If you open a
project made by somebody else, read those scripts before you approve a line
that runs them.

## Sounds: measures and listening copies

Sounds get the same treatment as pictures on the review page. The first step is
a separate audio environment, made like the pixel art one only after your yes:
`python plugin/kc.py audio setup` says what it would install (NumPy, SciPy,
soundfile and pyloudnorm at pinned versions, each file checked against its hash,
about 60 MB to download and 220 MB on disk, in `.keepcool/env-audio`) and
`audio setup --yes` makes it. There is no torch, no librosa and no ffmpeg in it.
The pinned libraries have wheels for Python 3.10 to 3.13 only; with a newer
Python, setup says so before it makes anything. `audio use --python PATH` uses a
Python that already has the libraries, and
`audio status` says what is in use.

`python plugin/kc.py audio measure --in A.wav --in B.mp3` reads WAV, FLAC, OGG
(Vorbis or Opus) and MP3, mono or stereo, at any sample rate, and says for each
file: duration, sample rate, channels, integrated loudness in LUFS (ITU-R
BS.1770, through pyloudnorm), active RMS (the powers of the channels added, as BS.1770 does), sample peak and true peak (4 times
oversampled) in dBFS, DC offset, the silences at the head, at the tail and
inside, and the longest run of clipped samples. With `--pitch` it also gives
the fundamental frequency (pYIN, below: median, 10th and 90th percentile in Hz, and the
voiced fraction); that is off by default because it is slower. A file that cannot
be read is a problem of that file in the answer, and the others are still measured.

The defaults, all of them settings (`--settings '{"target_lufs": -16}'`; `audio
defaults` lists them with their meaning):

| Measure | Default |
|---|---|
| integrated loudness | defined from 0.4 s; a shorter sound has the active RMS only |
| active RMS | 10 ms frames within 30 dB of the loudest frame |
| silence | samples under -60 dBFS (the loudest channel), runs of at least 100 ms |
| clipping | samples at or beyond 0.999 of full scale, longest run of consecutive ones of the same sign |
| pitch | pYIN, 40 to 1000 Hz, frames of 85 ms every 10 ms, thresholds round 0.1 |
| longest file read | 600 s (a small compressed file can hold hours) |

The pitch is probabilistic YIN (pYIN), written in NumPy: instead of one
threshold it weighs 100 of them, and a hidden Markov model follows the pitch
from frame to frame and says which frames are voiced (`plugin/audiolab/pitch.py`
says how, step by step). The median, the 10th and the 90th percentile and the
voiced fraction are over the frames that carry sound (within `active_range_db` of
the loudest one), so a hum far under a voice is not its pitch. A sound shorter
than a frame is measured too, down to two periods of `pitch_min_hz` (about 50 ms
at 40 Hz). It was compared with pYIN as librosa 1.0 does it (40 to 600 Hz, frames
of 2048 samples) on 154 voices of a game, with medians from 55 to 280 Hz: the
median was within half a semitone for 139 of them (half of them within 0.06 of a
semitone), and for 142 with `"pitch_max_hz": 600`, the band of that comparison.
The ones outside are mostly voices whose pitch is spread so widely that a few
frames more or less move the median by a semitone or more, and voices that end
quieter and lower, where pYIN counts the quiet frames too (with every frame
counted, 144 are within half a semitone).
It takes about 0.2 s for 5 s of sound. Like pYIN, it finds the weakly periodic
parts of other sounds voiced too (the low body of an impact, the ring of glass),
where the single threshold of earlier versions (YIN under 0.15) found little: on
42 effects the median voiced fraction went from 0.08 to 0.25, and on music from
0.3 to 0.77. Steady noise that has no trough of its own, such as white noise or
the whooshes among those effects, is not voiced. The pitch of a tone is
unchanged, within a hundredth of a semitone.

`python plugin/kc.py audio listen --in A.wav --out FOLDER` writes listening
copies: each brought to -18 LUFS (loud enough on a phone speaker, with room for
the peaks of game sounds, between broadcast at -23 and streaming at -14 to -16),
and never raised past a true peak of -1 dBFS. If reaching the target would need
more, the copy stops short and says "limited" and the level it reached. The level
and the ceiling are checked on the file as written, because a lossy encoder moves
both a little. A sound under 0.4 s is brought to the same number by its active RMS.
Copies are MP3 (constant bitrate) when the libsndfile that soundfile carries can
write it, otherwise 16 bit WAV, and a rate MP3 cannot hold becomes 48 kHz. The
originals are never written to. Measures are deterministic. So are the copies:
the same MP3 written twice, in two processes, was identical byte for byte here,
but another libsndfile may encode other bytes for the same sound, so do not
compare copies across machines.

## Generating sounds with ComfyUI

The recipes that draw pictures can ask ComfyUI for sounds too. A recipe is a
recipe of sounds when its workflow saves sounds (the two below do). Only then
are these fields read and checked, on the recipe or on one subject (the subject
wins); on a recipe of pictures the same names are the project's own and are
left alone. All of them are optional:

| Field | What it says |
|---|---|
| `genre` | `music`, `effect`, `voice` or `ambience` |
| `class` | a name of your own for a sort of sounds (`impact`, `ui`: 1 to 40 letters, digits, `-` and `_`) that rules can be limited to (see "Rules for sounds"); kept in the round, the registry and the export |
| `duration` | the length in seconds that is asked of the generator and expected of the sound (up to 1000) |
| `loop` | true when the sound is made to loop |
| `loudness` | the target in LUFS (from -70 to 0) |
| `series` | a whole number N: the variants of a subject are then a series of N that are approved together (a game plays one of them at random), instead of alternatives of which one is approved. The page asks for them together, and they are kept as one series (see "The round of sounds"); exporting them comes later |
| `voice` | for a voice made by a command of the project: who speaks, the line that is said, and optionally the language, the number of candidates and a band of pitch (see "Designing a voice") |

A recipe on one of these workflows is written in version 2 of the recipe
format. A recipe of pictures stays in version 1, and a recipe written before
reads as ever. `series` needs the subject to have at least that many seeds, and
a `duration` under one second is refused for music (ComfyUI makes at least one
second; the effect workflow shapes a shorter sound with its timing node, and the
file is then longer than asked, which the plan says). The words of a sound come from its style (if the recipe
names one), its subject and the rules that hold for sounds (kind `audio`, and the genre and class of the recipe, see "Rules for sounds"), in that order and no phrase
twice; the rules that add words to the prompts of pictures (such as "plain
background") never reach a sound. The words of the rules go where the words of the recipe go: the `tags` of the music
workflow and the prompt of the effect one; their negative words go to the negative prompt of the effect workflow. The music workflow has none
(its negative is the encoder zeroed out), so the negative words of a rule are left out there, and the plan says so.

The workflows come with the plugin and are linked by the titles of their nodes,
like the picture ones (see `plugin/keepcool/recipes.py`):

- `music`: ACE-Step 1.5, with the native nodes of ComfyUI. It needs
  `acestep_v1.5_xl_sft_bf16.safetensors` (the turbo one is
  `acestep_v1.5_xl_turbo_bf16.safetensors`) in `models/diffusion_models`,
  `ace_1.5_vae.safetensors` in `models/vae`, and
  `qwen_0.6b_ace15.safetensors` and `qwen_4b_ace15.safetensors` in
  `models/text_encoders`. Besides the fields above, its `parameters` are
  `bpm`, `key` (one of the keys of the encoder, such as "D minor"), `time_signature` (2, 3, 4 or 6), `lyrics`
  ("[Instrumental]" for none), `language`, `steps`, `cfg`, and `variant`:
  `sft` (slow, the best) or `turbo` (8 steps, no guidance, unless the recipe
  says its own). The prompt of the subject is what the music is asked for (its
  "tags").
- `sound-effect`: Stable Audio Open 1.0. It needs
  `stable-audio-open-1.0.safetensors` in `models/checkpoints` and
  `t5_base.safetensors` in `models/text_encoders`. Its licence has to be
  accepted by you on the page of the model, so KeepCool does not download it:
  it uses the model only if the server has it, and otherwise says which file is
  missing and where it goes. Besides `steps`, `cfg`, `sampler` and
  `scheduler`, `checkpoint` names the file.

Music:

```json
{"format": "keepcool/recipe", "version": 2,
 "family": "tunes", "workflow": "music", "genre": "music", "duration": 60, "loop": true, "loudness": -16,
 "parameters": {"bpm": 96, "key": "A minor", "time_signature": 4, "lyrics": "[Instrumental]", "variant": "sft"},
 "subjects": [{"name": "calm town", "prompt": "calm village theme, soft piano, strings"},
              {"name": "fight", "prompt": "fast drums, tense strings", "duration": 45, "loop": false}],
 "seeds": [11, 12, 13]}
```

Sound effects:

```json
{"format": "keepcool/recipe", "version": 2,
 "family": "doors", "workflow": "sound-effect", "genre": "effect", "duration": 2, "loudness": -18, "series": 3,
 "parameters": {"checkpoint": "stable-audio-open-1.0.safetensors", "steps": 50},
 "subjects": [{"name": "wooden door", "prompt": "a wooden door closing", "negative": "music, voices"}],
 "seeds": {"from": 1, "count": 3}}
```

Everything else is as for pictures: `recipe check`, `generate plan`, a yes for
the number of sounds, `generate run`, `generate redo`. ComfyUI saves each sound
as FLAC (lossless is what the measures read), KeepCool fetches the "audio" of
the outputs of the job, with the same care as pictures (known extensions only:
.flac, .wav, .ogg, .opus, .mp3; the content must be what the extension says;
never over a file that is there; a size limit), and the round shows them on the
page like any other sound.

Each sound in `round.json` says what the recipe says of it, and where it came
from:

```json
{"id": "calm-town-11", "type": "audio", "file": "images/calm-town-11.flac",
 "sound": {"genre": "music", "duration": 60, "loop": true, "loudness": -16},
 "provenance": {"version": 1, "generator": "comfyui", "workflow": {"name": "music", "sha256": "..."},
                "models": [{"file": "acestep_v1.5_xl_sft_bf16.safetensors", "sha256": "..."}],
                "parameters": {"bpm": 96, "key": "A minor", "duration": 60}, "seed": 11,
                "prompt": "calm village theme, soft piano, strings", "comfyui": "0.4.2"},
 "origin": {"...": "the seed, the words, the recipe and the workflow, as for a picture"}}
```

The seed of each variant is written (in the origin and the provenance), so a
sound is made again the same way: `generate redo` takes the words and the seed
from the origin. A project that writes its own sounds into a folder can say the
same `sound` (and a `provenance`) on the items of its `sources.json`; they are
checked and go into the round as they are.

## Where a sound came from

Every sound can say where it came from, under `"provenance"` in its item of `round.json`. It is an object of the kind `provenance` (version 3; `"version"` is that of the
shape; now 3), which every maker fills in as it knows. What is common: `generator` (who made it, a name). A sound that ComfyUI made says `workflow`, `models`,
`parameters`, `seed` and the words (version 1 of the shape, as above). A sound that a command made, or that comes from a folder, says
`generator_version`, the `parameters` and `seed` it used and its `layers`: the sounds it was put together from, each `{"kind", "source": whose sound it is,
"file": which file, "license": under which licence, "address": the URL where it was had}`. A layer says its `kind`: `"made"` for a sound that the maker
produced itself (a synthesis, a procedural layer, a recording made for the project), which is whole with its `source` and `license`, and `"taken"` for one that
comes from somewhere else (a sample library, a download), which also needs the `file` it was taken from and the `address` where it was had. A layer that says
no kind is taken, as every layer was before the kind existed, so a provenance written earlier reads and is judged as it was. Version 2 added `generator_version`
and `layers`, version 3 the `kind` of a layer. What was valid in an earlier version is valid in the later ones, and a provenance that uses nothing of a later
version is still written as the earlier one, so that an older KeepCool reads it.

A sound from a folder says it in one of two ways. In its item of `sources.json` (`"provenance": {...}`, as above), or in a file next to it with the same name and
`.provenance.json` in place of its extension (`hit.wav` has `hit.provenance.json`), which works with or without a `sources.json`. The file is a data file like the
others:

```json
{"format": "keepcool/provenance", "version": 3, "generator": "recorded by hand", "layers": [
  {"kind": "taken", "source": "the field recording of a door", "file": "door-take-3.wav", "license": "CC0-1.0", "address": "https://example.org/recordings/door"},
  {"kind": "made", "source": "a click synthesised for this project", "license": "MIT"}]}
```

An item that has its own `provenance` in `sources.json` does not read the file; a file that cannot be read, or is not in the shape, stops the round and says which sound it is for.

The starter check `sound-provenance` (rule `sounds-provenance`) is on for every sound. It marks a sound that has no provenance, or that has
a provenance with something missing: no `generator`; for ComfyUI no workflow, no model file or no seed; for a command or a folder no layer, or a layer that lacks
what its kind needs (a made layer its `source` or `license`; a taken one, or one with no kind, also its `file` or `address`); and, for a sound that a command of the
project made, no `seed` in its provenance (the job gives the command one). A sound that a command made and whose layers are all made by it is whole with
a source and a licence for each layer. A mark says what is missing, in its text and in its `measures` (`generator`, `gaps`: how many, `missing`: all of them),
as the marks of the other checks on sounds do. **It only marks.** The sound stays in the round, nothing is hidden or discarded, and an approval is never refused
because of a mark: the person judges, with the mark in front of them. It needs no audio library and runs where the audio environment is not set up.

## Sounds made by a command of the project

A recipe of sounds can have its sounds made by a command of the project in place of a workflow of ComfyUI: a synthesiser, a mixer of sampled layers, a script of
procedural effects. It says `"generator"` where it would say `"workflow"` (a recipe has one of the two), and names a command declared in `keepcool.json`, the same kind
of command that a source of rounds uses:

```json
{"format": "keepcool/config", "version": 1,
 "commands": {"make-sfx": {"run": ["python", "tools/make_sfx.py", "{job}"]}}}
```

```json
{"format": "keepcool/recipe", "version": 2,
 "family": "beeps", "generator": {"command": "make-sfx"}, "genre": "effect", "duration": 0.5, "loudness": -18,
 "parameters": {"mood": "bright"},
 "subjects": [{"name": "pickup", "prompt": "a short bright beep"}],
 "seeds": [1, 2, 3]}
```

`recipe check`, `generate plan`, a yes for the number of sounds, `generate run` and `generate redo` work as for ComfyUI, with no server and no model files: each
sound is one run of the command. The `parameters` of such a recipe are the command's own: any name is allowed, with a text, a number or true or false.
The plan says which command it runs and whether it is approved. **The command runs only after a person approved its exact line on this machine** (`kc.py trust`,
as for any command of the project): a line that is not approved is never run, and the run says so before it makes anything; a line that changed is asked again.
It runs without a shell, in the folder that `keepcool.json` gives it, the program is found in the `PATH` as for the commands of rounds, and git is only read.

### The contract (versions 1 and 2)

For each sound the command is given **one JSON file, by its path**: the `{job}` of its line (and the variable `KEEPCOOL_JOB`). A path in the line, and not the
standard input, because the line of a command has its places for paths already (`{out}` is the folder, as for the sources of rounds), a tool that reads a
file needs no special case, and the file can be kept and looked at when a sound is wrong. The file is a data file of the kind `soundjob`; its version is the version
of this contract: 1, or 2 for the job of a voice, which has the `voice` field and nothing else new (a job of any other sound is still written as version 1):

| Field | What it says |
|---|---|
| `format`, `version` | `"keepcool/soundjob"` and the version of the contract (1, or 2 when there is a `voice`). A later version adds fields and changes none |
| `item` | the id of the sound in the round, such as `pickup-2` |
| `recipe` | `{"name", "family", "sound", "parameters"}`: the name of the recipe, its family, what it says of the sound (`genre`, `class`, `duration`, `loop`, `loudness`, `series`; only those it says) and its `parameters` (the style, the recipe and the subject added up, the narrowest winning). The parameters are the command's own and are only here: a parameter called `variant` is `recipe.parameters.variant`, never the top-level `variant` below |
| `subject` | the name of the subject |
| `variant` | the place of the seed among the seeds of the subject, from 1 |
| `seed` | a whole number: the same sound is made again with the same seed, and a new seed asks for another |
| `prompt`, `negative` | the words of the style, the subject and the rules that hold for sounds (kind `audio`, this genre), as for ComfyUI; a redo adds its words here |
| `rules` | which rule gave which words: `[{"id", "scope", "prompt"?, "negative"?}]`, so that the command can tell its own words from those of a rule |
| `out` | the folder to write into: empty, and its own. It is also `{out}` in the line and `KEEPCOOL_OUT` |
| `voice` | only in the job of a voice (version 2): `{"description", "text", "language"?, "candidates"?, "band"?}`, see "Designing a voice". It is not repeated in `recipe.sound` |

The command writes into `out`:

- **Limits**: a sound up to 256 MB and a `provenance.json` up to 1 MB; a text with half of a character in it (a lone surrogate, which JSON can spell and a file cannot hold) in the
  provenance is refused. The folder `out` must still be the folder it was given when the command ends (not replaced by a link). Each of these is the failure of that sound only.
- **One sound**: a `.wav`, `.flac`, `.ogg`, `.opus` or `.mp3` whose content is what its name says. Two sounds are an error, and so is any
  other file, a folder, or a link, except the two below. A command that writes elsewhere has written nothing: KeepCool takes only what is in `out`.
- **`provenance.json`**, if it can: a file of the kind `provenance` (above), with the `generator` and its `generator_version`, the `parameters` and `seed`
  it used and the `layers` it used (made or taken: see "Where a sound came from"). It goes into the item as it is. Without it, or with a layer that lacks something, or without the seed, the sound is still taken, and the check
  `sound-provenance` marks what is missing. A `provenance.json` that is not in the shape of the kind is an error, because it cannot be kept.
- **`error.json`**, `{"error": "what went wrong, for a person"}`, only when it fails.

**It says an error by its exit code**: anything but 0, with the message in `error.json` (or, failing that, what it printed, the last lines of it). An
`error.json` always means a failure, whatever the code: a command that ends with 0 and wrote one has failed, and a sound beside another code is not used. A job with an error is told with its message, as the failure
of that sound, and the other sounds go on; the round has those that were made. A command that runs longer than 15 minutes is stopped. A sound that
was made is never made again by the same run.

An example, `tools/make_sfx.py` (standard library only):

```python
import json, math, struct, sys, wave
from pathlib import Path

job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out, rate = Path(job["out"]), 22050
pitch = 220 + job["seed"] % 12 * 40  # the seed decides: the same job gives the same sound
seconds = job["recipe"]["sound"].get("duration", 0.5)
with wave.open(str(out / "beep.wav"), "wb") as made:
    made.setnchannels(1)
    made.setsampwidth(2)
    made.setframerate(rate)
    made.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * pitch * n / rate))) for n in range(int(rate * seconds))))
(out / "provenance.json").write_text(json.dumps({
    "format": "keepcool/provenance", "version": 3, "generator": "beeper", "generator_version": "1.0",
    "parameters": {"pitch_hz": pitch, "mood": job["recipe"]["parameters"].get("mood")}, "seed": job["seed"],
    "layers": [{"kind": "made", "source": "a sine wave computed by tools/make_sfx.py", "license": "MIT"}],
}), encoding="utf-8")
```

The origin of each sound says the command (its name and its line as it was), the variant and the seed, so that `generate redo` makes a sound again the same way
(a new seed, or words added to the prompt). A redo is refused if the line of the command, or the recipe, changed since the sound was made: make a new plan.
A sound made by a command is not drawn again beside an approved one when something changes (there are no model files to compare).

The plan estimates the time of a command as it does for a workflow: the median of the seconds that the sounds of the same command line and the same duration took in the earlier rounds of the family
(the origin of each sound keeps them, in "seconds"). With no earlier round of that kind the time is unknown, and the plan says so; a round made before the seconds were kept gives no sample.
A redo whose new file is byte for byte (SHA-256) the file that it replaces is not refused, only said: the result of `generate redo` has "identical", {item id: a sentence}, which says that whatever makes the file
probably does not use the seed (or the words) that was changed, the origin of the item in the new round says "identical": true, and the page shows a note next to the sound. The field is absent when nothing is identical.

## Designing a voice

KeepCool does not make voices and never makes one speak: no voice model comes with it, and none is run by it. A project that wants a voice for a character has a
voice service of its own (a program, or a script that calls one), declared as a command in `keepcool.json` like any command that makes sounds (see "Sounds made by a
command of the project"; it runs only after you approved its exact line). What KeepCool adds is the round around it: it asks the command for several candidates, measures
the pitch of each, shows them to be listened to at one loudness, keeps the one you approve and hands its sample, with how it was asked for, to the project.
A ComfyUI workflow for voices is not part of this.

**The recipe** says who speaks and what is said, in a `voice` object on the recipe or on a subject (a subject's fields win, one by one, so the recipe can say the line
once and each subject says who speaks). The recipe has a `generator`, and its genre is `voice` (it is set by itself when `voice` is there). `voice` is optional: a recipe of the genre `voice` without it is a recipe of sounds like any other (the sounds are of genre `voice`, with no description, no band and no voice block in the job); the design described here applies when `voice` is there:

```json
{"format": "keepcool/recipe", "version": 2,
 "family": "voices", "generator": {"command": "make-voice"},
 "voice": {"text": "Who goes there?", "language": "en", "candidates": 6,
           "band": {"between_hz": [120, 200]}},
 "subjects": [
   {"name": "granny", "prompt": "an old woman, warm and tired",
    "voice": {"description": "an old woman, warm, a little hoarse"}},
   {"name": "squire", "prompt": "a young man, nervous",
    "voice": {"description": "a young man, light and quick", "band": {"around_hz": 160, "semitones": 3}}}]}
```

| Field of `voice` | What it says |
|---|---|
| `description` | required: who speaks (age, timbre, character), in the words the voice service understands |
| `text` | required: the short line that every candidate says. It is the same for all, so that the candidates can be compared |
| `language` | optional: a language tag (`en`, `pt-BR`), for a voice service that needs to be told |
| `candidates` | optional: how many candidates a round has. With it a recipe needs no `seeds` (the candidates are seeds 1 to N); with `seeds` they must be as many. Up to 32 |
| `band` | optional: where the median pitch should be, as the `with` of the check `sound-pitch`: `between_hz` (`[low, high]`), or `around_hz` with `semitones` (1 if not said), and `most_spread` if the spread should be limited too |

The prompt of a subject is as for any sound: the words that the rules of sounds add to, which the command may use or not. `recipe check` says what is wrong, for
instance a voice without its description or text, a band that says both forms, a number of candidates that does not match the seeds, or a `voice` on a recipe with a workflow.

**What the command is given.** The job of a voice is the job of any sound made by a command (see its contract above), in version 2, with the voice at the top:

```json
{"format": "keepcool/soundjob", "version": 2, "item": "granny-3", "subject": "granny", "variant": 3, "seed": 3,
 "recipe": {"name": "voices", "family": "voices", "sound": {"genre": "voice"}, "parameters": {}},
 "prompt": "an old woman, warm and tired", "negative": "", "rules": [], "out": "/tmp/keepcool-sound-x/out",
 "voice": {"description": "an old woman, warm, a little hoarse", "text": "Who goes there?", "language": "en", "candidates": 6,
           "band": {"between_hz": [120, 200]}}}
```

The command makes one sound that says `voice.text` in the voice that `voice.description` says, a different candidate for each `seed`, and writes it and its
`provenance.json` into `out`, as for any sound. The `band` is told to the command but it does not have to keep to it: KeepCool measures the result.

**The band and the marks.** KeepCool measures the pitch of every candidate (the audio environment, `audio measure --pitch`: the median, the 10th and 90th percentile,
the spread between them in semitones and the fraction of the sound that has a pitch) when the page is opened, and shows it next to the voice, with the description. If a
recipe states a `band`, it acts as the check `sound-pitch` for the candidates that say it: a candidate whose median is out of the band, or that has no steady pitch, is
marked (the rule in the page is "The band of pitch of the voice recipe"; the reviewer agent reads the mark with its numbers). A recipe's band looks at the median only,
since speech wanders more than a note does, unless it says `most_spread`. A rule of the project may give a band too (`"keepcool": "sound-pitch"`, with `"kinds": ["audio"]`
and `"genres": ["voice"]`): the two do not exclude each other. Like every check it only marks: a candidate out of its band is still in the round, is listened to like the
others and may be approved.

**What is approved and exported.** One voice is approved for each subject in a round: the candidates are alternatives. On the page, approving a candidate takes the approval
away from the others of its subject (and "all good" does not approve several of one subject, and says so). If several candidates of one subject still arrive at `approve store`
(an answer written by hand), none of them is kept and each is told as a problem that names them all: nothing says which one is meant. Across rounds, the newest approved voice
of a subject is the current one (the export takes the latest). A recipe that says `series` N approves N of them together instead (a crowd, say). The registry entry of the voice has, under
`sound`, `genre` `voice`, `voice` (`description`, `text`, `language` if there was one) and `measures` (length, loudness, true peak and `pitch` with `median_hz`,
`p10_hz`, `p90_hz`, `spread_semitones` and `voiced`) and `provenance`. The export of sounds (`<family>.sounds.json`) says the same for each variant of a voice, so that the
project can use the exported file as the reference sample of its own voice service:

```json
{"file": "voices.sounds/granny.ogg", "genre": "voice", "duration_s": 0.8, "...": "...",
 "voice": {"description": "an old woman, warm, a little hoarse", "text": "Who goes there?", "language": "en"},
 "pitch": {"median_hz": 180.2, "p10_hz": 179.8, "p90_hz": 180.5, "spread_semitones": 0.021, "voiced_fraction": 0.99}}
```

`pitch` is left out if the page of the round was never opened (nothing was measured). What the project does with the sample, and with the line, the description and the
pitch, is its own: KeepCool does not make the voice speak anything else.

## Several ComfyUI servers

The machine config (`config.json` in the `.keepcool` folder of your home) may list servers in an order of
priority. Each has a name (letters, digits, `-` and `_`), is on this machine or on another one, and may have its
own limits for when it counts as busy. The list is written by commands, and like the host and the paths of a
machine that you reach with ssh, it is read from that file only, never from a file of a project:

```
python plugin/kc.py servers add desk --address http://127.0.0.1:8188 --start-command '["python", "main.py"]'
python plugin/kc.py servers add big --host gpu-box --python /usr/bin/python3 --kc /opt/keepcool/plugin/kc.py --system posix --local-port 8190
python plugin/kc.py servers list
python plugin/kc.py servers move big --to 1
python plugin/kc.py servers remove desk
python plugin/kc.py servers status
```

`servers add` takes the same things as `comfy config` (a server on this machine: `--address`, `--start-command`) and
`remote config` (a server on another machine: `--host`, `--python`, `--kc`, `--port`, `--local-port`, `--ssh`,
`--system`), `--wait-above-gpu-percent` and `--wait-below-free-vram-mb` for its own limits (the `load` of the config is
the default of the servers that have none), and `--position` for its place. Each server on another machine has its own
tunnel, and no two servers may use the same port of this machine: the config is refused if they do. `servers start NAME`
and `servers stop NAME` start and stop one by name. A config that has no list, with only `comfyui` or only `remote`,
is exactly one server and works as before; the first `servers add` keeps that server as the first of the list, under
the name `comfyui` or `remote`.

**Which server takes a job.** Each job goes to the first server in the order for which all of this holds when it is sent:

- It answers, or it does not run but can be started: a server that is off, on a machine that answers, is started and
  used. A server whose machine does not answer, or whose start fails, is passed over, and the answer says why.
- It is not busy. Busy means that its queue has jobs of other programs than KeepCool (running or waiting), or that its
  graphics card is over its limits. KeepCool's own jobs, those of other sessions of KeepCool too, never make a server
  busy, so a round usually stays on one server. For a server on another machine the card is read by KeepCool over
  there, through ssh (it sees the use of the card and the programs on it); only where nvidia-smi is not there, and the
  tunnel stands, the free video memory that ComfyUI itself reports is compared with the limit.
- It has the models that the workflow loads: the server is asked, as before sending.
- Its video memory in all is at least what the job needs. The estimate is the size of the largest model file that the
  workflow loads plus 1 GiB. The size of a model file is the `bytes` that `keepcool.json` declares for it, or the size of
  the file on this machine. A recipe may state the memory itself with `"vram_gb": 12` (GiB), which then wins over the
  estimate. If the size of any model file is not known, the estimate is unknown, no server is passed over for memory, and
  the plan says so.

KeepCool does not wait for a busy server while another can take the job: it passes to the next. It waits only when every
server that could take the job is busy, and then on the first of them in the order. A job that no server can ever take
(too little video memory, missing models) fails with the reason, and the plan has said so beforehand.

A recipe of sounds on ComfyUI goes through the list like a picture recipe (memory, models, fallback). A recipe of sounds made by a command of the project uses no server: none is chosen, started or waited for, its plan has no part `servers`, and its run records no server for its items.

**The plan** (`generate plan`) has a part `servers` when the config has a list: for each server in order whether it
answers, whether it is busy and why, which items it would take now, and why it would not take the others. It starts
nothing, and the yes of the person covers the pictures, not the servers. **The run** puts the server that made each
picture in its state (`state.json`, field `server` of each item) and says it in the answer (`made_by`, and `passed_over`
for the servers that were passed over and why). The card of a server on this machine is looked at
before every picture; a server on another machine, which takes a call of ssh, at most every 30 seconds.

**When a server goes away** in the middle of a round (it was stopped, its machine or its tunnel was lost), the pictures
that were not had are sent again, with the same seeds and the same workflows, to the next server that can take them;
the job that was sent to the server that went away is given up, with the reason (it counts against what the yes
covers, like any job that was sent). If only the tunnel to a server on another machine was lost and ComfyUI goes on
running there (KeepCool asks that machine over ssh), the tunnel is opened again and the job is waited for, not given up; if it cannot be opened again (or was
lost too often in the run) while that machine says that ComfyUI runs, the run stops with the job kept and never sends it again: run the same command once the tunnel can be had.
A server that failed is tried again after 30 seconds, so a passing failure (a request that timed out, say) does not
keep it out for the whole run; only a real answer, that it lacks a model or has too little memory, is final for the job.
The job of a run from before the list belongs to the server that the config named then, which the list marks with
`"before": true`, wherever it stands in the order. A server that was taken out of the list while such jobs were open is put back with `servers add NAME --before` (it is
marked by itself when KeepCool still remembers a server of that name and none is marked). Pictures that were had are kept. If no other server can take the job, the run
stops as it always did, and the same command again looks for the job on the server it was sent to.

**Stopping.** Each server that a run started is stopped by the rules that hold for one server: only one that KeepCool
started, only with an empty queue, never one that has jobs of somebody else, and never while a picture of its pass is not
had. `servers status` (and `comfy status` or `remote status` when the config has a list) shows every server in
order: whether it answers, whether it is busy and why, its video memory, and the jobs of KeepCool in its queue.

## The round of sounds

`kc-sound` does for sounds what `kc-generate` does for pictures, with the same commands (`recipe check`, `generate plan`, a yes, `generate run`, `generate redo`, `review open`, `review collect`, `approve store`) and the same rules: nothing is made before a yes, a check only marks, and nothing is approved but by a person in a page.

**Before listening.** The sounds that the checks marked, and those that the reviewer agent asks to redo (it cannot listen: it reads the marks and their measures), are made again with another seed, at most twice for each subject, before the page is opened. The "at_most" that a plan shows is three times its sounds, as for pictures, and what the redoing uses is inside it. For a recipe that has a command of the project, a redo is a new job of that command with a new seed.

**On the page.**

- *Listening copies.* When the page is opened, the audio environment measures each sound and makes a copy brought to -18 LUFS (see "Sounds: measures and listening copies"), once: they are kept in `listening/` in the folder of the round with the SHA-256 of the sound they were made from, and a sound or a target that changed is made again. The page plays the copies, so that a judgement does not depend on how loud a sound is, and says so at the top. The originals are never changed or replaced; where the audio environment is missing, or a copy cannot be fetched, the page plays the original and says that it does. A loop's copy is a WAV, because a lossy encoder adds a little silence at both ends and would make a gap at the seam.
- *Loops.* A sound whose recipe says `loop` is played round and round with Web Audio, from a buffer decoded once and with the loop of the source node on, which has no gap at the seam (the `loop` of an audio element has one in most browsers). The button counts the passes. In a row, a loop is heard twice and the row goes on.
- *Measures and marks.* Next to each sound: its length, its loudness and its true peak, for a voice its pitch (median, the spread in semitones and the voiced fraction), the band its recipe states and who was asked for, and the marks of the checks with the numbers that led to them (the same `measures` that `checks.json` keeps). They are shown to be read while listening; none of them hides or blocks a sound.
- *Almost.* On a sound it is a note ("what should be different?") and not a drawing. After the answers are collected, `python plugin/kc.py generate correct --round <voted round>` makes each such sound again with a new seed, with the same recipe, workflow or command, and adds the note to its prompt (or the words that `--prompt ITEM=WORDS` gives, in English; `--negative` adds to the negative prompt). It is the redo of the plan on a round that was seen, counted in the same "at_most", and it makes the round that corrects the voted one: only those sounds, each next to the one it replaces, which can be played.
- *Series.* If a recipe says `series: N`, the page says how many of the subject are expected and how many are chosen, and does not let more than N be approved. `approve store` keeps the N as one entry of `registry.json` whose `files` has a `series` (a list of `{item, file}`; the entry also has `series`, `items`, and `replaces`, the ids of the series of the same subject that it replaced). A series replaces the earlier series of its subject whole, never sound by sound, and the older entry and its files stay. The one exception is a round made by `generate correct`, which holds only the sounds that were almost right: what is approved there is added to the series of the round it corrects (a member that comes from that round says its `round`), and the page of the correction counts the sounds already approved. The sound that a corrected one replaced is played at the same loudness as the new one. Fewer than N approved are kept as the series they are, and the answer says so under `short`. What an approved sound is, and how it is exported, is under "Exporting approved sounds".

## What is where

| Place | What it holds | In git |
|---|---|---|
| `keepcool/keepcool.json`, `rules.json`, `styles/`, `recipes/`, `workflows/` | the settings, the rules, how pictures are made | yes |
| `keepcool/votes/`, `keepcool/approved/` | what you chose, and the approved pictures | yes |
| `keepcool/rounds/`, `keepcool/generated/` | working copies, which can be cleaned | no |
| `.keepcool` in your home folder | this machine: approved commands, open pages, where ComfyUI is (one server, or a list in an order of priority), what was started and the tunnels | never |

## Layout of this repository

| Path | What it holds |
|---|---|
| `.claude-plugin/marketplace.json` | the marketplace that lists the plugin, so the repository installs as is |
| `plugin/` | the plugin: manifest, skills (`kc-*`), agents, scripts and pages |
| `plugin/audiolab/` | the audio program (sound measures, listening copies, the checks on sounds, the export of sounds); runs in its own environment |
| `tests/` | automated tests |

## Requirements

Python 3.10 or newer. The core uses the standard library only. Pixel art uses
Pillow and NumPy, put in a folder of their own only after your yes; sounds use
NumPy, SciPy, soundfile and pyloudnorm, in another folder of their own, also after your yes.

## Tests

```
python -m unittest discover -s tests -t .
```

The same tests, several files at the same time (three or four minutes instead of ten):

```
python -m tests.parallel
```

The tests that run the audio program itself (`tests/test_audiolab.py`, `tests/test_soundchecks.py`, `tests/test_audioexport.py`) need NumPy, SciPy,
soundfile and pyloudnorm and are skipped without them; run them with the Python of the audio environment, for example
`python -m unittest tests.test_audiolab tests.test_soundchecks` with the interpreter that `audio status` names.

## License

[MIT](LICENSE). KeepCool talks to ComfyUI (GPL-3.0) over the network and
contains none of its code. Pillow (MIT-CMU) and NumPy (BSD-3-Clause) are
installed from PyPI and are not part of this repository; neither are models,
each of which has a licence of its own that is shown before a download.
