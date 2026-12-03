# KeepCool

A Claude Code plugin that keeps a project's images consistent with its style.
It takes images that already exist, or generates them with ComfyUI, lets you
pick and reject them in a local page, and turns repeated rejections into rules
you confirm.

> **Status: early development.** The repository holds the plugin skeleton only;
> the skills are not written yet.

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
