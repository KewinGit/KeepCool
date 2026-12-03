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
| `kc-setup` | set up a project: starter rules, rules taken from a style guide, old rounds to clean, ComfyUI |
| `kc-review` | make a round of images, sounds, sequences or scenes, judge it in a local page, carry what was approved into the product |
| `kc-learn` | turn repeated rejections into a proposed rule, which counts only after you confirm it in its page |
| `kc-generate` | draw a family of images with ComfyUI from a recipe: a plan, your yes, a round to judge, the redoing of what did not pass |
| `kc-fix` | correct one picture: mark what is wrong with a box or a line, then only that part is drawn again (or the code that made it is corrected), shown next to what it was |

Claude Code drives it: install the plugin, open your project and ask, for
example, "judge the icons in `out/icons`". The pages are served only on your
machine. ComfyUI is optional, and needed only to generate. It may run on another machine that you reach with ssh (`python plugin/kc.py remote config ...`): KeepCool starts it there and reaches it through a tunnel, and downloads its models there.

## Install from a local clone

```
claude plugin marketplace add /path/to/this/clone
claude plugin install keepcool@keepcool
```

## Layout

| Path | What it holds |
|---|---|
| `.claude-plugin/marketplace.json` | the marketplace that lists the plugin, so the repository installs as is |
| `plugin/` | the plugin: manifest, skills (`kc-*`), agents, scripts and pages |
| `tests/` | automated tests |

## Requirements

Python 3.10 or newer. The core uses the standard library only.

## Tests

```
python -m unittest discover -s tests -t .
```

## License

[MIT](LICENSE). KeepCool talks to ComfyUI over the network and contains none
of its code. Models are never part of this repository.
