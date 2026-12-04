---
name: kc-review
description: Use when the person has to look at pictures, animations or sounds of a project and choose or reject them, to open the page of a round and give its address; also when a person says they have answered a page, or a session starts with a note that answers are waiting, to collect them and act on what was asked.
---

# kc-review: a page for the person to judge a round, and what comes back from it

Speak with the person in the person's language. Every command below prints JSON that you read, or one line that starts with "keepcool:" when it fails: tell the person what that line says, in their words.

The commands are run from the project folder, as `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review ...` (use `python3` where `python` is missing). `--project <folder>` says another folder.

## Opening a page

1. Make or pick the round. If the person named one, or one was just made, use it. Otherwise make it: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" round --kind choose --family <what the pictures are of, as icons or potions> --folder <folder with the files>` (or `--source <name>` for a source declared in keepcool.json). Use `--kind choose` to choose among several tries, `verdict` to ask yes or no about finished things (most animations), and `explore` to find a direction, where nothing is approved (and for sounds). The command says the name of the round. An animation may have a parts file (optional, provided by the project, never guessed): the parts and named points of each frame, as the "keepcool/parts" format describes in the docstring of `${CLAUDE_PLUGIN_ROOT}/keepcool/parts.py`. In sources.json the animation item says `"parts": "<file>"`; without sources.json the file is `parts.json` in the folder of the numbered frames. The round is refused, naming the item, if it has another number of frames than the animation or a size that is not the frame's.
2. See what holds for it: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" check --round <round> --rules`. An empty list means the project has no active rule for this round: go to step 7. So does a list of only rules with `"default": true` (the checks of KeepCool that are on by default) when `pixel status` says the environment is not ready: they cannot run, and the reviewer is not started for them. Otherwise steps 3 to 6 are done before the person sees anything.
3. Approve the commands of the checks. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" trust list` says the state of each command. For a command used by a rule that acts as a check and that is "new", run `python "${CLAUDE_PLUGIN_ROOT}/kc.py" trust ask` in the background (it stays up until the person answers), give the person the address on its first line, and wait until they say they have answered; then run `trust list` again. Only a person approves a command: never run one that is not approved, and never work around a "no". What stays unapproved is simply not checked, and you say so.
4. Run the checks: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" check --round <round>`. It prints what each check found. It runs the checks of the commands of the project and those of KeepCool itself on the animations (silhouette jumps, colours, stray pixels, and mirror and ground when a rule declares them; also part-disappears, part-jump, parts-detached, part-colour, part-flip and point-distance where a rule turns them on, which need the parts file of the animation and say, in the problem of the entry, which animations had none or had parts that do not fit their frames), which need no approval; the first three are on by default. Exit code 1 means a check did not come out ("not approved", "failed", "missing" or "not run"): note which, and go on. A check of KeepCool that is on by default and needs the pixel art environment, which is not set up here, does not make the exit code 1: one line on stderr says that they did not run, and you do not repeat it to the person; offer the setup (kc-setup, pixel art) only if they want pixel art checks. One the project took itself that cannot run is a failure like any other.
5. Start the `kc-reviewer` agent on the round, telling it the folder of the project, the name of the round and the path of `kc.py`. It looks at every picture against the rules and answers with a list: item, rule, what is wrong, where (frame).
6. Redo what does not pass, from the list of the agent and the marks of the checks, at most twice for each subject. `round.json` of the round says in "redone" which subjects were redone and how many passes each had: a subject with two passes is not redone again, it is shown as it is, with its mark.
   1. Correct what makes the picture, by the rules of the project. If the project draws it with code, change that code the way the project's own instructions say it is changed. Do nothing with git: no commit, no branch, no stash.
   2. Make the new round with the same kind and source, saying which round it takes the place of and, for each item redone, why (the rule and what was wrong, in a line) and, if useful, how: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" round --kind <kind> --source <name> --replaces <round> --redone "<item>=<why>" --how "<item>=<what was done>"` (`--redone` and `--how` can be repeated). Only a round that nobody has seen can be replaced; the command refuses the others.
   3. With the new round, go back to steps 4 and 5 once more. After that, whatever still does not pass is shown as it is.
7. Open its page: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review open --round <round> --title "<a short title>"`, with `--lead "<one line that says what is asked>"` if it helps. It answers with `{"url", "id", "page_file"}`. The page shows the marks of the checks and, closed, the versions that were redone.
8. Give the person the address, and stop there. Say how many pictures were redone before they came (the entries in "redone" of the round) and how many still carry a mark. If the reviewer found something that was not redone, say it in one line for each: the page shows only the marks of the checks. If a rule cannot be met by what draws the pictures (a transparent background asked of ComfyUI), say that the rule may be limited to the families that can. In a round of kind choose, say how to approve: a touch likes, a second one rejects, the pencil marks what is almost right, and the next screen is where the approved ones are picked among the liked. Say that the page stays alive for three days (nothing has to be closed: its server ends by itself), also if this session ends, and that they can answer whenever they like. Ask them to tell you when they have sent it.
9. If the round has been opened already and its page is alive, the same address comes back: give it again. If the command refuses (the round was voted, or answered and not collected), say why.

Never open a browser or a window yourself, and never wait for the answer: the page is served by a process of its own.

## Collecting

Do this when the person says they have answered, or when the session starts with a note that answers are waiting. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review waiting` lists them, and `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review collect` brings them into the project as the votes of the round. For each round in "collected" it gives the counts (liked, approved, rejected, almost), the note, where the votes are and the corrections asked. Anything in "problems" is told to the person as it is, and left: do not try to mend it by hand.

Say, in one short paragraph, what was chosen: how many were liked and approved, how many rejected, how many almost right, and the note if there is one. No table, no list of every picture.

If the result has a `"change"` part, the round held pictures that were drawn again with what draws them now (after a model file, the workflow or ComfyUI changed), next to the approved ones, and the page asked once for the whole round: does the new combination hold? The page labels those pairs "before the change" and "after the change". `"answer"` is `"kept"` or `"rejected"`, or null if the person did not answer; `"approved"` is how many of the `"of"` redrawn pictures the person approved. Say what happened in a line:
- kept: the combination is written in `keepcool/combinations.json`. It is not proposed again, and a later change is compared again with the approved pictures. The pictures drawn again are approved or not like any other, by the choices on each.
- rejected: the same record, as rejected. It is not proposed again, but every plan that would draw with it says so in a warning and still draws. Nothing is blocked and nothing is undone. If `"approved"` is more than 0, point out the contradiction to the person: they said the combination does not hold and approved pictures drawn with it, and those approvals replace the older approved pictures of their subjects. Ask which of the two they meant, and do not decide it.
- no answer and `"decided"` is there: the combination was decided in an earlier round that this one was made from (`"decision"`, `"decided"`, `"round"`): say that, nothing more is recorded, and the page did not ask again.
- no answer and no `"decided"`: nothing is recorded. If `"approved"` is 0, the next plan proposes the same pictures again; if the person approved the redrawn pictures, those approvals already stand in for the older ones, so say that nothing is proposed again for them, and that the combination is still undecided.

## Corrections: what was almost right

Each item in "corrections" is something the person marked as almost right: a copy of the picture with their marks drawn on it ("marked") and a text if they wrote one. Do these without asking again, and say how many.

1. Look at each marked picture, and read the text.
2. Correct what makes the picture, by the rules of the project. If the project draws it with code, change that code the way the project's own instructions say it is changed. Do nothing with git: no commit, no branch, no stash.
3. Make a new round of only these: the same `round` command, with `--corrects <the round that was voted>`. Then open its page as above (steps 2 to 8), and give the address.

## What was approved

Do this for every collected round that has something approved.

1. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" approve store --round <round>` keeps the approved files, with where they come from. It needs no other yes. Say where they are. If "earlier" names pictures of the same subject that were approved before, say that they stay too.
2. If `keepcool/keepcool.json` has a "hook" (the command that carries pictures into the product), ask once whether to carry them there now. After a yes: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" approve carry --round <round>`. If it says that the command is not approved, do step 3 of "Opening a page" for it. Say what was carried and what was not.
3. If the answer of `approve store` has "export", the project exports its sheets on approval (`"export": {"on_approval": true}` in `keepcool/keepcool.json`): say which sheets were written. If it has "export_problem", say it as it is: the pictures are kept, and `python "${CLAUDE_PLUGIN_ROOT}/kc.py" export --project . --family <family>` tries again once it is mended.

## Exporting a sheet

When asked for the sheet of an animation family, or for what a game reads: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" export --project . --family <family>` (or `--all`), with `--to <folder inside the project>` unless `keepcool.json` has `"export": {"to": ...}`. It writes `<family>.png` and `<family>.json` ("keepcool/sheet": cell, origin, and for each animation its cells, `loop` and `signals`) from the latest approved animation of each subject; stills are not exported. The origin of a frame is the point "origin" of its parts file, else its bottom centre. To make an animation not loop or give it signals, the project writes `"loop": false` and `"signals": [{"frame": 3, "name": "hit"}]` on its item in `sources.json`, before the round is made: a round that is made cannot take them later. Next to them it writes `<family>.tres` (a Godot 4 SpriteFrames resource: one animation per subject, frames as regions of the sheet, exact times, loop) and `<family>.aseprite.json` (the data of Aseprite's `--data`, array variant, one frame tag per animation); `"export": {"formats": ["godot"]}` or `--formats godot` keeps only one, `--formats=` neither. Origin and signals have no field in either tool, so they are in the metadata of the resource, `frames.get_meta("keepcool")` in GDScript (`origin`, `cell`, and `animations` > name > `signals`), and in `meta.keepcool` and the `data` of each tag in Aseprite's file. A file of those names that an earlier export did not write is never replaced, and then nothing is written; a description of a format that is no longer asked for, if an earlier export wrote it, is removed (the answer lists it under "removed"). The files of a family are replaced one after another, not as a whole. Say where the files are. Never write them by hand.

## What was learned

After every collected round, use the kc-learn skill: it sorts the note and looks at the rejects. Do it whatever was chosen.

## Never

- Never approve anything on your own: an approval is a person's answer in a page.
- Never write in the `keepcool/votes/` folder: only `review collect` does.
- Never answer a page for the person, with a request or by any other way.
- Never approve a command of the project, never run one that is not approved, and never hide a mark: a check only marks, and the person judges.
- Never replace a round that was shown, answered or voted.
- Never open the page in a browser or a window.
