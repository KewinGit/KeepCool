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
| `kc-fix` | correct one picture: mark what is wrong with a box or a line, then only that part is drawn again (or the code that made it is corrected), shown next to what it was |

Claude Code drives it: install the plugin, open your project and ask, for
example, "judge the icons in `out/icons`". The pages are served only on your
machine. ComfyUI is optional, and needed only to generate. It may run on
another machine that you reach with ssh (`python plugin/kc.py remote config ...`):
KeepCool starts it there, reaches it through a tunnel, and downloads its models
there. If that machine runs Windows, somebody must be logged in on it.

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
the fundamental frequency (YIN: median, 10th and 90th percentile in Hz, and the
voiced fraction); that is off by default because it is slower. A file that cannot
be read is a problem of that file in the answer, and the others are still measured.

The defaults, all of them settings (`--settings '{"target_lufs": -16}'`; `audio
defaults` lists them with their meaning):

| Measure | Default |
|---|---|
| integrated loudness | defined from 0.4 s; a shorter sound has the active RMS only |
| active RMS | 10 ms frames within 30 dB of the loudest frame |
| silence | samples under -60 dBFS (the loudest channel), runs of at least 100 ms |
| clipping | samples at or above 0.999 of full scale, longest run of consecutive ones |
| pitch | YIN, 50 to 1000 Hz, voiced when the normalised difference is under 0.15 |
| longest file read | 600 s (a small compressed file can hold hours) |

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

## What is where

| Place | What it holds | In git |
|---|---|---|
| `keepcool/keepcool.json`, `rules.json`, `styles/`, `recipes/`, `workflows/` | the settings, the rules, how pictures are made | yes |
| `keepcool/votes/`, `keepcool/approved/` | what you chose, and the approved pictures | yes |
| `keepcool/rounds/`, `keepcool/generated/` | working copies, which can be cleaned | no |
| `.keepcool` in your home folder | this machine: approved commands, open pages, where ComfyUI is | never |

## Layout of this repository

| Path | What it holds |
|---|---|
| `.claude-plugin/marketplace.json` | the marketplace that lists the plugin, so the repository installs as is |
| `plugin/` | the plugin: manifest, skills (`kc-*`), agents, scripts and pages |
| `plugin/audiolab/` | the audio program (sound measures, listening copies); runs in its own environment |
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

## License

[MIT](LICENSE). KeepCool talks to ComfyUI (GPL-3.0) over the network and
contains none of its code. Pillow (MIT-CMU) and NumPy (BSD-3-Clause) are
installed from PyPI and are not part of this repository; neither are models,
each of which has a licence of its own that is shown before a download.
