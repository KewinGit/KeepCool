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

## What you approve, and what that covers

A project can name commands: to draw its pictures, check them, or carry an
approved one into the product. A command runs only after you approved its
exact line on a local page, and is asked again when the line changes.

**An approval covers the line, not the scripts it starts.** If you open a
project made by somebody else, read those scripts before you approve a line
that runs them.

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
| `tests/` | automated tests |

## Requirements

Python 3.10 or newer. The core uses the standard library only. Pixel art uses
Pillow and NumPy, put in a folder of their own only after your yes.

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
