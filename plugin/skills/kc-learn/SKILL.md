---
name: kc-learn
description: Use after the answers of a page have been collected, to sort the note, guess why pictures were rejected, and propose a rule when the same defect comes back; also when the person asks to look back over all the votes, asks what was learned, asks for a rule or for a change of taste, or says that a proposal has been answered.
---

# kc-learn: from what was chosen and rejected to rules

Speak with the person in their own language. Every command prints JSON for you to read, or one line that starts with "keepcool:" when it fails: tell the person what that line says. Run the commands from the project folder; use `python3` where `python` is missing. Documents that you write for the commands go in a temporary folder, outside the project.

## After every collected round

Do this by yourself, without asking anything: it changes nothing that the person sees.

1. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" learn show --round <round>` gives the note, what was rejected with its thumbnails, what was liked, and the rules that hold.
2. Look at the thumbnails of the rejects, one by one. Group them by defect: one short name for each ("two objects"), the same name that earlier rounds and the rules use for the same thing. When the person chose a reason in the page ("reasons": a word such as "colours" or "shadow"), that word is the name: another name for the same defect would be counted apart.
3. Sort the note. Each part is a list of short texts, and a part with nothing in it is left out: "verdict" (what they think of the round), "reasons" (why some were rejected: `{"items": [ids], "text": ...}`), "rules" (a rule the note dictates: `{"text": ..., "defect": ...}`), "taste" (a direction, such as "more colourful"), "other" (a decision that is not about the pictures: do it or pass it on as it is), "page" (a wish about the page).
4. Write down both: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" learn record --round <round> --file <document>` with

   ```
   {"hypotheses": [{"defect": "two objects", "text": "there is a second flower behind", "items": ["red-2", "red-5"]}],
    "sorted": {"verdict": ["too dark"], "rules": [{"text": "One flower per picture.", "defect": "two objects"}], "taste": ["more colourful"]}}
   ```

   A hypothesis is only a guess. Never act on one: it does not change a prompt, a check or a round.
5. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" learn due` says whether something deserves a rule now. If nothing does, and the note has no taste, stop here and say nothing about rules.
   - "returning" names active rules whose defect came back in the latest round: say it in one line.

## Proposing a rule, or a change of taste

For each defect or note that is due, and for each direction of taste:

1. Write the proposal. Say what must be true of the pictures, in one sentence the person would say. Offer only the scopes and the ways to act that make sense, the best first.

   ```
   {"text": "One flower per picture.", "defect": "two objects", "origin": "rejects",
    "guess": "In all three rounds a second flower appears behind the first.",
    "scopes": [{"level": "family", "name": "flowers"}, {"level": "project"}],
    "acts": [{"as": "guidance"}, {"as": "prompt", "prompt": "a single flower", "negative": "two flowers"}],
    "evidence": [{"round": "flowers-01", "item": "red-2"}],
    "contradicts": [{"rule": "r-002", "text": "it asks for bunches"}],
    "taste": []}
   ```

   - "origin" is "rejects", "note" (a note dictated it: add `"note": {"round": ..., "index": ...}`, the place of the line in the sorted rules) or "history".
   - Prompt words are in English. Use "prompt" only if a generator draws those pictures; a check needs a command of the project, or is one of the checks of KeepCool itself.
   - KeepCool has checks of its own on animations, which look at the frames alone and only mark. A rule names one: `{"as": "check", "keepcool": "<name>", "with": {...}}`, instead of `"command"` (exactly one of the two). The names: `silhouette-jump` (the silhouette moves or changes too much between neighbouring frames: `shift`, `overlap`), `colours` (a colour that only one frame has, too many colours, colours outside the palette of the style, only for pixel art of at most `pixel_art_up_to` colours: `most_colours`, `elsewhere`, `palette_distance`), `stray-pixels` (a few pixels apart from the silhouette: `size`), `mirror` (the frames of one animation must be those of another turned over: `pairs` is needed, `[["knight-right", "knight-left"]]` by id or subject, the second is the one that is marked; `tolerance`) and `ground` (silhouette pixels below a row: `row` is needed, counted from 0 at the top). Use `mirror` and `ground` when the person says that two animations are mirrors or where the ground is. The first three are on by default (starter rules `frames-silhouette-jump`, `frames-colours`, `frames-stray-pixels`): they hold in every project that has no rule with that starter key, with thresholds that mark only evident defects. To change the thresholds of one, take it (`setup accept --rule frames-colours`) and give the rule other `with` values; to switch one off, take it and retire it. They need the pixel art environment (kc-setup).
   - Six more checks of KeepCool use the parts and named points of an animation (the optional parts file that the project gives, see the "keepcool/parts" format in `parts.py`; never guess one). None is on by default: add a rule only when the person says which part or point matters, and what is wrong with it. `part-disappears` (a part gone from a frame while a neighbour has it, the first and the last frame without it are marked: `part` is needed, `min_pixels`), `part-jump` (a part's centre or a point that moves too far between neighbouring frames: exactly one of `part` and `point`, `most_px`), `parts-detached` (two parts that touch in too few pixels: `parts` is needed, `["sword", "torso"]`, `min_contact`), `part-colour` (colours of a part's own pixels that only one frame has: `part` is needed, `most_new`), `part-flip` (the main axis of a part turns too much: `part` is needed, `most_degrees`) and `point-distance` (two points whose distance changes from its median: `points` is needed, `most_change_px`). Example: `{"as": "check", "keepcool": "part-disappears", "with": {"part": "head", "min_pixels": 4}}`. An animation with no parts file, or whose parts do not fit its frames (they stop fitting after a pixel art reduction), is not checked, and the entry says so for that animation only. The rule's scope (families, subjects) says which animations it holds for.
   - A rule says which kinds of item it holds for: `"kinds"`, a list of `"image"`, `"animation"` and `"audio"`, and, for sounds, `"genres"`, some of `"music"`, `"effect"`, `"voice"` and `"ambience"`, and `"classes"`, names of the `class` that the recipe gives to a sort of sounds (`"impact"`, `"ui"`): a rule with `"classes"` holds only for sounds of those classes, and not for a sound with none, so a different threshold for each class is one rule for each class, not one rule for each family or subject. Say `"classes"` only for classes that the recipes of the project use (read the recipes first). Leave them out for pictures and animations. A rule whose evidence is all sounds, or that comes from the note of a round that has only sounds, is made for sounds by itself; say `"kinds": ["audio"]` (and `"genres"`, `"classes"`) in the proposal when the note of a mixed round is about sounds, or when it is about some genres or classes only. A sound is never judged by a rule about pictures, and the other way round.
   - KeepCool has checks of its own on sounds too, which look at the sound file and only mark; they need the audio environment (`audio setup`), and a rule that names one needs `"kinds": ["audio"]`. The names all start with `sound-`: `sound-duration` (`min_s`, `max_s`; or, with neither, the duration the item says, `tolerance`), `sound-true-peak` (`ceiling_dbtp`), `sound-clipping` (`threshold`, `most_run`, `most_run_ms`, `any_sign`, `most_clipped`), `sound-near-silence` (`peak_db`), `sound-silences` (`head_s`, `tail_s`, `inner_s`, `total_s`, `min_s`, `threshold_db`), `sound-edges` (a click at the start or the end: a window of `ms`, `samples` or `percent`, `level_db` with `start_level_db` and `end_level_db`, `only`), `sound-attack` (`most_ms`, `onset_db`, `peak_window_ms`), `sound-format` (`container`, `sample_rate`, `channels`, `bit_depth`, `encoding`: from the header, at least one), `sound-dc-offset` (`most`), `sound-loudness` (`target`, `target_rms_db`, `tolerance`), `sound-variants` (variants of one subject that are too alike: `most_correlation`, `least_spectral_db`, `least_peak_ms`), `sound-pitch` (exactly one of `around_hz` with `semitones`, and `between_hz`; `most_spread`) and `sound-loop-seam` (for loops, or all sounds with `"every": true`; `most_steps`). Four are on by default, with wide thresholds (starter rules `sounds-clipping`, `sounds-near-silence`, `sounds-dc-offset`, `sounds-long-silence`); the others only when a rule says so. A fifth, `sound-provenance` (no parameters; starter rule `sounds-provenance`, on by default), marks a sound that does not say where it came from or says it incompletely; it needs no environment, and it only marks. Example: `{"as": "check", "keepcool": "sound-duration", "with": {"max_s": 1.5}}` with `"kinds": ["audio"], "genres": ["effect"]`.
   - Read the active rules first: if the new one contradicts one of them, name it in "contradicts".
   - A direction of taste is never a rule: it is a change to one text in a file of `keepcool/styles` or `keepcool/recipes`: `{"id": "t1", "file": "keepcool/styles/icons.json", "field": "prompt", "before": <its exact text now>, "after": ...}`. It may go alone, with "guess" and "taste" only. If the project has no such file, say it in words instead.
2. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" learn propose --file <document>` gives the id of the proposal.
3. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" proposal open <id> --title "<a short title>" --lead "<one line that says what came back, and how often>"` opens its page. Give the person the address in one line, and go on with the rest of the work: a proposal never holds up anything else.

When the person says they have answered, or a session starts with a note about it: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" proposal waiting` lists what was answered, and `proposal collect <id>` applies it. Say in one line what was decided. If they said the defect is another one, look at the pictures again with those words in mind.

A rejected rule is not proposed again without new evidence: the commands refuse it, and you do not look for a way around.

## Looking back, when the person asks

`python "${CLAUDE_PLUGIN_ROOT}/kc.py" learn history` gives everything that was liked and rejected, with prompts, seeds and notes. Look at the thumbnails and say, in a few lines:

- defects that come back and have no rule yet: propose them as above, with "origin": "history" and the rejected pictures as evidence;
- what the liked pictures have in common: this is never a rule by itself. Say it as an observation, or propose it as a change of taste;
- `learn effect`: rules that are not helping. Say which, and offer to change or to drop each. After a yes: `learn retire --id <rule> --why "..."`, and for a change propose the new rule after that;
- `learn subjects`: subjects with nothing approved for several rounds. Offer another way: another prompt, another method, a drawing by hand, or leaving the subject for later.

## Never

- Never write in `keepcool/rules.json`, `keepcool/votes` or `keepcool/proposals` yourself: only the commands do.
- Never answer a proposal for the person, in its page or in any other way. A yes in the chat is not an answer: the page is.
- Never make a rule out of what is liked alone.
- Never open a window or a browser.
