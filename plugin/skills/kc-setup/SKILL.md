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

Accept only what the person chose. Nothing chosen is fine. Three of the starter rules, the ones about animations (`frames-silhouette-jump`, `frames-colours`, `frames-stray-pixels`), have `"default": true`: they are checks of KeepCool itself that hold in every project that has no rule with their key, so they show as `accepted` without being taken, and `in_rules` says whether the project has a rule of its own for them. Do not offer them as new. Accepting one writes it into `rules.json`, which is how a project changes its thresholds (the rule's `with`) or switches it off (retire the rule). They look at the frames of animations and need the pixel art environment (the section on pixel art below); without it they are "not run" and the rest goes on.

## 3. Style guide

If the project has a style guide with rules in it, its rules can be imported, once. Read the guide, and write what you understood in a JSON file outside the project:

```
{"guide": "docs/style.md", "section": "Rules", "rules": [{"text": "One flower per picture.", "scope": {"level": "project"}, "acts": {"as": "guidance"}, "defect": "two objects"}]}
```

- "section" is the heading of the chapter that holds only rules. That chapter becomes a line that points to the readable rules. Leave "section" out if the rules are mixed with other things: then the guide is not touched.
- One entry for each rule, in the words of the guide. Invent nothing, and leave out what is description, palette or story.
- "scope": `{"level": "project"}`, or `"style"`, `"family"`, `"subject"` with a `"name"`. "acts": `{"as": "guidance"}`, or `{"as": "prompt", "prompt": "...", "negative": "..."}` with English words for what a generator draws. "defect": the short name of what the rule prevents.

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" guide show --project . --document FILE
```

Show the person the whole list of rules, what is in `same_defect` (a rule like it is there already), and what would leave the guide (`leaves_the_guide`). If some text there is not in any rule, say so: it would only stay in the copy. Ask for one yes to the whole list. After a yes:

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" guide import --project . --document FILE
```

Say how many rules came in, where they can be read (`readable`) and where the copy of the guide is (`copy`). Old votes are not imported.

## 4. Old rounds

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup weight --project .
```

Tell the person how much the rounds take. If some have `cleanable` true, list them with their size in a readable unit (`bytes`) and say they can be deleted: the votes stay in the project, only the copies of the pictures go. Ask for a yes. Delete only after a yes, and only the rounds the person agreed to:

```
python "${CLAUDE_PLUGIN_ROOT}/kc.py" setup clean --project . --round NAME --round OTHER-NAME
```

If `weight` says that an interrupted cleaning left rounds aside, run `setup clean --project .` with no `--round`: it only puts them back. The answer has `put_back`, the rounds that were put back (tell the person they are there again), and `not_put_back`, those that could not be: for each of them a round of the same name is there already, or a program holds its files. Say which they are and that nothing was lost: they stay aside, hidden, until the person decides (look at both folders, or close what holds the files) and a cleaning is run again, and `weight` will go on saying so until then. Do not delete them. A round is cleanable 30 days after it was voted: if the person wants the room back earlier, say that a correction or a retouch starts from the copies that go away, and after a yes give both commands `--days <number>`. If `leftovers` is more than 0 and `not_put_back` is empty, some files could not be deleted yet and the next cleaning will retry.

## 5. Image generation (only if the person wants it)

Do this only when the person says the project should draw pictures with ComfyUI, or asks for it. If they do not, say nothing about it beyond "image generation is off".

1. Recognise ComfyUI: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" comfy status`. It says whether a server answers at the address of this machine, who started it, its queue and the load of the graphics card. If one answers, there is nothing to write down. If not, it says what it could not find.
2. If KeepCool cannot start ComfyUI by itself (it knows Comfy Desktop 1 on Windows, Comfy Desktop 2 on Windows, macOS and Linux, and a comfy-cli workspace, and starts their server without opening the app; when it cannot, the error of `comfy status` says why each one it found was not used), ask for what is needed and write it in the config of this machine: the address of a ComfyUI that is running already, `python "${CLAUDE_PLUGIN_ROOT}/kc.py" comfy config --address http://127.0.0.1:8188`, or the command that starts it, as a list of arguments, `python "${CLAUDE_PLUGIN_ROOT}/kc.py" comfy config --start-command '["python", "main.py", "--port", "8188"]'`. Only an address on this machine is taken. The command is the person's own: it is never taken from a file of a project. `--wait-above-gpu-percent` and `--wait-below-free-vram-mb` say when to wait for a graphics card that another program is using. Then run `comfy status` again.
3. The models. The folder where ComfyUI keeps them is not known by itself: ask for it, and write it once with `python "${CLAUDE_PLUGIN_ROOT}/kc.py" comfy config --models-folder FOLDER`. A starter model is offered: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" models starter` lists them, with their licences; the person chooses, and `python "${CLAUDE_PLUGIN_ROOT}/kc.py" models add --starter KEY` puts the chosen one in the list of the project. Then `python "${CLAUDE_PLUGIN_ROOT}/kc.py" models list` says what is there and what is left to download.
4. Download only after a yes. Show, for each model to fetch, its weight and its licence (a licence that is not for commercial use, or that is not known, comes with its warning), and wait for the yes. Then `python "${CLAUDE_PLUGIN_ROOT}/kc.py" models download --file FILE --yes-to FILE=BYTES`, with the name and the exact size that were shown. What comes back says what was downloaded and what failed. When it is set up, the kc-generate skill takes over: a recipe, a plan, a yes, and the drawing.
5. ComfyUI on another machine: only when ComfyUI and the graphics card are on another machine that this one reaches with ssh (a key, no password). ComfyUI has no password, so it stays on 127.0.0.1 over there and is reached through an ssh tunnel; KeepCool must be on both machines. Ask for the ssh host (a name, or user@name), the paths of Python and of kc.py there, the port of ComfyUI there and the system (windows or posix), and write them once, on this machine only: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" remote config --host HOST --python PATH --kc PATH --port 8188 --local-port 8188 --system windows` (it also sets the address of ComfyUI to the end of the tunnel). `remote status` says whether ssh gets in, whether kc.py answers there and whether the tunnel stands. `remote start` starts ComfyUI there and opens the tunnel, `remote stop` stops the server there (only one that KeepCool started, with an empty queue) and closes the tunnel; it leaves the tunnel open only when a run on this machine is drawing or the server there has jobs, and in every other case (the other machine cannot be reached, or has no server that KeepCool started) it closes the tunnel and says in `server` what happened there. Tell the person what `server` says. A tunnel that was opened for a host that was later changed is closed by `remote start` or `remote stop`. A run that draws from this machine is known on this machine only: a `comfy stop` typed on the other machine does not know of it and may stop the server between two pictures. The run then stops with a message that the server cannot be reached, and the same command run again goes on from the pictures that are missing. kc-generate does start and stop by itself. The models are downloaded over there: `remote models list --project .` and `remote models download --project . --file FILE --yes-to FILE=BYTES`, with the same yes as in item 4; the models folder there is written there with `comfy config --models-folder`.
6. A second server, or a second machine: only when the person wants more than one ComfyUI, in an order of priority (the first that is free, has the models and has enough video memory takes a job; the next takes it if that one is busy, off and cannot be started, or goes away). Look at what is there: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" servers list` and `servers status`. Ask what is new and write it once, on this machine only (never in a file of a project): another ComfyUI on this machine, `python "${CLAUDE_PLUGIN_ROOT}/kc.py" servers add NAME --address http://127.0.0.1:PORT [--start-command '[...]']`; another machine, `python "${CLAUDE_PLUGIN_ROOT}/kc.py" servers add NAME --host HOST --python PATH --kc PATH --system windows|posix [--port 8188] [--local-port PORT]`, with the same answers as in item 5 (ssh with a key, KeepCool over there). NAME is letters, digits, `-` and `_`; `--position N` puts it elsewhere than at the end, and `servers move NAME --to N` changes the order later. Each machine needs a port of its own for its tunnel on this one (the command picks a free one if `--local-port` is left out; two servers cannot share a port, and the config is refused if they do). A server that is the only one of a config written before is kept as the first, as `comfyui` or `remote`. `--wait-above-gpu-percent` and `--wait-below-free-vram-mb` give that server limits of its own for when it counts as busy. Then `servers status` shows each server in order: whether it answers, whether it is busy and why, its video memory, and KeepCool's own jobs in its queue. A recipe that needs a known amount of video memory says it with `"vram_gb"`; without it KeepCool estimates it from the largest model file that the workflow loads plus 1 GiB, from the `bytes` of the models in `keepcool.json`, and does not keep a job off a server for memory if a size is not known. The models are downloaded on each machine that needs them, by the KeepCool of that machine (`python kc.py models ...` run there); `remote models` works on the single remote of a config without a list. `servers remove NAME` takes one out, and refuses while KeepCool's own server of that name still runs: `servers stop NAME` first.

## 6. Pixel art (only if the person wants it)

Do this only when the person wants pictures made small as pixel art (their pictures are large and the game wants small ones), or asks for it. If they do not, say nothing about it.

1. See where it stands: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" pixel status`. It says whether the chain can run and with which Python, and if not, why not.
2. If it cannot run, ask: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" pixel setup` installs nothing and says what would be installed (Pillow and numpy, from pypi.org, checked by hash), about how much it downloads and weighs on the disk, and where (a folder of its own in the .keepcool folder of the person: the Python of the machine is never touched). Tell the person that in plain words and ask for a yes. After the yes, run `python "${CLAUDE_PLUGIN_ROOT}/kc.py" pixel setup --yes`. If the person has a Python with both libraries already, `pixel use --python PATH` uses it instead.
3. The settings are written by you, in the style (or a recipe) of the project, as a `"pixel"` part: a size, and which steps are on. Ask for the size of the small pictures and what should be done (take away the background, keep the subject, reduce, limit the colours, clean). Nothing is made small until a step is on. The whole part, at the top level of a style file, next to its "prompt" (change what the person asked for; a step that is left out or false is off; the size has a "width", a "height" or both; the anchor is "bottom", "center" or "top"):

   ```
   "pixel": {"size": {"height": 32}, "margin": 1, "anchor": "bottom",
             "steps": {"background": true, "subject": true, "reduce": {"method": "dominant"},
                       "palette": {"count": 16}, "clean": {"isolated": true}}}
   ```

   "palette" may have "colours" instead of "count": the exact colours, as "#rrggbb". In "clean", "outline": "darker" adds a dark outline. The background step takes away a plain background only: ask for one in the prompt ("plain solid background"); where the background is not plain the picture is left as it is and the answer says so.
4. To choose how a picture is made small, open the page that puts the same pictures through every method: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" methods open --project . --style <style> [--family <family>] (--round <round> | --in <a large picture>)` (`--in` may be repeated; `--most` limits the pictures, 6 by default). It says where the page is (`url`) and which pictures a method refused: give the address, never open it yourself. The person touches a picture to choose its method, for the family or for the whole style, or says that none is good. When it is answered (the start of a session says so) collect it with `methods collect`: the choice is kept in the style, and you are told the note and the next step (`next`, like `pixel again --round`, if the pictures came from a round and can be made again; otherwise `why_no_next` says why: tell the person). If `overridden` is there, another setting wins over the choice: say which. If `methods open` refuses because the reduce step is off, turn it on in the style (item 3) and open again. `pixel choose --style <style> --method <method> [--family <family>]` is for a method the person names in words; `pixel methods` lists the methods.
5. From then on the kc-generate skill makes each picture small as it is drawn, and `pixel again` makes a round small once more.

## Never

- Never delete, move or edit anything in `keepcool/rounds` yourself: only `setup clean`, and only after a yes, and never a round that `weight` does not show as cleanable (`why_not` says why it stays).
- Never accept a starter rule the person did not choose, and never import a guide without a yes to the list.
- Never download a model without a yes to its weight and licence, and never put a start command from a file of a project in the config of the machine.
- Never install the pixel art environment without a yes to what `pixel setup` said, and never choose a method for the person.
- Never open a window or a browser.
