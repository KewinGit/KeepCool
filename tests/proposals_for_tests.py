"""A small garden project with a proposal waiting, and a stand-in for the module that applies the answers, for the tests of the page where a rule is decided."""

import re
import types
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, proposals, rounds, rules, votes

from .pictures_for_tests import BLUE, GREEN, RED, png

SENT = "2026-01-31T09:30:00Z"

FAMILY = {"level": "family", "name": "plants"}
PROJECT = {"level": "project"}
STYLE = {"level": "style", "name": "watercolour"}
PROMPT = {"as": "prompt", "prompt": "pale petals", "negative": "dark petals"}
GUIDANCE = {"as": "guidance"}
CHECK = {"as": "check", "command": "palette"}

BEFORE = "Petals are bright.\nStems are green.\nLeaves are glossy."
AFTER = "Petals are pale.\nStems are green.\nLeaves are glossy.\nBees are never drawn."


def garden(root: Path) -> Path:
    """A project with two rounds of flowers (one animated), the votes of the first, an active rule and a proposed one.

    plants-01 has red-flower-1 and a swaying flower, and was voted: its rejects have thumbnails. plants-02 has two blue flowers
    and was not. The proposed rule is r-002 and the active one r-001.
    """
    project = root / "garden"
    for name, subjects in (("one", (("red-flower", RED), ("green-flower", GREEN))), ("two", (("blue-flower", BLUE),))):
        art = project / f"art-{name}"
        art.mkdir(parents=True)
        items: "list[dict]" = []
        for subject, colour in subjects:
            for number in (1, 2) if name == "two" else (1,):
                (art / f"{subject}-{number}.png").write_bytes(png(colour, 16, 16))
                items.append({"file": f"{subject}-{number}.png", "subject": subject})
        if name == "one":
            for number, colour in enumerate((RED, GREEN, BLUE), 1):
                (art / f"s{number}.png").write_bytes(png(colour, 20, 30))
            items.append({"id": "sway", "subject": "sway", "frames": [{"file": f"s{number}.png", "ms": 40} for number in (1, 2, 3)]})
        formats.write(art / "sources.json", "sources", {"items": items})
        rounds.create(project, kind="choose", source={"folder": f"art-{name}"}, family="plants")
    first = project / "keepcool" / "rounds" / "plants-01"
    second = project / "keepcool" / "rounds" / "plants-02"
    assert first.is_dir() and second.is_dir(), "the rounds are named by their family and their number"
    formats.write(
        first / "answers.json",
        "answers",
        {"page": "p-1", "sent": SENT, "answers": {"round": "plants-01", "kind": "choose", "items": [{"id": "red-flower-1", "choice": "reject"}, {"id": "sway", "choice": "reject"}]}},
    )
    votes.write(project, first)
    rules.add(project, text="Every flower stands on its own stem.", scope=PROJECT, acts=GUIDANCE, defect="two flowers on one stem", origin="rejects", state="active")
    rules.add(project, text="Petals are never darker than the leaves.", scope=FAMILY, acts=PROMPT, defect="dark petals", origin="rejects", state="proposed")
    return project


def propose(project: Path, proposal_id: str = "r-002", **changes: Any) -> dict:
    """Writes the proposal of the rule r-002, with what a page needs; changes replace fields, and None takes one away."""
    document: dict = {
        "rule": "r-002",
        "guess": "The petals come out darker than the leaves in every round.",
        "scopes": [FAMILY, PROJECT, STYLE],
        "acts": [PROMPT, GUIDANCE, CHECK],
        "evidence": [{"round": "plants-01", "item": "red-flower-1"}, {"round": "plants-01", "item": "sway"}, {"round": "plants-02", "item": "blue-flower-1"}],
        "contradicts": [{"rule": "r-001", "text": "A bunch of flowers on one stem is allowed by one and not by the other."}],
        "taste": [{"id": "g1", "file": "style.md", "field": "petals", "before": BEFORE, "after": AFTER}],
        "state": "waiting",
    }
    document.update(changes)
    whole: dict = {"id": proposal_id, "created": SENT, "scopes": [], "acts": [], "evidence": [], "contradicts": [], "taste": []}
    whole.update({name: value for name, value in document.items() if value is not None})
    if whole["state"] == "answered":
        whole.update({"answer": {"rule": {"decision": "accept"}, "problems": []}, "answered": SENT})
    formats.write(project / "keepcool" / "proposals" / f"{proposal_id}.json", "proposal", whole)
    return document


def learning(test: Any) -> "list[tuple]":
    """Puts a module in place of learning, for the length of a test, and returns the list of what it was called with.

    The stand-in is strict: it checks the answers as the contract of learning.answer() describes them, so that a
    page or a collector that sends something else fails here and not only when the real module is there.
    """
    calls: "list[tuple]" = []

    def answer(project: Any, proposal_id: Any, answers: Any) -> dict:
        assert isinstance(project, (str, Path)) and Path(project).is_dir(), project
        assert isinstance(proposal_id, str) and re.fullmatch(r"[rt]-[0-9]{3,}", proposal_id), proposal_id
        proposal = formats.read(Path(project) / "keepcool" / "proposals" / f"{proposal_id}.json", "proposal")
        assert isinstance(answers, dict) and answers and set(answers) <= {"rule", "taste"}, answers
        if "rule" in answers:
            assert "rule" in proposal, "a rule was decided in a proposal that has none"
            rule = answers["rule"]
            decision = rule["decision"]
            assert decision in ("accept", "change", "other", "none"), decision
            allowed = {"decision", "not_evidence"} | {"accept": {"scope", "acts"}, "change": {"text", "scope", "acts"}, "other": {"defect"}, "none": {"why"}}[decision]
            assert set(rule) <= allowed, f"{sorted(set(rule) - allowed)} with {decision}"
            if decision == "change":
                assert isinstance(rule["text"], str) and rule["text"].strip() and len(rule["text"]) <= 2000
            if decision == "other":
                assert isinstance(rule["defect"], str) and rule["defect"].strip()
            if "why" in rule:
                assert isinstance(rule["why"], str)
            if "scope" in rule:
                assert rule["scope"] in proposal["scopes"], rule["scope"]
            if "acts" in rule:
                assert rule["acts"] in proposal["acts"], rule["acts"]
            assert isinstance(rule["not_evidence"], list), "not_evidence is always there, and a list"
            for one in rule["not_evidence"]:
                assert set(one) == {"round", "item"} and one in proposal["evidence"], one
            assert len({(one["round"], one["item"]) for one in rule["not_evidence"]}) == len(rule["not_evidence"])
        shown = {one["id"] for one in proposal.get("taste", [])}
        assert isinstance(answers.get("taste", {}), dict)
        for key, one in answers.get("taste", {}).items():
            assert key in shown, key
            assert set(one) <= {"decision", "after"} and one["decision"] in ("accept", "change", "none"), one
            assert ("after" in one) == (one["decision"] == "change"), one
            assert one["decision"] != "change" or (isinstance(one["after"], str) and one["after"].strip())
        calls.append((Path(project), proposal_id, answers))
        return {"applied": True}

    module = types.ModuleType("keepcool.learning")
    module.answer = answer  # type: ignore[attr-defined]
    patch = mock.patch.object(proposals, "learning", module)
    patch.start()
    test.addCleanup(patch.stop)
    return calls
