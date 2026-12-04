---
name: kc-sound
description: "Use when the person asks for new sounds of a recipe (music, sound effects, voices, ambience), or when the work needs a sound that is missing: it checks the recipe, shows the plan (how many sounds, how long, the most with the redoing) and waits for a yes, hands the making to the kc-painter agent (ComfyUI, or the command of the project), makes again the sounds that the checks and the reviewer marked before anybody listens, opens the page where the person listens at one loudness, and collects what was chosen: almost right, a series approved together, the rules to learn."
---

# kc-sound: make sounds, redo what is marked, and have them listened to

Speak with the person in the person's language. Every command below prints JSON that you read, or one line that starts with "keepcool:" when it fails: tell the person what that line says, in their words. Commands are run from the project folder as `python "${CLAUDE_PLUGIN_ROOT}/kc.py" ...` (use `python3` where `python` is missing); `--project <folder>` says another folder.

This is kc-generate for sounds. The plan, the yes, the making, the redoing and the page are the same commands and the same rules; what is different is below. Read kc-generate for what is not said here, and kc-review for the page. A sound is judged by listening, so nothing about its quality is decided here: the checks and the reviewer only mark, and the person listens.

## What a sound needs that a picture does not

1. **The audio environment** measures the sounds and makes the copies at one loudness that the page plays. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" audio status` says whether it is there. If it is not, say so and offer kc-setup (`audio setup` says what it would install, and only a yes installs it); without it the checks on the sound files do not run, and the page plays the sounds as they are and says that it does, which makes a louder sound seem better than it is. Do not go on without telling the person.
2. **The recipe** says what it makes (`genre`, `duration`, `loop`, `loudness`, `series`), and either a `workflow` (ComfyUI: the models, the licence of Stable Audio Open that the person accepts themselves) or a `generator` that names a command of the project. kc-generate has the details. A command runs only after the person approved its exact line (`trust`): the plan says if it is not yet, and then you ask the person to approve it as kc-review says (step 3), and you never run it yourself.
3. **Where each sound came from** (its provenance) is marked by the check `sound-provenance` and nothing else: a mark about provenance is for whoever made the generator, and a new seed does not mend it.

## Making the sounds

1. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" recipe check <recipe>`: everything that is wrong is listed (exit code 1); fix the files of the project or tell the person, and do not go on with problems.
2. For ComfyUI, `models list` and, if a model is missing, kc-setup (a download needs its own yes). For a command, no server and no model file are involved.
3. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" generate plan --recipe <recipe>` (`--subject <name>`, `--all`, `--kind choose|verdict|explore`, `--label "<few words>"`). Use `--kind choose` to choose among variants and to approve, which is what a series needs; `explore` approves nothing.
4. Show the person the plan in a few plain lines: how many sounds ("images"), **at most how many with the redoing ("at_most", three times the sounds: the first making and two redoings of each subject)**, how long ("estimate", unknown if there are no earlier rounds of the workflow), which models are missing, which command runs and whether it is approved, what changed since the last round, which rules add words. The sounds that a person marks as almost right after listening are made again inside the same "at_most": say it, so that the yes covers them.
5. Wait for a yes to exactly these numbers. A yes to another number, or to what the plan did not show, is not a yes.
6. After the yes, hand the making to the kc-painter agent: the folder of the project, the id of the plan, the number that was said yes to, the path of `kc.py`. It runs `generate run --plan <id> --images <number>` and answers with a short report. If the command refuses because the plan is not what would be made now, make a new plan and ask again. A job that fails is told with its message and the others go on: the round has the sounds that were made.

## Before anybody listens: redo what is marked

The sounds that the checks marked, and those that the reviewer asks to redo, are made again with another seed, at most twice for each subject, before the person sees the round. It is inside the yes that was given: the "at_most" of the plan is the ceiling, and a redo refuses to go over it.

1. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" check --round <round> --rules` says which rules hold. For the checks of the project, approve their commands as kc-review says (step 3). Then `python "${CLAUDE_PLUGIN_ROOT}/kc.py" check --round <round>`: the marks come with the numbers that led to them ("measures"). The checks on sounds need the audio environment; the ones that are on by default and did not run are told once on stderr, and are not repeated to the person.
2. Start the kc-reviewer agent on the round. It cannot listen: it reads the marks and the measures and answers with a list in which each sound says "redo": true when another seed may mend it (clipping, a click, a silence inside, a length that is not the one asked, a loop that does not close) and false when it would not (provenance, a check that did not come out).
3. For each sound with a mark that is a defect of the sound, make it again: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" generate redo --round <round> --redone "<item>=<why>" --new-seed <item> [--prompt "<item>=<words to add>"] [--negative "<item>=<words to add>"]` (repeat the options for each sound; `--how "<item>=<what>"` says it in a line). A new seed is always given: the same words and the same seed make the same sound. Words are added only when they say what to change (for a mark about clicks, `--negative "<item>=clicks, pops"`), in English. Hand it to the kc-painter agent. For a recipe that has a command, the redo is a new job of the command with the new seed (and the words), and the same rules hold: the command must still be approved and its line, and the recipe, must be as they were, or the redo is refused and a new plan is needed.
4. The new round takes the place of the first. Run the checks and the reviewer on it once more, and redo again if something is still marked: `round.json` says in "redone" how many passes each subject had, and a subject with two is not redone again: it is shown as it is, with its mark. Do nothing with git.
5. When nothing more is to be redone, go on with the page.

## The page

Open it with kc-review (step 7: `review open --round <round> --title "<a short title>"`) and give the person the address. Opening it measures every sound and makes a copy of it at one loudness (once; it is kept in the round, in `listening/`, and the originals are never changed), so the first opening of a round with long sounds takes a while. What the person finds there, which you may tell them:

- The sounds are **played at the same loudness** from the copies, and the page says so at the top; where the audio environment is missing it plays the originals and says that too.
- A **loop** is played round and round, without a gap at its seam, and the button counts the passes: listen to where the end meets the start.
- Next to each sound: its length, loudness and true peak (for a voice also the pitch, with its spread), and what the checks marked with their numbers.
- **Almost** on a sound is a note, not a drawing: "what should be different?". It means: make it again with a new seed and these words.
- If the recipe asks for a **series** of N variants of a subject, the page says how many are expected and how many are chosen, and does not let more than N be approved. They are approved together, as one series.
- A sound that was made again after "almost" is shown with the one it replaces, which can be played.

Say how many sounds were redone before the person came and how many still carry a mark, as kc-review says, and that they should tell you when they have sent the answers. Never open a browser or a window, and never wait for the answer.

## After the answers

`review waiting` and `review collect` as in kc-review ("Collecting"). Say in a paragraph what was chosen.

1. **Almost right** ("corrections" lists each sound, its "type" ("audio") and the person's note): make them again, with no other yes, because the person asked for it in the page: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" generate correct --round <voted round> [--item <item>]... [--prompt "<item>=<words in English>"] [--negative "<item>=<words>"]`, by the kc-painter agent. Each is made again the same way as before (the same recipe, workflow or command) with a new seed, and the note is added to its prompt: as it is written, unless you give `--prompt` with the same wish in English (the note may be in another language, and prompt words draw best in English). For a command, the words reach it in the `prompt` of its job. The round it makes corrects the voted one and has only these sounds, each next to what it was; open its page as above and give the address. The correction counts in the "at_most" of the plan: if it refuses because the plan is used up, say so and make a new plan, which needs a new yes.
2. **Approved**: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" approve store --round <round>` keeps the files. A **series** is kept as one entry that replaces the earlier series of its subject whole ("replaced" in the answer says which; nothing is deleted); "short" says that fewer than N were approved, and a subject with more than N is refused, with a problem in the answer (and no "short"): tell the person each. What is approved in a round that `generate correct` made joins the series of the round it corrects (the sounds approved before stay, the corrected ones are added, up to N) and replaces that series with the completed one; a new round that is not a correction replaces the old series whole. The files of a series are not carried by the hook of the project; they are exported (see "Exporting" below). The registry entry of a sound says its genre, whether it is a loop, its measures (those that the page of the round made when it was opened, only if they are of this very file) and its provenance; for a series each member has its own measures and provenance.
3. **Exporting** (when the person asks for the sounds a game reads, or the project has `"export": {"on_approval": true}`): `python "${CLAUDE_PLUGIN_ROOT}/kc.py" export --project . --family <family>` (or `--all`), with `--to <folder inside the project>` unless `keepcool.json` has `"export": {"to": ...}`. It writes the latest approved sound of each subject, or all of the latest series, as OGG Vorbis (or MP3 or WAV: `--sound-format`, `--bits`, `--channels mono|stereo`, `--sample-rate`, or the `sounds` of the export section) into `<family>.sounds/` and describes them in `<family>.sounds.json` ("keepcool/sounds": for each subject its variants with file, duration, loop, loudness and true peak measured on the file, the target and level reached, whether it stopped short, seed and provenance; `series` says to pick one of the variants). With `--target-lufs` (and `--ceiling`, -1 dBTP if not said) each sound gets one gain, never past the ceiling, and no limiter or compression: the answer lists under "limited" the sounds that stopped short, with the level they reached; say them to the person, they are exported all the same. A loop is better in OGG or WAV than in MP3 (a gap at the seam). It needs the audio environment: if the answer says there is none, offer `audio setup` (it says what it would install) and do nothing else about it; the animations of the same export are written anyway. A file that an earlier export did not write is never replaced, and then nothing is written. Say where the files are. Never write them by hand.
4. **What was learned**: kc-learn, after every collected round. A rule about sounds says `"kinds": ["audio"]` and, if it is about some genres, `"genres"`: the notes of a round that has only sounds make one by themselves.

## When it is done

Stop ComfyUI if this run started it (`python "${CLAUDE_PLUGIN_ROOT}/kc.py" comfy stop`; kc-generate says when it refuses and why). A recipe with a command has no server.

## Never

- Never make sounds without a yes to the plan that was shown, and never more than its "at_most".
- Never judge a sound yourself, and never hide, discard or refuse because of a mark: a check only marks, and the person listens.
- Never approve anything: an approval is a person's answer in a page.
- Never run a command of the project that is not approved, and never approve one.
- Never change a recipe, a style, a rule or a command to make a plan pass.
- Never download a model without the yes that the models command describes.
- Never open the page in a browser or a window.
