---
name: kc-fix
description: "Use when the person wants one picture or animation corrected that is not in a round that is open: they mark what is wrong with a box or a line and give a reason, and it is corrected the way it was made (only the marked part drawn again if ComfyUI made it, the code or the command if the project drew it), then shown next to what it was. Also when a round was answered with 'almost' on a picture and the correction is still to be done."
---

# kc-fix: mark what is wrong with one picture, and correct it the way it was made

Speak with the person in the person's language. Every command below prints JSON that you read, or one line that starts with "keepcool:" when it fails: tell the person what that line says, in their words. Commands are run from the project folder as `python "${CLAUDE_PLUGIN_ROOT}/kc.py" fix ...` (use `python3` where `python` is missing); `--project <folder>` says another folder.

The page, the answers and the before and after are those of the kc-review skill; this skill only starts one round of one picture and decides how the marked part is corrected.

## Opening the picture

1. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" fix open --image <file>` for a file of the project, or `--approved <id>` for an item of the registry (`approve list` shows the ids), with `--title "<a short title>"` if it helps. It makes a round of that one picture with the origin it really has (the approved item's own, or what the rounds and the registry know of a file with exactly that content, or "from a file" if nobody knows), opens its page, and prints `{"url", "id", "page_file", "round", "item", "origin"}`.
2. Give the person the address, and stop there. Say what the page asks: to draw a box or a line on what is wrong, say why, and choose "almost". The page stays alive for three days, also if this session ends. Ask them to tell you when they have sent it.
3. If the command refuses (a picture outside the project, a link, something that is not a PNG or a GIF), say why in plain words. Do not copy the file into the project for them unless they say so.

## What was marked

When the person says they have answered, run `review collect` (kc-review, "Collecting"), then `python "${CLAUDE_PLUGIN_ROOT}/kc.py" fix show --round <round>`. For each picture marked almost it says where the marks are, in pixels of the picture (a box as left, top, right, bottom; a line as its box with some room round it, and its two ends), the words and the reasons, the marked copy to look at, and `how` it is corrected, with `why`. Look at each marked picture and read the words before you choose anything.

## Correcting it

The person asked for the correction in the page, so none of these needs another yes, but for the case told under "retouch". Say how many pictures it takes.

- **retouch**: ComfyUI drew it and the workflow "retouch" fits. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" fix retouch --round <round> --item <item> --images <1 to 4> [--prompt "<words to add>"] [--negative "<words to add>"] [--denoise 0.6] [--grow 24] [--feather 12] [--seed <n>] --yes-from-person` draws only the marked part again, the picture being the original everywhere else, to the pixel. Use `--prompt` and `--negative` to say what the words and reasons asked for; a higher `--denoise` lets the part move further from what it was, and `--grow` and `--feather` make the marked part larger and its edge softer. It needs ComfyUI (kc-setup); it starts it if it is not running, and leaves it running unless you give `--stop-server`. The command makes the round that corrects the first and says its name. `--yes-from-person` says that a person asked for this drawing. Pass it when the person has just told you that they sent the page, `review collect` brought those marks in, and "retouch_workflow" of `fix show` is the one of KeepCool: the mark is their yes. In every other case (marks that were in the project already, which a project can ship, or a "retouch" workflow of its own) ask first, in the conversation, whether to draw this many pictures with that workflow, and pass it only after a yes. Without the flag the command refuses and draws nothing. A PNG with 16 bits for each colour is refused: make it 8 bits first.
- **redo**: ComfyUI drew it, but there is nothing to make a mask of (no mark, an animation, a large version that was kept) or no retouch is possible: draw it again with other words or another seed, as in kc-generate, and make the round with `round ... --corrects <round>`.
- **command**: a command of the project made it, and `command` says which, with its arguments. Correct what makes the picture, by the project's own instructions, in the marked part and for the reasons given: change the code that the command runs, not the file. Then make the round of the new picture with the same `round` command and `--corrects <round>`.
- **file**: nobody knows how it was made. Edit the file by hand if the correction is plain, or ask the person how it was made. Make the round with `--folder <folder with the file> --corrects <round>`.

Then open the round that corrects the first (kc-review, "Opening a page", from step 7): the page shows each new picture next to what it was, with the marks. If nothing fits, say so and why, and do not make a round.

## Never

- Never retouch, or draw again, more pictures than the command allows (4), and never go on drawing after it refuses.
- Never put into the project a file from outside it, and never write through a link.
- Never approve anything, and never answer a page for the person.
- Never run a command of the project that is not approved (kc-review, "Opening a page", step 3).
- Never change git: no commit, no branch, no stash.
- Never open the page in a browser or a window.
