---
name: kc-generate
description: "Use when the person asks for new pictures of a recipe, or when the work needs a picture that is missing and the project draws with ComfyUI: it checks the recipe and the models, shows the plan (how many pictures, how long, what changed) and waits for a yes before it uses the graphics card, hands the long drawing to the kc-painter agent, and goes on with kc-review. Also for a first recipe and style in a project that has none."
---

# kc-generate: draw with ComfyUI, after a yes

Speak with the person in the person's language. Every command below prints JSON that you read, or one line that starts with "keepcool:" when it fails: tell the person what that line says, in their words. Commands are run from the project folder as `python "${CLAUDE_PLUGIN_ROOT}/kc.py" ...` (use `python3` where `python` is missing); `--project <folder>` says another folder.

ComfyUI and the models come from the kc-setup skill. If `comfy status` shows that nothing is set up, or the project has no `keepcool/` folder, say so and use kc-setup first (its section on image generation); do not go on without them.

## When a project has no recipe yet

A recipe says what to draw. It is a file in `keepcool/recipes/`, a style one in `keepcool/styles/`. Ask the person what the pictures are (the family, a few subjects, the look), then write the two files and check them. A short template:

```
keepcool/styles/flat.json
{"format": "keepcool/style", "version": 1,
 "prompt": "flat colours, thick outline, plain background", "negative": "photo, blurry, text", "parameters": {"width": 1024, "height": 1024, "steps": 30, "cfg": 7}}

keepcool/recipes/potions.json
{"format": "keepcool/recipe", "version": 1,
 "family": "potions", "style": "flat", "workflow": "text-to-image",
 "subjects": [{"name": "red potion", "prompt": "a red potion in a glass bottle"}, {"name": "blue potion", "prompt": "a blue potion in a glass bottle"}],
 "seeds": {"from": 1, "count": 4},
 "parameters": {"checkpoint": "<the file name of a checkpoint that models list shows>", "sampler": "dpmpp_2m", "scheduler": "karras"}}
```

The workflow `text-to-image` comes with the plugin; `retouch` too. Words in English draw best. Never invent the file name of a checkpoint: take it from `models list` (if that is empty, `models starter` and `models add --starter KEY` put a model in the list of the project, and it finds one that is on the disk already). The names of the subjects are what the person reads in the pages: write them in their language, and the prompts in English. A style or a subject may differ from the recipe (the narrowest wins), and the active rules of the project add their words to the prompts by themselves.

## When the recipe makes sounds

Use the kc-sound skill: it does for sounds what this one does for pictures (the plan with its yes, the redoing of what is marked before anybody listens, the page, and what comes after it). What follows is what the recipe of a sound says.

A recipe whose workflow saves sounds is a recipe of sounds, which may say what kind of sound it makes: `"genre"` (`music`, `effect`, `voice` or `ambience`), `"class"` (a name of the project's own for a sort of sounds, such as `impact` or `ui`, that rules can be limited to), `"duration"` in seconds, `"loop"` (true or false), `"loudness"` in LUFS and `"series"` (a whole number: that many variants of a subject are approved together), on the recipe or on a subject (on a recipe of pictures those names are the project's own), in version 2 of the recipe format; a series needs at least that many seeds. Its workflow is `music` (ACE-Step 1.5; `parameters`: `bpm`, `key`, `time_signature`, `lyrics`, `language`, `variant` `sft` or `turbo`) or `sound-effect` (Stable Audio Open). The plan and the run are the same as for pictures; the rules that add words to prompts reach a sound only if they name the kind `audio` (and, if they list genres or classes, the genre and the class of the recipe): a rule of pictures never does. If `recipe check` says that a model file is missing, say which file and which folder of the models folder of ComfyUI it goes in; for Stable Audio Open the person accepts the licence on its page and puts the file there themselves, and nothing downloads it. The README, section "Generating sounds with ComfyUI", has the models and an example of each. A voice (a character's voice made by a command of the project) is kc-sound's: it has its own `voice` field.

A recipe of sounds may instead say `"generator": {"command": "<name>"}` in place of `"workflow"`: the sounds are then made by a command of the project that `keepcool.json` declares, one run for each sound, with no server and no model files. The command runs only after the person approved its exact line (`trust`): the plan says if it is not approved yet, and if it is not, ask the person to approve it as for the commands of the checks, and never run it yourself. What the command is given and must give back (a JSON job, one sound, a `provenance.json`, an error by its exit code) is in the README, section "Sounds made by a command of the project". A job that fails is told with its message and the others go on. Every sound should say where it came from (its `provenance`, and for a command or a folder its layers: each made or taken, with source and licence, and for a taken one file and address too; a command also says its seed): the check `sound-provenance` marks the ones that do not, and only marks.

## Drawing

1. Check the recipe: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" recipe check <recipe>`. Exit code 1 lists everything wrong; fix it (it is the files of the project) or tell the person, and do not go on with problems.
2. Check the models: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" models list`. If a model of the recipe is missing, downloading it needs the yes that the models command describes: show its weight and its licence, and wait for the yes (see kc-setup). Never download without it.
3. Make the plan: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" generate plan --recipe <recipe>`. It names the subjects that have no approved picture yet; `--subject <name>` (repeat it) chooses subjects and `--all` takes those that have one as well; `--kind choose|verdict|explore` is the kind of the round (choose among tries, verdict yes or no, explore for a direction); `--label "<few words>"` names the plan; `--no-compare` leaves out the pictures drawn again to compare (below). It draws nothing and starts nothing; it asks a server only its version, if one is running (with a list of servers, it asks each how it is: see "Several servers" below). If it says that there is nothing to draw, say so.
4. Show the person the plan in a few plain lines, in their words: how many pictures ("images"), at most how many with the redoing ("at_most"), how long ("estimate": "unknown" if it has no earlier rounds to go by), what changed since the last round ("changes"), which rules add words ("rules"), which models are missing ("models"), and what is drawn again to compare ("compare", below). Look at `comfy status` too: if another program keeps the graphics card busy, say that the drawing will wait for it, and may stop after some minutes of waiting and be taken up later. No table, no list of every picture.
5. The drawing uses the graphics card: wait for a yes to exactly these numbers. A yes to another number, or to what the plan did not show, is not a yes. If the person wants other things, make a new plan and show that.
6. After the yes, hand the long work to the kc-painter agent: tell it the folder of the project, the id of the plan, the number of images that was said yes to, and the path of `kc.py`. It runs `generate run --plan <id> --images <number>` and answers with a short report. If the command refuses because the plan is not what would be drawn now (something changed since it was shown), make a new plan and ask again.
7. Tell the person what the report says: the round, how many were made, what failed and why, and what the pixel art chain did if it is on (below). A round exists even if some pictures failed. If nothing was made, say why, and do not make a round of nothing.
8. Go on with the kc-review skill from its step 2 (rules, checks, the kc-reviewer agent, redoing, page). Redoing what does not pass is at most twice for each subject, with `generate redo`, inside the yes that was given: the plan already says the most it may take. Never open a page before kc-review says so.
9. When the round is done (the page is open and nothing more will be redone), stop ComfyUI if this run started it: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" comfy stop`. It refuses while the queue has anything in it, and it never stops a server that somebody else started. Say so if it was left running. When the server is on another machine, the run is known on this machine only: do not run `comfy stop` on the other machine while pictures are being drawn from here, because it cannot tell and may stop the server between two pictures (the run then stops, and running the same command again goes on from the pictures that are missing).

## When the model, the workflow or ComfyUI changed

If the plan has a `"compare"` part, something that draws the approved pictures of the family is not what drew them: `"changed"` says which model files, which workflow, which version of ComfyUI. The plan then starts with a few of those approved pictures (`"pictures"`; the latest, two for the family or one for each style, at most 8 in a run), to be drawn again with the same seed, words and parameters and shown next to the old ones. They are part of "images", so the yes covers them. Tell the person in plain words what changed and which pictures would be drawn again, and that they can decline: then make the plan again with `--no-compare`. A picture drawn again is not redone with other words or another seed, and what the person decides about the change is for the round, not for this step: the page asks it once (kc-review says how). If the plan notes that ComfyUI was not running, its version was not compared: `comfy start` and a new plan compare it too.

What a person decided is kept per combination (the fingerprints of the model files, the workflow and the version of ComfyUI) in `keepcool/combinations.json`. A combination that was kept is not proposed again; a later change is compared again with the approved pictures, as ever. One that was rejected is not proposed again either, and a plan that would draw with it says so in its "notes" (the date and the round where it was rejected; if ComfyUI is not running, or a model file cannot be read here, the note says it may be that combination, and `comfy start` plus a new plan lets KeepCool tell): tell the person that line, and go on, because KeepCool never blocks a drawing. `--no-compare` only skips the pictures to compare for that run and records nothing.

## Pixel art

If the style or the recipe has a `"pixel"` part with a step turned on (the steps are background, subject, reduce, palette and clean; a size alone turns nothing on), each picture that is drawn is also made small: the drawn picture is kept as the large one, and the small one is what the person is shown. Nothing else changes when it is off. The chain runs once after the last picture of a pass is drawn, so the graphics card is free, and before the round is made.

- The plan says it if the environment of the chain is not set up on this machine ("pixel art is on for this recipe ..."): tell the person, and offer the pixel art section of kc-setup. Without it the drawing still goes on and the round has the pictures as drawn.
- A project command inside a step runs only if the person approved it (`python "${CLAUDE_PLUGIN_ROOT}/kc.py" trust`); if not, the pictures stay as drawn and the report says so.
- The report has a "pixel" part: how many pictures were made small ("made"), which were not and why ("refused", each with its item), and what the chain warned of ("warnings"). Tell the person in plain words: a picture that was refused (for example a grid that is not found) is in the round as it was drawn, large, and no picture is lost. Offer the redoing only if the person wants another picture, not for this.
- To make the pictures of a round small again without drawing anything (the settings or the method changed, or the environment was set up after the drawing): `python "${CLAUDE_PLUGIN_ROOT}/kc.py" pixel again --round <round> [--method <method>]`. It makes a new round with the same items from their large pictures, and leaves the old round as it was. It is a plain new round, not one that replaces the old. Tell the person its name and what it refused.
- If the person wants another method (the small pictures come out too soft, or too hard), do not guess: open the page that compares them, `python "${CLAUDE_PLUGIN_ROOT}/kc.py" methods open --project . --style <style> --family <family> --round <round>`, give the address, and when it is answered collect it with `methods collect`. If a method was chosen, `pixel again --round <round>` makes the round again with it, as `methods collect` says.
- Redoing passes the redone pictures through the chain too, and the items that are not redone keep both of their pictures.

## Redoing

`python "${CLAUDE_PLUGIN_ROOT}/kc.py" generate redo --round <round> --redone "<item>=<why>" [--how "<item>=<what>"] [--prompt "<item>=<words to add>"] [--negative "<item>=<words to add>"] [--new-seed <item>]` draws again only those items of a round that nobody has seen. Each item needs at least one change (words added to the prompt, words added to the negative prompt, or a new seed), because the same words and the same seed draw the same picture. The rest of the round comes over as it was, and the round it makes takes the place of the first, which the page shows as the versions that were redone. The recipe and the workflow must be as they were: if they changed, make a plan for the recipe as it is now. Hand it to the kc-painter agent the same way.

If a person marked a picture as almost right in a round that was drawn here, correcting it does not need another yes, because the correction is part of the work they asked for: use the retouch workflow if the recipe has one for the marked area, and otherwise words or a new seed. Say how many pictures that takes.

## If it stops

`generate run` and `generate redo` can be stopped (Ctrl-C, the session ending, a power cut) and run again with the same arguments: what was made is kept, and what was waiting is made. The picture that was being drawn when the power went is not made again by this: its job was sent, so it is looked for, and if ComfyUI forgot it (a server that starts again knows no job) only a new plan, with a new yes, draws it. Say so, and run it again when the person wants it. If the card is busy it waits, and it says why when it gives up.

A picture whose job was sent is never drawn again for the same yes. If it could not be fetched, the result names it in "not_had" and says in "to_go_on" what helps: first the same command again, which only looks for it (when it is found the round is made again with it), and then a new plan, which needs a new yes.

## Several servers

If the machine config lists servers (`servers list`), the plan has a `servers` part: for each server in order whether it answers, whether it is busy and why, which items it would take now (`takes`), which it would wait for because every server that could take them is busy (`waits`), and why it would not take others (`why_not`); `unplaced` are items that no server can take, each with the reason (too little video memory, missing models), and `memory` says how much video memory the jobs are estimated to need and from what (the recipe's `vram_gb`, or the largest model file plus 1 GiB, or unknown when the size of a model is not known: then no server is passed over for memory). Tell the person in a line or two which server would draw and why not another; the yes covers the pictures, not the servers. In the report, `made_by` says which server made which pictures and `passed_over` which servers were passed over and why. If a server goes away in the middle, the pictures that were not had go to the next server with the same seeds, and the report says so; when none can take them the run stops, and the same command again goes on. Stopping at the end: the report's `server.servers` says, for each server this run started, whether it was stopped; one that was kept is stopped with `servers stop NAME` when the round is done, by the same rules as `comfy stop`.

## Never

- Never draw without a yes to the plan that was shown, and never with another number of images.
- Never change a recipe, a style or a rule to make a plan pass; tell the person what is wrong.
- Never download a model without the yes of the models command, and never start a second ComfyUI.
- Never approve anything, and never open a window or a browser.
