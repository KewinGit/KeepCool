---
name: kc-setup
description: Use when a project starts with KeepCool, when the person asks to set it up, to choose starter rules, or to free disk space taken by old rounds. Makes the keepcool folder of the project, offers the starter rules, and deletes rounds that are done with, only after a yes.
---

# KeepCool setup

Speak with the person in their own language. Every command prints JSON for you to read; a failure is one line on stderr, and you tell the person what it says and what to do. Use `python3` where `python` is missing.

## 1. Set up the project

Run it from the project folder, with `--language it` or `--language en` (the person's language, or the one they ask for):

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup create --project . --language en
```

It makes only what is needed: `keepcool/keepcool.json`, `keepcool/rules.json` and `keepcool/.gitignore` (which keeps the rounds out of git), and lists the project on this machine. Running it again changes nothing.

Say what was made and what was there already (`made`, `already`), and read out any `notes`. Say that image generation is off. If it fails, nothing was written: say why.

## 2. Starter rules

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup starter --project .
```

Show the rules (`text`) in the person's language, as a short list, leaving out those already `accepted`. Ask which they want. Then, for each chosen key:

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup accept --project . --rule KEY --rule OTHER-KEY
```

Accept only what the person chose. Nothing chosen is fine.

## 3. Style guide

If the project has a style guide, say it can be imported later. Do not import it now.

## 4. Old rounds

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup weight --project .
```

Tell the person how much the rounds take. If some have `cleanable` true, list them with their size in a readable unit (`bytes`) and say they can be deleted: the votes stay in the project, only the copies of the pictures go. Ask for a yes. Delete only after a yes, and only the rounds the person agreed to:

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup clean --project . --round NAME --round OTHER-NAME
```

If `leftovers` is more than 0, say that some files could not be deleted yet and the next cleaning will retry.

## Never

- Never delete, move or edit anything in `keepcool/rounds` yourself: only `setup clean`, and only after a yes.
- Never clean a round that `weight` does not show as cleanable, and never ask the person to override it; `why_not` says why it stays.
- Never accept a starter rule the person did not choose.
- Never open a window or a browser.
