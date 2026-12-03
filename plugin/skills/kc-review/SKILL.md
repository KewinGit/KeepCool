---
name: kc-review
description: Use when the person has to look at pictures, animations or sounds of a project and choose or reject them, to open the page of a round and give its address; also when a person says they have answered a page, or a session starts with a note that answers are waiting, to collect them and act on what was asked.
---

# kc-review: a page for the person to judge a round, and what comes back from it

Speak with the person in the person's language. Every command below prints JSON that you read, or one line that starts with "keepcool:" when it fails: tell the person what that line says, in their words.

The commands are run from the project folder, as `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review ...` (use `python3` where `python` is missing). `--project <folder>` says another folder.

## Opening a page

1. Make or pick the round. If the person named one, or one was just made, use it. Otherwise make it: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" round --kind choose --folder <folder with the files>` (or `--source <name>` for a source declared in keepcool.json). Use `--kind verdict` to ask yes or no about one thing, `choose` to choose among several. The command says the name of the round.
2. Open its page: `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review open --round <round> --title "<a short title>"`, with `--lead "<one line that says what is asked>"` if it helps. It answers with `{"url", "id", "page_file"}`.
3. Give the person the address, and stop there. Say that the page stays alive for three days, also if this session ends, and that they can answer whenever they like. Ask them to tell you when they have sent it.
4. If the round has been opened already and its page is alive, the same address comes back: give it again. If the command refuses (the round was voted, or answered and not collected), say why.

Never open a browser or a window yourself, and never wait for the answer: the page is served by a process of its own.

## Collecting

Do this when the person says they have answered, or when the session starts with a note that answers are waiting. `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review waiting` lists them, and `python "${CLAUDE_PLUGIN_ROOT}/kc.py" review collect` brings them into the project as the votes of the round. For each round in "collected" it gives the counts (liked, approved, rejected, almost), the note, where the votes are and the corrections asked. Anything in "problems" is told to the person as it is, and left: do not try to mend it by hand.

Say, in one short paragraph, what was chosen: how many were liked and approved, how many rejected, how many almost right, and the note if there is one. No table, no list of every picture.

## Corrections: what was almost right

Each item in "corrections" is something the person marked as almost right: a copy of the picture with their marks drawn on it ("marked") and a text if they wrote one. Do these without asking again, and say how many.

1. Look at each marked picture, and read the text.
2. Correct what makes the picture, by the rules of the project. If the project draws it with code, change that code the way the project's own instructions say it is changed. Do nothing with git: no commit, no branch, no stash.
3. Make a new round of only these: the same `round` command, with `--corrects <the round that was voted>`. Then open its page as above, and give the address.

Sorting what was approved into the product and the rules that come from repeated rejections are the work of other skills: do not do them here, and say that it is the next step if the person asks.

## Never

- Never approve anything on your own: an approval is a person's answer in a page.
- Never write in the `keepcool/votes/` folder: only `review collect` does.
- Never answer a page for the person, with a request or by any other way.
- Never open the page in a browser or a window.
