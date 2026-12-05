"""Every data file carries its format name and version, and goes through one module."""

import errno
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from keepcool import formats
from keepcool.formats import FormatError, Kind

SAMPLES = {
    "config": {
        "folders": {"rounds": "keepcool/rounds"},
        "models": [],
        "commands": {"draw": {"run": ["python", "tools/draw.py", "{out}"]}},
        "sources": {"potions": {"folder": "art/potions", "family": "potions"}},
        "scenes": {"potions": "belt"},
        "pages": {"language": "en"},
        "thumbnails": True,
        "rounds_without_approval": 3,
        "rule_after": 3,
        "hook": "carry-to-game",
        "export": {"to": "game/sheets", "columns": 16, "on_approval": True},
    },
    "sheet": {
        "image": "knight.png",
        "cell": [24, 32],
        "columns": 2,
        "origin": [12, 30],
        "animations": {"walk": {"start": 0, "frames": [{"cell": 0, "ms": 100}, {"cell": 1, "ms": 100}], "loop": True, "signals": [{"frame": 1, "name": "footstep"}]}},
    },
    "sounds": {
        "family": "sfx",
        "folder": "sfx.sounds",
        "encoding": {"format": "ogg"},
        "sounds": {
            "door": {
                "series": False,
                "variants": [
                    {
                        "file": "sfx.sounds/door.ogg",
                        "sha256": "ab" * 32,
                        "format": "ogg",
                        "duration_s": 0.5,
                        "sample_rate": 48000,
                        "channels": 1,
                        "loop": False,
                        "genre": "effect",
                        "loudness": {"method": "lufs", "level": -16.0, "target": -16.0, "limited": False},
                        "true_peak_dbfs": -3.0,
                        "seed": None,
                        "provenance": None,
                        "notes": [],
                    }
                ],
            }
        },
    },
    "machine": {
        "comfyui": {"url": "http://127.0.0.1:8188", "start_command": None},
        "load": {"wait_above_gpu_percent": 60, "wait_below_free_vram_mb": 2048},
        "projects": [{"path": "/work/game", "models": []}],
        "models_folder": "/work/comfyui/models",
        "pixel": {"python": "/work/venv/bin/python"},
        "audio": {"python": "/work/audio-venv/bin/python"},
        "remote": {"host": "gpu-box", "python": "C:/Python/python.exe", "kc": "C:/KeepCool/kc.py", "port": 8188, "local_port": 8189, "system": "windows"},
        "servers": [
            {"name": "desk", "url": "http://127.0.0.1:8188", "start_command": ["python", "main.py"], "load": {"wait_below_free_vram_mb": 4096}},
            {"name": "big", "remote": {"host": "gpu-box", "python": "C:/Python/python.exe", "kc": "C:/KeepCool/kc.py", "port": 8188, "local_port": 8190, "system": "windows"}},
        ],
    },
    "tunnel": {"pid": 4243, "began": "133800000000000000", "started": "2026-01-31T09:30:00Z", "host": "gpu-box", "port": 8188, "local_port": 8189, "log": "/home/me/.keepcool/tunnel.log", "command": ["ssh", "-N"]},
    "remote_models": {"models": ["checkpoints/model.safetensors", "loras/style.safetensors"]},
    "drawing": {"pid": 4244, "began": "133800000000000000", "started": "2026-01-31T09:30:00Z"},
    "server": {"pid": 4242, "began": "133800000000000000", "started": "2026-01-31T09:30:00Z", "address": "http://127.0.0.1:8188", "log": "/home/me/.keepcool/comfyui.log", "command": ["python", "main.py"]},
    "approved": {"commands": [{"project": "/work/game", "run": ["python", "draw.py"], "cwd": ".", "state": "approved", "at": "2026-01-31T09:30:00Z"}]},
    "trustview": {"title": "Commands to approve", "project": "game", "folder": "/work/game", "language": "en", "commands": [{"key": "c1", "run": ["python", "draw.py"]}]},
    "scene": {
        "type": "image",
        "file": "art/meadow.png",
        "x": 120,
        "y": 90.5,
        "scale": 1,
        "anchor": "bottom",
        "files": ["art/ring.png"],
        "position": 1,
        "gap": 4,
        "command": "draw-in-meadow",
    },
    "rules": {
        "rules": [
            {
                "id": "r-001",
                "text": "One subject per image.",
                "state": "active",
                "scope": {"level": "style", "name": "icons-16"},
                "acts": {"as": "prompt", "prompt": "a single subject", "negative": "two subjects"},
                "defect": "two objects",
                "evidence": [{"round": "potions-02", "item": "red-potion-1"}],
                "origin": "rejects",
                "created": "2026-01-31T09:00:00Z",
                "history": [{"at": "2026-01-31T09:00:00Z", "state": "active", "why": "confirmed"}],
            }
        ]
    },
    "starter_models": {
        "models": [
            {
                "key": "sdxl-base",
                "about": "A general-purpose checkpoint.",
                "file": "sd_xl_base_1.0.safetensors",
                "folder": "checkpoints",
                "page": "https://example.org/models/sdxl",
                "url": "https://example.org/models/sdxl/resolve/main/sd_xl_base_1.0.safetensors",
                "sha256": "a" * 64,
                "bytes": 1234,
                "license": {"name": "openrail++", "url": "https://example.org/license", "commercial": True},
            }
        ]
    },
    "models": {
        "models": [
            {"file": "sd_xl_base_1.0.safetensors", "folder": "checkpoints", "sha256": "b" * 64, "bytes": 1234, "mtime_ns": 1767000000000000000, "downloaded": True, "downloaded_at": "2026-01-31T09:30:00Z"}
        ]
    },
    "starter": {
        "rules": [
            {
                "key": "plain-background",
                "text": {"en": "A plain, flat background.", "it": "Uno sfondo semplice e piatto."},
                "defect": {"en": "busy background", "it": "sfondo complesso"},
                "acts": {"as": "prompt", "prompt": "plain flat background", "negative": "busy background"},
            }
        ]
    },
    "round": {
        "round": "potions-02",
        "kind": "choose",
        "family": "potions",
        "number": 2,
        "label": "after the new palette",
        "corrects": "potions-01",
        "created": "2026-01-31T09:00:00Z",
        "source": {"from": "folder", "path": "art/potions"},
        "uncommitted": [],
        "uncommitted_unknown": False,
        "replaces": "potions-01",
        "redone": [{"id": "red-potion-1", "subject": "red-potion", "type": "image", "file": "redone/1/red-potion-1.png", "why": "two objects", "pass": 1}],
        "items": [{"id": "red-potion-1", "type": "image", "subject": "red-potion", "file": "images/red-potion-1.png"}],
    },
    "checks": {
        "round": "potions-02",
        "at": "2026-01-31T09:30:00Z",
        "checks": [{"rule": "r-001", "command": "look-for-two", "state": "done", "items": {"red-potion-1": [{"text": "two objects", "frame": 2}]}}],
        "pitch": {"granny-1": {"median_hz": 180.0, "p10_hz": 170.0, "p90_hz": 190.0, "voiced": 0.9, "spread_semitones": 1.8}},
    },
    "view": {
        "title": "Potions, round 2",
        "lead": "Which ones to keep?",
        "project": "game",
        "language": "en",
        "round": {"round": "potions-02", "kind": "choose", "items": []},
        "reasons": ["dull glass"],
        "places": {"red-potion-1": {"file": "places/red-potion-1.png"}},
        "checks": {"red-potion-1": [{"text": "two objects"}]},
        "sounds": {"ready": True, "items": {}},
        "earlier": {"door": 2},
        "decided": {"decision": "kept", "decided": "2026-01-31T09:30:00Z", "round": "potions-01"},
        "redone": [{"subject": "red-potion", "file": "images/old.png", "why": "two objects"}],
    },
    "votes": {
        "round": "potions-02",
        "kind": "choose",
        "family": "potions",
        "note": "",
        "sent": "2026-01-31T09:30:00Z",
        "items": [{"id": "red-potion-1", "choice": "reject", "reasons": ["style"], "note": "too dark"}],
        "hypotheses": [
            {"defect": "thick outline", "text": "outline too thick", "items": ["red-potion-1"], "confirmed": False, "at": "2026-01-31T10:00:00Z", "by": "claude"}
        ],
        "sorted": {
            "verdict": ["The set is too dark."],
            "reasons": [{"items": ["red-potion-1"], "text": "The outline is heavy."}],
            "rules": [{"text": "Always a thin outline.", "defect": "thick outline", "proposed": "r-001"}],
            "taste": ["Prefers flat colours."],
            "other": ["Asks for a second round."],
            "page": ["The enlarged view is cut off."],
        },
    },
    "listening": {"target": -18.0, "items": {"door-1": {"sha256": "ab" * 32, "copy": {"file": "listening/door-1.mp3"}}}},
    "registry": {
        "approved": [
            {
                "id": "potions/red-potion",
                "family": "potions",
                "subject": "red potion",
                "type": "image",
                "round": "potions-02",
                "item": "red-potion-1",
                "files": {"file": "keepcool/approved/potions/red-potion/item.png", "large": "keepcool/approved/potions/red-potion/large.png"},
                "origin": {"from": "folder", "path": "art/potions", "file": "red-potion-1.png"},
                "approved": "2026-01-31T09:30:00Z",
                "product": {
                    "at": "2026-02-01T10:00:00Z",
                    "paths": ["game/potions/red.png"],
                    "earlier": [{"at": "2026-01-31T12:00:00Z", "paths": ["game/potions/old-red.png"]}],
                },
            },
            {
                "id": "potions/swing",
                "family": "potions",
                "subject": "swing",
                "type": "animation",
                "round": "potions-02",
                "item": "swing",
                "files": {"frames": [{"file": "keepcool/approved/potions/swing/frames/000.png", "ms": 80}]},
                "approved": "2026-01-31T09:30:00Z",
                "product": None,
            },
        ]
    },
    "page": {
        "id": "p-20260101-120000-abc123",
        "title": "Potions, round 2",
        "kind": "choose",
        "url": "http://127.0.0.1:8765/",
        "state": "open",
        "project": "/work/game",
        "answers": "/work/game/keepcool/rounds/potions-02/answers.json",
        "created": "2026-01-31T09:00:00Z",
        "updated": "2026-01-31T09:30:00Z",
        "expires": "2026-02-03T09:00:00Z",
    },
    "ruleview": {
        "title": "Proposed rule r-007",
        "lead": "Decide about the necks.",
        "project": "game",
        "language": "en",
        "proposal": "r-007",
        "guess": "The bottle is always drawn with two necks.",
        "rule": {"id": "r-007", "text": "A bottle has one neck."},
        "scopes": [{"level": "project"}],
        "acts": [{"as": "guidance"}],
        "evidence": [{"round": "potions-02", "item": "red-potion-1", "name": "red-potion", "file": "evidence/e1.png", "kept": "round"}],
        "contradicts": [{"rule": "r-003", "why": "it says the opposite", "text": "Bottles may have any number of necks."}],
        "taste": [{"id": "g1", "file": "style.md", "field": "bottles", "before": "a", "after": "b"}],
        "reasons": ["dull glass"],
    },
    "methodsview": {
        "title": "Which method of reduction?",
        "lead": "Tap a picture.",
        "skipped": {"dominant": "it needs a size"},
        "project": "game",
        "language": "en",
        "style": "icons",
        "family": "icons",
        "round": "icons-01",
        "size": {"height": 32},
        "subjects": [
            {
                "id": "potion",
                "name": "Potion",
                "original": "original/potion.png",
                "cells": [{"method": "average", "file": "average/potion.png", "w": 17, "h": 32, "c": 16}, {"method": "grid", "refused": "no grid of squares was found in the picture"}],
            }
        ],
        "methods": [{"name": "average", "description": "area average"}, {"name": "grid", "description": "finds the squares"}],
        "place": {"type": "row", "files": ["places/belt/ring.png"], "position": 0, "gap": 4},
        "notes": ["a note"],
        "refused": {"grid": {"vial.png": "no grid of squares was found in the picture"}},
        "again": True,
    },
    "draft": {
        "page": "p-20260101-120000-abc123",
        "revision": 3,
        "saved": "2026-01-31T09:20:00Z",
        "draft": {"red-potion-1": "like"},
    },
    "answers": {
        "page": "p-20260101-120000-abc123",
        "sent": "2026-01-31T09:30:00Z",
        "answers": {"red-potion-1": "reject"},
    },
    "proposal": {
        "id": "r-001",
        "rule": "r-001",
        "guess": "The outline is thick in all three.",
        "state": "waiting",
        "created": "2026-01-31T10:00:00Z",
        "scopes": [{"level": "family", "name": "potions"}, {"level": "style", "name": "icons-16"}],
        "acts": [{"as": "prompt", "prompt": "thin outline"}, {"as": "guidance"}],
        "evidence": [{"round": "potions-02", "item": "red-potion-1"}],
        "contradicts": [{"rule": "r-002", "text": "It asks for a heavy outline."}],
        "taste": [{"id": "k1", "file": "keepcool/styles/icons-16.json", "field": "look.outline", "before": "bold", "after": "thin"}],
        "proposed": {"text": "Thin outlines.", "scope": {"level": "family", "name": "potions"}, "acts": {"as": "prompt", "prompt": "thin outline"}, "defect": "thick outline"},
        "pending": {"rule": {"decision": "none"}},
        "answer": {"rule": {"decision": "none"}, "problems": []},
        "answered": "2026-01-31T11:00:00Z",
    },
    "style": {
        "prompt": "flat colours, thick outline",
        "negative": "photo, blurry",
        "parameters": {"cfg": 6.5, "steps": 25},
        "palette": ["#c0392b", "#f5e6c8"],
        "pixel": {"size": {"height": 32}, "steps": {"reduce": {"method": "dominant"}, "palette": {"colours": "style"}}, "methods": {"families": {"icons": "dominant"}}},
    },
    "recipe": {
        "family": "potions",
        "style": "flat",
        "workflow": "text-to-image",
        "subjects": [{"name": "red potion", "prompt": "a red potion in a glass bottle", "negative": "label", "style": "flat", "seeds": [4, 5], "parameters": {"steps": 40}}],
        "seeds": {"from": 1, "count": 8},
        "parameters": {"width": 1024, "height": 1024, "sampler": "dpmpp_2m", "scheduler": "karras", "denoise": 1, "checkpoint": "base.safetensors", "lora_strength": 0.8},
        "vram_gb": 12,
        "nodes": {"lora_strength": {"title": "style lora", "input": "strength_model"}},
        "models": ["flat-lora.safetensors"],
        "pixel": {"size": {"width": 32, "height": 32}, "steps": {"background": False}, "families": {"icons": {"margin": 1}}},
    },
    "plan": {
        "id": "plan-20260131093000-0a1b",
        "created": "2026-01-31T09:30:00Z",
        "recipe": "potions",
        "family": "potions",
        "kind": "choose",
        "subjects": ["red potion"],
        "images": 2,
        "at_most": 6,
        "digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "digests": {"recipe": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "workflow": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        "jobs": [{"item": "red-potion-1", "seed": 1}, {"item": "red-potion-2", "seed": 2}],
        "estimate": {"seconds_per_image": None, "samples": 0, "total_s": None, "at_most_s": None},
        "models": {"needed": ["base.safetensors"], "missing": [], "unlisted": [], "notes": []},
        "label": "first try",
        "rules": [{"id": "r-001", "scope": {"level": "project"}, "prompt": "sharp", "subjects": ["red potion"]}],
        "changes": {"since": None, "new": ["red potion"], "changed": {}, "same": [], "gone": []},
        "missing": {"count": 1, "subjects": ["red potion"]},
        "notes": [],
        "compare": {"family": "potions", "changed": {}, "pictures": [], "most": 8},
        "servers": {"order": ["desk"], "each": [], "unplaced": [], "memory": [], "notes": []},
    },
    "run": {
        "sent": [{"pass": 1, "item": "red-potion-1", "job": "j0", "out": "the job failed"}, {"pass": 1, "item": "red-potion-1", "job": "j1"}],
        "plan": "plan-20260131093000-0a1b",
        "client": "g0a1b2c3d4e5f",
        "passes": [
            {"number": 1, "action": "run", "state": "done", "items": [{"item": "red-potion-1", "state": "done", "file": "pass-1/a.png", "seed": 1, "job": "j1"}], "jobs": [{"item": "red-potion-1", "seed": 1}], "round": "potions-01", "started": "2026-01-31T09:31:00Z", "finished": "2026-01-31T09:32:00Z", "label": "first try"}
        ],
        "runner": {"pid": 4242, "began": "133800000000000000", "token": "abc"},
        "honours": {"desk": "0.4.2"},
        "ignores": {"gateway": "0.4.2"},
    },
    "combinations": {
        "decisions": [
            {
                "family": "potions",
                "combination": {"models": {"alpha.safetensors": "a" * 64, "style.safetensors": None}, "workflow": "b" * 64, "comfyui": "0.4.2"},
                "decision": "kept",
                "decided": "2026-01-31T09:30:00Z",
                "round": "potions-02",
            }
        ]
    },
    "pixelenv": {"python": "3.12.4", "pillow": "12.3.0", "numpy": "2.2.6", "made": "2026-01-31T09:30:00Z", "requirements": "0" * 64},
    "audioenv": {"python": "3.12.4", "numpy": "2.2.6", "scipy": "1.15.3", "soundfile": "0.13.1", "pyloudnorm": "0.2.0", "libsndfile": "1.2.2", "made": "2026-01-31T09:30:00Z", "requirements": "0" * 64},
    "pixelmade": {"files": {"red-potion-1.png": "a" * 64, "walk/001.png": "b" * 64}},
    "provenance": {
        "generator": "make-sfx",
        "generator_version": "1.2.0",
        "parameters": {"material": "wood"},
        "seed": 7,
        "layers": [{"source": "a sound library", "file": "door.wav", "license": "CC0", "address": "https://example.org/sounds/1"}],
        "workflow": {"name": "music"},
        "models": [{"file": "m.safetensors"}],
        "prompt": "a wooden door",
        "negative": "reverb",
        "comfyui": "0.4.2",
    },
    "soundjob": {
        "item": "door-1",
        "recipe": {"name": "sfx", "family": "sfx", "sound": {"genre": "effect", "duration": 1.5}, "parameters": {"material": "wood"}},
        "subject": "door",
        "variant": 1,
        "seed": 11,
        "prompt": "a wooden door closing, dry",
        "negative": "reverb",
        "rules": [{"id": "r-001", "scope": {"level": "project"}, "prompt": "dry", "negative": "reverb"}],
        "out": "/work/out",
        "voice": {"description": "an old woman, warm and tired", "text": "Hello, who is there?", "language": "en", "candidates": 4, "band": {"between_hz": [120, 220]}},
    },
    "parts": {
        "parts": ["head", "sword"],
        "frames": [{"size": [4, 3], "masks": {"head": [1, 2, 9]}, "points": {"origin": [0, 0]}}],
    },
    "sources": {
        "items": [
            {
                "subject": "knight-walk",
                "family": "creatures",
                "frames": [{"file": "walk-01.png", "ms": 80}, {"file": "walk-02.png", "ms": 120}],
                "scene": "meadow",
            }
        ]
    },
}


#: For each type a field may declare, a value that is not of that type.
#: A field that cannot be there with another of the same kind, so that no sample has both (a recipe is made by a workflow or by a command).
EXCLUDES = {"recipe": {"generator"}}

WRONG = {"array or object": 7, "string": 7, "integer": "7", "number": "7", "boolean": "yes", "object": [], "array": {}, "timestamp": "2026-01-31 09:30"}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "data.json"

    def put(self, document: object) -> Path:
        self.path.write_text(json.dumps(document), encoding="utf-8")
        return self.path

    def stored(self, kind: str, /, **changes: object) -> dict:
        """A sample as it sits on disk, with its envelope."""
        return {"format": f"keepcool/{kind}", "version": formats.KINDS[kind].version, **SAMPLES[kind], **changes}

    def refused(self, kind: "str | Kind", *expected: str) -> str:
        """Reading self.path must fail, and the message must name the file and say each expected thing."""
        with self.assertRaises(FormatError) as caught:
            formats.read(self.path, kind)
        message = str(caught.exception)
        for piece in (self.path.name, *expected):
            self.assertIn(piece, message)
        return message


class EveryKind(Case):
    def test_every_kind_has_a_sample(self) -> None:
        self.assertEqual(set(SAMPLES), set(formats.KINDS))

    def test_what_is_written_is_read_back_with_its_envelope(self) -> None:
        for kind, sample in SAMPLES.items():
            with self.subTest(kind=kind):
                formats.write(self.path, kind, sample)
                self.assertEqual(formats.read(self.path, kind), self.stored(kind))

    def test_the_file_starts_with_format_and_version(self) -> None:
        for kind in SAMPLES:
            with self.subTest(kind=kind):
                formats.write(self.path, kind, SAMPLES[kind])
                text = self.path.read_bytes().decode("utf-8")
                self.assertTrue(text.startswith('{\n  "format": "keepcool/%s",\n  "version": %d,' % (kind, formats.KINDS[kind].written_version(SAMPLES[kind]))), text[:80])
                self.assertTrue(text.endswith("}\n"))
                self.assertNotIn("\r", text)

    def test_a_newer_version_is_refused_and_the_file_left_alone(self) -> None:
        for kind in SAMPLES:
            with self.subTest(kind=kind):
                newer = formats.KINDS[kind].version + 1
                self.put(self.stored(kind, version=newer))
                before = self.path.read_bytes()
                self.refused(kind, f"version {newer}", kind, "Update the KeepCool plugin")
                self.assertEqual(self.path.read_bytes(), before)

    def test_a_version_that_is_not_a_whole_number_is_refused(self) -> None:
        for kind in SAMPLES:
            for version in ("1", 1.0, 0, -1, True, None, [1]):
                with self.subTest(kind=kind, version=version):
                    self.put(self.stored(kind, version=version))
                    self.refused(kind, '"version"')

    def test_a_file_without_version_is_refused(self) -> None:
        for kind in SAMPLES:
            with self.subTest(kind=kind):
                document = self.stored(kind)
                del document["version"]
                self.put(document)
                self.refused(kind, '"version"')

    def test_a_missing_required_field_is_named(self) -> None:
        for kind in SAMPLES:
            for name in formats.KINDS[kind].required:
                with self.subTest(kind=kind, field=name):
                    document = self.stored(kind)
                    del document[name]
                    self.put(document)
                    self.refused(kind, f'"{name}" is missing')
                    with self.assertRaisesRegex(FormatError, f'"{name}" is missing'):
                        formats.write(self.folder / "other.json", kind, {k: v for k, v in SAMPLES[kind].items() if k != name})
                    self.assertFalse((self.folder / "other.json").exists())


    def test_every_declared_field_is_in_its_sample(self) -> None:
        for name, kind in formats.KINDS.items():
            with self.subTest(kind=name):
                self.assertEqual(set(SAMPLES[name]), set(kind.required) | set(kind.optional) - EXCLUDES.get(name, set()))

    def test_every_declared_field_refuses_a_value_of_another_type(self) -> None:
        for name, kind in formats.KINDS.items():
            for field, expected in {**kind.required, **kind.optional}.items():
                with self.subTest(kind=name, field=field):
                    self.put(self.stored(name, **{field: WRONG[expected]}))
                    self.refused(name, f'field "{field}" must be')

    def test_every_list_of_objects_refuses_an_element_that_is_not_one(self) -> None:
        for name, kind in formats.KINDS.items():
            for field in kind.object_lists:
                with self.subTest(kind=name, field=field):
                    self.put(self.stored(name, **{field: [42]}))
                    self.refused(name, f'"{field}"[0] must be an object')


class Envelope(Case):
    def test_a_file_of_another_kind_is_refused(self) -> None:
        self.put(self.stored("rules"))
        self.refused("votes", "keepcool/rules", "keepcool/votes")

    def test_a_file_without_format_is_refused(self) -> None:
        self.put({"version": 1, "rules": []})
        self.refused("rules", '"format"', "keepcool/rules")

    def test_text_that_is_not_json_is_refused_with_the_line(self) -> None:
        self.path.write_text('{\n  "format": "keepcool/rules",\n  "version": 1,,\n}', encoding="utf-8")
        self.refused("rules", "not valid JSON", "line 3")

    def test_a_top_level_that_is_not_an_object_is_refused(self) -> None:
        self.put([self.stored("rules")])
        self.refused("rules", "JSON object", "an array")

    def test_nan_is_refused_on_both_sides(self) -> None:
        self.path.write_text('{"format": "keepcool/config", "version": 1, "rounds_without_approval": NaN}', encoding="utf-8")
        self.refused("config", "not valid JSON")
        with self.assertRaises(FormatError):
            formats.write(self.folder / "other.json", "config", {"pages": {"zoom": float("nan")}})
        self.assertEqual([p.name for p in self.folder.iterdir()], ["data.json"])

    def test_nesting_too_deep_to_read_is_refused(self) -> None:
        self.path.write_text('{"format": "keepcool/rules", "version": 1, "rules": ' + "[" * 100000 + "]" * 100000 + "}", encoding="utf-8")
        self.refused("rules", "not valid JSON", "nested")

    def test_an_unknown_kind_is_refused_with_the_known_ones(self) -> None:
        with self.assertRaisesRegex(FormatError, "rules"):
            formats.read(self.put({}), "recipes-of-tomorrow")

    def test_a_missing_file_is_the_usual_error(self) -> None:
        with self.assertRaises(FileNotFoundError):
            formats.read(self.folder / "absent.json", "rules")

    def test_a_utf8_signature_is_accepted(self) -> None:
        self.path.write_bytes(b"\xef\xbb\xbf" + json.dumps(self.stored("sources")).encode("utf-8"))
        self.assertEqual(formats.read(self.path, "sources")["items"][0]["subject"], "knight-walk")

    def test_writing_a_document_read_as_another_kind_is_refused(self) -> None:
        with self.assertRaisesRegex(FormatError, "keepcool/rules"):
            formats.write(self.path, "registry", {**self.stored("rules"), "approved": []})
        self.assertFalse(self.path.exists())

    def test_writing_a_document_of_another_version_is_refused(self) -> None:
        with self.assertRaisesRegex(FormatError, "version 7"):
            formats.write(self.path, "rules", {"version": 7, "rules": []})
        self.assertFalse(self.path.exists())


class Fields(Case):
    def test_a_field_of_the_wrong_type_is_named_with_both_types(self) -> None:
        self.put(self.stored("rules", rules={"r-001": "One subject per image."}))
        self.refused("rules", '"rules"', "an array", "an object")

    def test_true_is_not_a_whole_number(self) -> None:
        self.put(self.stored("config", rounds_without_approval=True))
        self.refused("config", '"rounds_without_approval"', "an integer", "a boolean")

    def test_an_optional_field_may_be_missing_but_not_mistyped(self) -> None:
        formats.write(self.path, "config", {})
        self.assertEqual(formats.read(self.path, "config"), {"format": "keepcool/config", "version": 1})
        with self.assertRaisesRegex(FormatError, '"models"'):
            formats.write(self.path, "config", {"models": "sdxl-base"})

    def test_a_round_kind_outside_the_three_is_refused(self) -> None:
        self.put(self.stored("votes", kind="maybe"))
        self.refused("votes", '"kind"', '"maybe"', "explore, choose, verdict")

    def test_a_page_state_outside_the_known_ones_is_refused(self) -> None:
        self.put(self.stored("page", state="draft"))
        self.refused("page", '"state"', '"draft"', "open, sent, collected, expired, cancelled")

    def test_an_element_that_is_not_an_object_is_refused_with_its_position(self) -> None:
        self.put(self.stored("rules", rules=[{"id": "r-001"}, "no shadows"]))
        self.refused("rules", '"rules"[1]', "an object", "a string")

    def test_a_page_address_must_stay_on_this_machine(self) -> None:
        for url in ("http://localhost:9000/review/", "http://127.0.0.1:8765/"):
            with self.subTest(url=url):
                formats.write(self.path, "page", {**SAMPLES["page"], "url": url})
        elsewhere = ("http://example.com/", "http://127.0.0.1.example.com/", "https://127.0.0.1:8765/", "file:///work/page.html")
        broken = ("127.0.0.1:8765", "http://[::1/", " http://127.0.0.1:8765/", "http://127.0.0.1:8765/a b", "http://127.0.0.1:99999/")
        broken += ("http://127.0.0.1:abc/", "http://someone:secret@localhost/")
        for url in elsewhere + broken:
            with self.subTest(url=url):
                with self.assertRaisesRegex(FormatError, '"url"'):
                    formats.write(self.path, "page", {**SAMPLES["page"], "url": url})

    def test_a_time_is_utc_to_the_second_and_nothing_else(self) -> None:
        for value in ("2026-01-31T09:30:00", "2026-01-31T09:30:00+01:00", "2026-1-31T09:30:00Z", "2026-01-31T09:30:00.5Z", "soon"):
            with self.subTest(value=value):
                self.put(self.stored("page", expires=value))
                self.refused("page", '"expires"', "2026-01-31T09:30:00Z")

    def test_the_time_helper_writes_what_the_files_accept(self) -> None:
        formats.write(self.path, "page", {**SAMPLES["page"], "updated": formats.timestamp()})
        one_hour_east = datetime(2026, 1, 31, 10, 30, tzinfo=timezone(timedelta(hours=1)))
        self.assertEqual(formats.timestamp(one_hour_east), "2026-01-31T09:30:00Z")
        with self.assertRaises(ValueError):
            formats.timestamp(datetime(2026, 1, 31, 10, 30))

    def test_fields_this_version_does_not_know_are_kept(self) -> None:
        formats.write(self.path, "registry", {"approved": [], "added_by_a_later_release": {"x": 1}})
        self.assertEqual(formats.read(self.path, "registry")["added_by_a_later_release"], {"x": 1})

    def test_several_problems_are_reported_together(self) -> None:
        document = self.stored("votes", kind="maybe", items={})
        del document["round"]
        self.put(document)
        self.refused("votes", '"round" is missing', '"kind"', '"items"')


class StarterKind(Case):
    def starter(self, **changes: object) -> dict:
        made = {**SAMPLES["starter"]["rules"][0], **changes}
        return {k: v for k, v in made.items() if v is not None}

    def test_a_starter_rule_that_is_malformed_is_refused_and_named(self) -> None:
        refusals = [
            ({"key": None}, '"key"'), ({"key": ""}, '"key"'), ({"key": 3}, '"key"'),
            ({"text": None}, '"text"'), ({"text": "A plain background."}, '"text"'),
            ({"text": {"en": "A plain background."}}, '"it"'), ({"text": {"it": "Uno sfondo."}}, '"en"'),
            ({"text": {"en": "", "it": "Uno sfondo."}}, '"en"'), ({"text": {"en": "x", "it": 4}}, '"it"'),
            ({"defect": None}, '"defect"'), ({"defect": {"en": "busy background"}}, '"it"'),
            ({"acts": None}, '"acts"'), ({"acts": {"as": "magic"}}, '"as"'), ({"acts": {"as": "prompt"}}, "prompt or a negative"),
            ({"scope": {"level": "style"}}, '"name"'),
        ]
        for change, fragment in refusals:
            with self.subTest(change=change):
                self.put(self.stored("starter", rules=[self.starter(**change)]))
                self.refused("starter", '"plain-background"' if change.get("key", "x") == "x" else "rules", fragment)

    def test_two_starter_rules_cannot_share_a_key(self) -> None:
        self.put(self.stored("starter", rules=[self.starter(), self.starter()]))
        self.refused("starter", '"plain-background"', "twice")

    def test_every_kind_of_acts_and_a_scope_are_accepted(self) -> None:
        for acts in ({"as": "guidance"}, {"as": "prompt", "negative": "shadow"}, {"as": "check", "command": "two-objects"}):
            with self.subTest(acts=acts):
                formats.write(self.path, "starter", {"rules": [self.starter(acts=acts, scope={"level": "family", "name": "potions"})]})


class RegistryKind(Case):
    def entry(self, **changes: object) -> dict:
        return {**SAMPLES["registry"]["approved"][0], **changes}

    def read_with(self, *entries: dict) -> None:
        self.put(self.stored("registry", approved=list(entries)))

    def test_the_sample_is_read_back_as_it_was_written(self) -> None:
        formats.write(self.path, "registry", SAMPLES["registry"])
        self.assertEqual(formats.read(self.path, "registry")["approved"], SAMPLES["registry"]["approved"])

    def test_an_entry_that_lacks_what_it_is_made_of_is_refused_and_named(self) -> None:
        self.read_with({"id": "potions/red-potion", "round": "potions-02"})
        self.refused("registry", '"potions/red-potion"', '"family"', '"subject"', '"item"', '"files"', '"approved"')

    def test_what_is_the_wrong_kind_of_thing_is_refused(self) -> None:
        for change, words in (
            ({"files": []}, '"files"'),
            ({"files": {}}, '"files"'),
            ({"files": {"file": 3}}, '"file"'),
            ({"files": {"frames": []}}, '"frames"'),
            ({"files": {"frames": [{"ms": 80}]}}, '"frames"'),
            ({"files": {"file": "a.png", "large": 1}}, '"large"'),
            ({"approved": "yesterday"}, '"approved"'),
            ({"origin": "somewhere"}, '"origin"'),
            ({"product": "done"}, '"product"'),
            ({"product": {"at": "2026-02-01T10:00:00Z", "paths": "a.png"}}, '"paths"'),
            ({"product": {"at": "today", "paths": []}}, '"at"'),
            ({"product": {"at": "2026-02-01T10:00:00Z", "paths": [1]}}, '"paths"'),
            ({"product": {"at": "2026-02-01T10:00:00Z", "paths": [], "earlier": [{"paths": []}]}}, '"earlier"'),
        ):
            with self.subTest(change=change):
                self.read_with(self.entry(**change))
                self.refused("registry", '"potions/red-potion"', words)

    def test_a_path_that_leaves_the_project_is_refused(self) -> None:
        for path in ("/etc/passwd", "C:/Windows/x.png", "\\\\host\\share\\x.png", "a/../../b.png", "a\0b"):
            with self.subTest(path=path):
                self.read_with(self.entry(files={"file": path}))
                self.refused("registry", '"files"')
                self.read_with(self.entry(product={"at": "2026-02-01T10:00:00Z", "paths": [path]}))
                self.refused("registry", '"paths"')

    def test_an_id_or_an_item_cannot_be_there_twice(self) -> None:
        self.read_with(self.entry(), self.entry(item="other"))
        self.refused("registry", '"potions/red-potion"', "twice")
        self.read_with(self.entry(), self.entry(id="potions/red-potion-2"))
        self.refused("registry", "potions-02", "red-potion-1", "twice")

    def series(self, **changes: object) -> dict:
        members = [{"item": "door-1", "file": "keepcool/approved/doors/door/series/001-door-1.flac"}, {"item": "door-2", "file": "keepcool/approved/doors/door/series/002-door-2.flac"}]
        return {**self.entry(id="doors/door", family="doors", subject="door", type="audio", round="doors-01", item="door-1"), "files": {"series": members}, "series": 2, "items": ["door-1", "door-2"], **changes}

    def test_a_series_of_sounds_is_version_2_and_a_registry_without_one_stays_version_1(self) -> None:
        formats.write(self.path, "registry", {"approved": [self.series()]})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 2)
        self.assertEqual(formats.read(self.path, "registry")["approved"][0]["items"], ["door-1", "door-2"])
        formats.write(self.path, "registry", SAMPLES["registry"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 1)

    def test_a_registry_written_as_version_1_is_still_read(self) -> None:
        self.put({"format": "keepcool/registry", "version": 1, **SAMPLES["registry"]})
        self.assertEqual(formats.read(self.path, "registry")["approved"], SAMPLES["registry"]["approved"])

    def test_a_series_that_is_not_whole_is_refused_and_named(self) -> None:
        for change, words in (
            ({"series": 1}, '"series"'),
            ({"items": ["door-2", "door-1"]}, '"items"'),
            ({"replaces": "doors/door-0"}, '"replaces"'),
            ({"files": {"series": []}}, '"series"'),
            ({"files": {"series": [{"item": "door-1", "file": "../x.flac"}]}, "items": ["door-1"]}, '"series"'),
            ({"files": {"series": [{"item": "a", "file": "a.flac"}, {"item": "a", "file": "b.flac"}]}, "items": ["a", "a"]}, "twice"),
            ({"files": {"series": [{"item": "a", "file": "a.flac"}], "file": "a.flac"}, "items": ["a"]}, '"files"'),
        ):
            with self.subTest(change=change):
                self.read_with(self.series(**change))
                self.refused("registry", '"doors/door"', words)

    def test_the_members_of_a_series_count_as_items_of_their_round(self) -> None:
        self.read_with(self.series(), self.series(id="doors/door-2", item="door-2", items=["door-2"], files={"series": [{"item": "door-2", "file": "x.flac"}]}, series=2))
        self.refused("registry", "doors-01", "door-2", "twice")

    def test_a_series_that_carries_the_sounds_of_the_one_it_replaced_is_whole(self) -> None:
        old = self.series()
        new = self.series(id="doors/door-2", round="doors-02", replaces=["doors/door"], item="door-1", items=["door-1", "door-3"],
                          files={"series": [{"item": "door-1", "file": "a.flac", "round": "doors-01"}, {"item": "door-3", "file": "b.flac"}]})
        self.read_with(old, new)
        formats.write(self.path, "registry", {"approved": [old, new]})
        self.assertEqual(formats.read(self.path, "registry")["approved"][1]["files"]["series"][0]["round"], "doors-01")
        self.read_with(old, {**new, "replaces": []})  # when it replaces nothing, the same sounds are kept twice
        self.refused("registry", "doors-01", "twice")
        self.read_with({**new, "files": {"series": [{"item": "door-1", "file": "a.flac", "round": 3}, {"item": "door-3", "file": "b.flac"}]}})
        self.refused("registry", '"round"')

    def test_a_field_of_a_later_release_is_kept(self) -> None:
        formats.write(self.path, "registry", {"approved": [self.entry(licence="mit")]})
        self.assertEqual(formats.read(self.path, "registry")["approved"][0]["licence"], "mit")


class ConfigHook(Case):
    def test_the_hook_is_the_name_of_a_command_as_text(self) -> None:
        self.put(self.stored("config", hook=["carry"]))
        self.refused("config", '"hook"', "a string")


class MachineKind(Case):
    def test_a_machine_with_nothing_about_comfyui_is_fine(self) -> None:
        formats.write(self.path, "machine", {})
        formats.write(self.path, "machine", {"comfyui": {}, "load": {}})

    def test_the_address_is_a_text_that_is_not_empty(self) -> None:
        for url in ("", "  "):
            self.put(self.stored("machine", comfyui={"url": url}))
            self.refused("machine", '"url"', "address of ComfyUI")

    def test_the_start_command_is_a_list_of_texts_or_nothing(self) -> None:
        formats.write(self.path, "machine", {"comfyui": {"start_command": None}})
        formats.write(self.path, "machine", {"comfyui": {"start_command": ["python", "main.py", "--port", "8188"]}})
        for command in ("python main.py", [], [""], ["  "], ["python", 3], ["python", ""], ["pyth\0on"], [["python"]], {"run": ["python"]}, 7):
            with self.subTest(command=command):
                self.put(self.stored("machine", comfyui={"start_command": command}))
                self.refused("machine", '"start_command"', "list of arguments")

    def test_the_limits_of_load_are_numbers_from_zero(self) -> None:
        formats.write(self.path, "machine", {"load": {"wait_above_gpu_percent": 0, "wait_below_free_vram_mb": 0}})
        formats.write(self.path, "machine", {"load": {"wait_above_gpu_percent": 100, "wait_below_free_vram_mb": 1.5}})
        for name, value in (("wait_above_gpu_percent", -1), ("wait_above_gpu_percent", 100.5), ("wait_below_free_vram_mb", -0.1), ("wait_below_free_vram_mb", "2048"), ("wait_above_gpu_percent", True), ("wait_below_free_vram_mb", None), ("wait_above_gpu_percent", float("inf"))):
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(FormatError, f'"{name}"'):
                    formats.write(self.path, "machine", {"load": {name: value}})

    def test_all_the_problems_come_in_one_message(self) -> None:
        self.put(self.stored("machine", comfyui={"url": "", "start_command": []}, load={"wait_above_gpu_percent": 500}))
        self.refused("machine", '"url"', '"start_command"', '"wait_above_gpu_percent"')

    def test_other_keys_and_other_fields_are_kept(self) -> None:
        formats.write(self.path, "machine", {"comfyui": {"url": "http://127.0.0.1:1", "folder": "x"}, "load": {"later": 1}, "projects": [], "later": True})
        document = formats.read(self.path, "machine")
        self.assertEqual((document["comfyui"]["folder"], document["load"]["later"], document["later"]), ("x", 1, True))


class ServerKind(Case):
    def test_the_process_number_is_one_or_more(self) -> None:
        for pid in (0, -5):
            self.put(self.stored("server", pid=pid))
            self.refused("server", '"pid"', "1 or more")

    def test_the_command_is_a_list_of_texts(self) -> None:
        for command in ([], [""], ["python", 3]):
            self.put(self.stored("server", command=command))
            self.refused("server", '"command"', "list of arguments")

    def test_the_moment_may_be_missing_from_what_the_system_says(self) -> None:
        formats.write(self.path, "server", {**SAMPLES["server"], "began": ""})
        self.assertEqual(formats.read(self.path, "server")["began"], "")


class RulesKind(Case):
    def test_a_rule_without_its_other_fields_is_refused_when_read(self) -> None:
        self.put(self.stored("rules", rules=[{"id": "r-001", "text": "One subject per image.", "state": "active"}]))
        self.refused("rules", '"r-001"', '"scope"', '"acts"', '"defect"', '"origin"')

    def test_the_sample_rule_is_read_back_as_it_was_written(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        self.assertEqual(formats.read(self.path, "rules")["rules"], SAMPLES["rules"]["rules"])


class ChecksKind(Case):
    def one(self, **changes: object) -> dict:
        return {"rule": "r-001", "command": "look", "state": "done", "items": {}, **changes}

    def read_with(self, *checks: dict) -> None:
        self.put(self.stored("checks", checks=list(checks)))

    def test_the_sample_is_read_back_as_it_was_written(self) -> None:
        formats.write(self.path, "checks", SAMPLES["checks"])
        self.assertEqual(formats.read(self.path, "checks")["checks"], SAMPLES["checks"]["checks"])

    def test_every_state_is_accepted_and_a_problem_goes_with_the_ones_that_failed(self) -> None:
        for state in formats.CHECK_STATES:
            with self.subTest(state=state):
                self.read_with(self.one(state=state, problem="it said so"))
                self.assertEqual(formats.read(self.path, "checks")["checks"][0]["state"], state)

    def test_a_state_that_is_not_known_is_refused_and_the_known_ones_are_listed(self) -> None:
        self.read_with(self.one(state="passed"))
        self.refused("checks", '"checks"[0]', '"state"', "not approved")

    def test_a_check_without_its_rule_or_command_is_refused_and_named(self) -> None:
        self.read_with({"state": "done", "items": {}})
        self.refused("checks", '"checks"[0]', '"rule"', '"command"')

    def test_the_items_of_a_check_are_lists_of_texts_with_an_optional_frame(self) -> None:
        for items in ({"a": "two objects"}, {"a": [{"text": ""}]}, {"a": [{"text": "x", "frame": -1}]}, {"a": [{"text": "x", "frame": True}]}, {"a": [{"frame": 1}]}, {"": [{"text": "x"}]}, [], {"a": [3]}):
            with self.subTest(items=items):
                self.read_with(self.one(items=items))
                self.refused("checks", '"checks"[0]')

    def test_a_problem_must_be_a_text(self) -> None:
        self.read_with(self.one(state="failed", problem=3))
        self.refused("checks", '"problem"')


class RoundRedone(Case):
    def one(self, **changes: object) -> dict:
        return {**SAMPLES["round"]["redone"][0], **changes}

    def read_with(self, *redone: object) -> None:
        self.put(self.stored("round", redone=list(redone)))

    def test_the_sample_is_read_back_as_it_was_written(self) -> None:
        formats.write(self.path, "round", SAMPLES["round"])
        self.assertEqual(formats.read(self.path, "round")["redone"], SAMPLES["round"]["redone"])

    def test_a_picture_with_frames_and_a_sound_and_a_title_and_how_are_accepted(self) -> None:
        frames = {"id": "walk", "subject": "walk", "type": "animation", "frames": [{"file": "redone/2/000.png", "ms": 80}], "why": "jumps", "how": "smoothed", "title": "Walk", "pass": 2}
        sound = {"id": "cry", "subject": "cry", "type": "audio", "file": "redone/3/cry.wav", "why": "clicks", "pass": 1}
        self.read_with(self.one(), frames, sound)
        self.assertEqual(len(formats.read(self.path, "round")["redone"]), 3)

    def test_an_entry_that_lacks_what_it_is_made_of_is_refused_and_named(self) -> None:
        for name in ("id", "subject", "type", "why", "pass"):
            with self.subTest(name=name):
                self.read_with({key: value for key, value in self.one().items() if key != name})
                self.refused("round", '"redone"[0]', f'"{name}"')

    def test_one_file_or_frames_and_only_one(self) -> None:
        both = self.one(frames=[{"file": "redone/1/000.png", "ms": 80}])
        neither = {key: value for key, value in self.one().items() if key != "file"}
        for entry in (both, neither):
            with self.subTest(entry=sorted(entry)):
                self.read_with(entry)
                self.refused("round", '"redone"[0]', '"file"', '"frames"')

    def test_the_pass_is_one_or_two_and_nothing_else(self) -> None:
        for number in (0, 3, True, "1", 1.0):
            with self.subTest(number=number):
                self.read_with(self.one(**{"pass": number}))
                self.refused("round", '"redone"[0]', '"pass"')

    def test_a_file_that_leaves_the_round_is_refused(self) -> None:
        for name in ("../x.png", "/x.png", "c:/x.png"):
            with self.subTest(name=name):
                self.read_with(self.one(file=name))
                self.refused("round", '"redone"[0]', "path")

    def test_the_round_that_is_replaced_must_be_a_text(self) -> None:
        self.put(self.stored("round", replaces=["potions-01"]))
        self.refused("round", '"replaces"')


class Writing(Case):
    def test_invalid_data_leaves_the_old_file_as_it_was(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        before = self.path.read_bytes()
        with self.assertRaises(FormatError):
            formats.write(self.path, "rules", {"rules": "none"})
        self.assertEqual(self.path.read_bytes(), before)

    def test_nothing_else_is_left_in_the_folder(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        formats.write(self.path, "rules", {"rules": []})
        self.assertEqual([p.name for p in self.folder.iterdir()], ["data.json"])
        self.assertEqual(formats.read(self.path, "rules")["rules"], [])

    def test_missing_folders_are_created(self) -> None:
        path = self.folder / "keepcool" / "votes" / "potions-02.json"
        formats.write(path, "votes", SAMPLES["votes"])
        self.assertEqual(formats.read(path, "votes")["round"], "potions-02")

    def test_letters_outside_ascii_are_written_as_they_are(self) -> None:
        formats.write(self.path, "page", {**SAMPLES["page"], "title": "Crème brûlée, déjà vu"})
        self.assertIn("Crème brûlée, déjà vu", self.path.read_bytes().decode("utf-8"))
        self.assertEqual(formats.read(self.path, "page")["title"], "Crème brûlée, déjà vu")

    def test_data_that_is_not_an_object_is_refused(self) -> None:
        with self.assertRaisesRegex(FormatError, "an array"):
            formats.write(self.path, "rules", [{"id": "r-001"}])  # type: ignore[arg-type]
        self.assertFalse(self.path.exists())

    def test_a_file_that_stays_locked_keeps_its_content_and_leaves_no_scraps(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        before = self.path.read_bytes()
        with mock.patch.object(formats.os, "replace", side_effect=PermissionError("locked")) as replace:
            with mock.patch.object(formats, "_REPLACE_WAIT_S", 0):
                with self.assertRaises(PermissionError):
                    formats.write(self.path, "rules", {"rules": []})
        self.assertGreater(replace.call_count, 1, "a locked file is tried more than once")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["data.json"])

    def test_text_that_cannot_be_encoded_is_refused_before_touching_the_folder(self) -> None:
        with self.assertRaisesRegex(FormatError, "cannot be written"):
            formats.write(self.path, "page", {**SAMPLES["page"], "title": "Potions " + chr(0xD83D)})
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_key_that_is_not_text_is_refused_with_its_place(self) -> None:
        for data, place in (({"pages": {1: "a", "1": "b"}}, '"pages"'), ({"models": [{"sdxl": {None: 1}}]}, '"models"[0]["sdxl"]')):
            with self.subTest(place=place):
                with self.assertRaises(FormatError) as caught:
                    formats.write(self.path, "config", data)
                self.assertIn(place, str(caught.exception))
                self.assertIn("not a string", str(caught.exception))
        self.assertEqual(list(self.folder.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "permission bits and links as POSIX has them")
    def test_a_replaced_file_keeps_its_permissions_and_a_new_one_is_not_private(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        fresh = stat.S_IMODE(self.path.stat().st_mode)
        plain = self.folder / "plain.txt"
        plain.write_text("x", encoding="utf-8")
        self.assertEqual(fresh, stat.S_IMODE(plain.stat().st_mode), "a new data file gets the permissions of any new file")
        os.chmod(self.path, 0o640)
        formats.write(self.path, "rules", {"rules": []})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    @unittest.skipUnless(os.name == "posix", "permission bits and links as POSIX has them")
    def test_a_link_goes_on_pointing_at_the_file_that_is_replaced(self) -> None:
        real = self.folder / "elsewhere" / "rules.json"
        formats.write(real, "rules", SAMPLES["rules"])
        os.symlink(real, self.path)
        formats.write(self.path, "rules", {"rules": []})
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(formats.read(real, "rules")["rules"], [])

    def test_the_caller_s_data_is_not_changed(self) -> None:
        data = {"rules": []}
        formats.write(self.path, "rules", data)
        self.assertEqual(data, {"rules": []})

    def test_a_file_held_open_for_a_moment_by_a_reader_is_still_replaced(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        opened = threading.Event()

        def reader() -> None:
            with open(self.path, encoding="utf-8"):
                opened.set()
                time.sleep(0.3)

        thread = threading.Thread(target=reader)
        thread.start()
        self.assertTrue(opened.wait(5))
        try:
            formats.write(self.path, "rules", {"rules": []})
        finally:
            thread.join()
        self.assertEqual(formats.read(self.path, "rules")["rules"], [])
        self.assertEqual([p.name for p in self.folder.iterdir()], ["data.json"])


    def test_a_file_being_replaced_just_then_is_read_a_moment_later(self) -> None:
        formats.write(self.path, "rules", SAMPLES["rules"])
        real_read, refusals = Path.read_text, []

        def refused_twice(path: Path, *args: object, **options: object) -> str:
            if len(refusals) < 2:
                refusals.append(path)
                raise PermissionError("being replaced")
            return real_read(path, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Path, "read_text", refused_twice):
            self.assertEqual(formats.read(self.path, "rules")["rules"], SAMPLES["rules"]["rules"])
        self.assertEqual(len(refusals), 2)


class Nesting(Case):
    """Data nested more deeply than Python can look into is refused in words, not with a crash."""

    def test_data_nested_too_deeply_is_a_format_error(self) -> None:
        deep: object = []
        for _ in range(100_000):
            deep = [deep]
        for write in (formats.write, formats.create):
            with self.subTest(write=write.__name__):
                with self.assertRaises(formats.FormatError) as caught:
                    write(self.path, "draft", {"page": "p-1", "revision": 1, "saved": "2026-01-31T09:30:00Z", "draft": {"x": deep}})
                self.assertIn("nested too deeply", str(caught.exception))
                self.assertFalse(self.path.exists())
        self.assertEqual(list(self.folder.iterdir()), [])


class Creating(Case):
    """create() is write() for a file that must not be there yet."""

    def test_a_new_file_is_written_like_any_other(self) -> None:
        path = self.folder / "new" / "answers.json"
        formats.create(path, "answers", SAMPLES["answers"])
        self.assertEqual(formats.read(path, "answers")["answers"], SAMPLES["answers"]["answers"])
        self.assertEqual([p.name for p in path.parent.iterdir()], ["answers.json"])

    def test_a_file_that_is_there_stays_as_it_was(self) -> None:
        path = self.folder / "answers.json"
        path.write_text("anything at all", encoding="utf-8")
        with self.assertRaises(formats.AlreadyThere) as caught:
            formats.create(path, "answers", SAMPLES["answers"])
        self.assertIsInstance(caught.exception, FileExistsError)  # what a caller that knows nothing of AlreadyThere catches
        self.assertEqual(path.read_text(encoding="utf-8"), "anything at all")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["answers.json"])

    def test_invalid_data_creates_nothing(self) -> None:
        with self.assertRaises(FormatError):
            formats.create(self.folder / "sub" / "answers.json", "answers", {"page": 1})
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_of_many_at_once_exactly_one_creates_the_file(self) -> None:
        path = self.folder / "answers.json"
        together = threading.Barrier(8)
        created: list = []
        refused: list = []

        def create(who: int) -> None:
            together.wait(5)
            try:
                formats.create(path, "answers", {**SAMPLES["answers"], "answers": {"who": who}})
                created.append(who)
            except formats.AlreadyThere:
                refused.append(who)

        threads = [threading.Thread(target=create, args=(who,)) for who in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual((len(created), len(refused)), (1, 7))
        self.assertEqual(formats.read(path, "answers")["answers"], {"who": created[0]})
        self.assertEqual([p.name for p in self.folder.iterdir()], ["answers.json"])

    @unittest.skipIf(os.name == "nt", "on Windows the file is made by a rename, which needs no links")
    def test_a_disk_without_links_still_never_writes_over(self) -> None:
        path = self.folder / "answers.json"
        with mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links here")):
            formats.create(path, "answers", SAMPLES["answers"])
            before = path.read_bytes()
            with self.assertRaises(formats.AlreadyThere):
                formats.create(path, "answers", {**SAMPLES["answers"], "answers": {"who": "second"}})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["answers.json"])

    @unittest.skipIf(os.name == "nt", "on Windows the file is made by a rename, which needs no links")
    def test_a_disk_without_links_leaves_no_half_written_file_behind(self) -> None:
        path = self.folder / "answers.json"
        real_fsync = os.fsync
        calls: list = []

        def disk_fills_up_at_the_second_file(descriptor: int) -> None:
            calls.append(descriptor)  # the first is the temporary file, which is fine; the second is the file itself
            if len(calls) > 1:
                raise OSError(errno.ENOSPC, "no space left")
            real_fsync(descriptor)

        with mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links here")):
            with mock.patch.object(os, "fsync", side_effect=disk_fills_up_at_the_second_file):
                with self.assertRaises(OSError) as caught:
                    formats.create(path, "answers", SAMPLES["answers"])
        self.assertEqual(len(calls), 2)
        self.assertNotIsInstance(caught.exception, FileExistsError)
        self.assertEqual(list(self.folder.iterdir()), [])
        formats.create(path, "answers", SAMPLES["answers"])  # nothing is in the way of a second try

    def test_a_failed_write_leaves_no_temporary_file(self) -> None:
        path = self.folder / "answers.json"
        for write in (formats.create, formats.write):
            with self.subTest(write=write.__name__), mock.patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "no space left")):
                with self.assertRaises(OSError):
                    write(path, "answers", SAMPLES["answers"])
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_parent_that_is_a_file_is_not_a_file_that_is_there(self) -> None:
        (self.folder / "parent").write_text("not a folder", encoding="utf-8")
        for path in (self.folder / "parent" / "answers.json", self.folder / "parent" / "deeper" / "answers.json"):
            with self.subTest(path=path.relative_to(self.folder).as_posix()):
                with self.assertRaises(OSError) as caught:
                    formats.create(path, "answers", SAMPLES["answers"])
                self.assertIsInstance(caught.exception, NotADirectoryError)
                self.assertNotIsInstance(caught.exception, FileExistsError)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["parent"])
        self.assertEqual((self.folder / "parent").read_text(encoding="utf-8"), "not a folder")


class OlderVersions(Case):
    def kind(self, **more: object) -> Kind:
        return Kind("notes", 3, required={"notes": "array"}, **more)

    def test_an_older_version_is_brought_up_step_by_step(self) -> None:
        def from_1(document: dict) -> dict:
            note = document.pop("note")
            return {**document, "notes": [note]}

        def from_2(document: dict) -> dict:
            return {**document, "notes": [{"text": n} for n in document["notes"]]}

        self.put({"format": "keepcool/notes", "version": 1, "note": "first"})
        before = self.path.read_bytes()
        read = formats.read(self.path, self.kind(upgrades={1: from_1, 2: from_2}))
        self.assertEqual(read, {"format": "keepcool/notes", "version": 3, "notes": [{"text": "first"}]})
        self.assertEqual(self.path.read_bytes(), before, "reading never rewrites the file")

    def test_an_older_version_with_no_way_up_is_refused(self) -> None:
        self.put({"format": "keepcool/notes", "version": 1, "note": "first"})
        self.refused(self.kind(upgrades={2: lambda d: d}), "version 1", "no longer")

    def test_an_upgrade_that_trips_on_the_file_is_a_format_error(self) -> None:
        def from_1(document: dict) -> dict:
            return {**document, "notes": [document["note"]]}

        self.put({"format": "keepcool/notes", "version": 1})
        self.refused(Kind("notes", 2, upgrades={1: from_1}), "version 1", "version 2", "KeyError")

    def test_an_upgrade_that_gives_nothing_back_is_a_format_error(self) -> None:
        self.put({"format": "keepcool/notes", "version": 1})
        self.refused(Kind("notes", 2, upgrades={1: lambda d: None}), "version 1", "version 2")

    def test_what_an_upgrade_produces_is_checked_like_any_file(self) -> None:
        self.put({"format": "keepcool/notes", "version": 2, "notes": "first"})
        self.refused(self.kind(upgrades={2: lambda d: d}), '"notes"', "an array")


class VotesKind(Case):
    def refuses_with(self, changes: dict, *words: str) -> None:
        self.put(self.stored("votes", **changes))
        self.refused("votes", *words)

    def test_the_sample_with_hypotheses_and_sorting_is_read_back(self) -> None:
        formats.write(self.path, "votes", SAMPLES["votes"])
        read = formats.read(self.path, "votes")
        self.assertEqual((read["hypotheses"], read["sorted"]), (SAMPLES["votes"]["hypotheses"], SAMPLES["votes"]["sorted"]))

    def test_an_old_hypothesis_with_only_its_text_is_still_read(self) -> None:
        self.put(self.stored("votes", hypotheses=[{"text": "outline too thick", "confirmed": False}]))
        self.assertEqual(formats.read(self.path, "votes")["hypotheses"][0]["text"], "outline too thick")

    def test_a_hypothesis_that_is_not_written_as_it_should_is_refused(self) -> None:
        good = SAMPLES["votes"]["hypotheses"][0]
        for change, words in (
            ({"text": 3}, '"text"'),
            ({"text": " "}, '"text"'),
            ({"text": "x" * 2001}, '"text"'),
            ({"confirmed": "no"}, '"confirmed"'),
            ({"defect": " "}, '"defect"'),
            ({"defect": 3}, '"defect"'),
            ({"items": "red-potion-1"}, '"items"'),
            ({"items": [3]}, '"items"'),
            ({"items": ["a", "a"]}, "twice"),
            ({"at": "yesterday"}, '"at"'),
            ({"by": "nobody"}, '"by"'),
        ):
            with self.subTest(change=list(change)):
                self.refuses_with({"hypotheses": [{**good, **change}]}, '"hypotheses"[0]', words)
        for name in ("text", "confirmed"):
            with self.subTest(missing=name):
                self.refuses_with({"hypotheses": [{key: value for key, value in good.items() if key != name}]}, '"hypotheses"[0]', f'"{name}"')

    def test_the_sorting_has_only_its_six_parts_each_made_of_texts(self) -> None:
        good = SAMPLES["votes"]["sorted"]
        for change, *words in (
            ({"mood": ["x"]}, '"mood"'),
            ({"verdict": "dark"}, '"verdict"'),
            ({"verdict": [3]}, '"verdict"'),
            ({"verdict": [""]}, '"verdict"'),
            ({"page": ["x" * 2001]}, '"page"'),
            ({"taste": [None]}, '"taste"'),
            ({"reasons": [{"items": ["a"]}]}, '"reasons"[0]', '"text"'),
            ({"reasons": [{"text": "x", "items": "a"}]}, '"items"'),
            ({"reasons": [{"text": "x", "items": [1]}]}, '"items"'),
            ({"reasons": ["x"]}, '"reasons"[0]'),
            ({"rules": [{"defect": "d"}]}, '"rules"[0]', '"text"'),
            ({"rules": [{"text": "x", "defect": ""}]}, '"defect"'),
            ({"rules": [{"text": "x", "proposed": 3}]}, '"proposed"'),
        ):
            with self.subTest(change=list(change)):
                self.refuses_with({"sorted": {**good, **change}}, '"sorted"', *words)
        self.refuses_with({"sorted": ["x"]}, '"sorted"', "an array")

    def test_an_item_must_have_an_id_and_say_a_real_choice(self) -> None:
        for items, *words in (
            ([{"choice": "like"}], '"items"[0]', '"id"'),
            ([{"id": "a", "choice": "love"}], '"choice"'),
            ([{"id": "a", "reasons": "style"}], '"reasons"'),
            ([{"id": "a", "reasons": [3]}], '"reasons"'),
            ([{"id": "a", "origin": "here"}], '"origin"'),
            ([{"id": "a"}, {"id": "a"}], "twice"),
        ):
            with self.subTest(items=items):
                self.refuses_with({"items": items}, *words)

    def test_an_item_with_no_choice_is_fine(self) -> None:
        self.put(self.stored("votes", items=[{"id": "a"}, {"id": "b", "choice": "almost", "reasons": []}]))
        self.assertEqual(len(formats.read(self.path, "votes")["items"]), 2)


class ProposalKind(Case):
    def refuses_with(self, changes: dict, *words: str) -> None:
        self.put(self.stored("proposal", **changes))
        self.refused("proposal", *words)

    def test_the_sample_is_read_back_as_it_was_written(self) -> None:
        formats.write(self.path, "proposal", SAMPLES["proposal"])
        self.assertEqual(formats.read(self.path, "proposal"), self.stored("proposal"))

    def test_a_proposal_of_taste_alone_has_no_rule(self) -> None:
        taste = SAMPLES["proposal"]["taste"]
        formats.write(self.path, "proposal", {"id": "t-001", "guess": "g", "state": "waiting", "created": "2026-01-31T10:00:00Z", "scopes": [], "acts": [], "evidence": [], "contradicts": [], "taste": taste})
        self.assertEqual(formats.read(self.path, "proposal")["id"], "t-001")

    def test_what_is_not_written_as_it_should_is_refused(self) -> None:
        sample = SAMPLES["proposal"]
        for changes, *words in (
            ({"id": "x-1"}, '"id"'),
            ({"id": "t-001"}, '"rule"', "taste"),
            ({"rule": "r-002"}, '"rule"', "r-001"),
            ({"guess": " "}, '"guess"'),
            ({"state": "done"}, '"state"'),
            ({"scopes": []}, '"scopes"'),
            ({"scopes": [{"level": "world"}]}, '"scopes"[0]'),
            ({"scopes": [{"level": "project"}, {"level": "project"}]}, '"scopes"', "twice"),
            ({"acts": []}, '"acts"'),
            ({"acts": [{"as": "magic"}]}, '"acts"[0]'),
            ({"evidence": [{"round": "a"}]}, '"evidence"'),
            ({"contradicts": [{"rule": "r-002"}]}, '"contradicts"[0]', '"text"'),
            ({"contradicts": [{"rule": "", "text": "x"}]}, '"contradicts"[0]', '"rule"'),
            ({"taste": [{**sample["taste"][0], "file": "../x.json"}]}, '"taste"[0]', '"file"'),
            ({"taste": [{**sample["taste"][0], "field": ""}]}, '"field"'),
            ({"taste": [{**sample["taste"][0], "before": 3}]}, '"before"'),
            ({"taste": [{**sample["taste"][0], "after": " "}]}, '"after"'),
            ({"taste": [sample["taste"][0], sample["taste"][0]]}, '"taste"', "twice"),
            ({"state": "answered", "answer": None}, '"answer"'),
        ):
            with self.subTest(changes=list(changes)):
                if changes.get("answer", 1) is None:
                    self.put({k: v for k, v in self.stored("proposal", **changes).items() if k != "answer"})
                    self.refused("proposal", *words)
                else:
                    self.refuses_with(changes, *words)


class ConfigRuleAfter(Case):
    def test_it_is_a_whole_number_of_at_least_one(self) -> None:
        for value in (0, -2):
            with self.subTest(value=value):
                self.put(self.stored("config", rule_after=value))
                self.refused("config", '"rule_after"', "at least 1")
        self.put(self.stored("config", rule_after=1))
        self.assertEqual(formats.read(self.path, "config")["rule_after"], 1)

    def test_the_count_of_rounds_without_approval_is_held_to_the_same(self) -> None:
        self.put(self.stored("config", rounds_without_approval=0))
        self.refused("config", '"rounds_without_approval"', "at least 1")


class StyleKind(Case):
    def refuses_with(self, changes: dict, *words: str) -> None:
        self.put(self.stored("style", **changes))
        self.refused("style", *words)

    def test_only_the_prompt_is_required(self) -> None:
        self.put({"format": "keepcool/style", "version": 1, "prompt": "flat colours"})
        self.assertEqual(formats.read(self.path, "style")["prompt"], "flat colours")

    def test_the_parameters_are_held_to_what_each_may_be(self) -> None:
        self.refuses_with({"parameters": {"steps": 0}}, '"steps"', "1 to 10000")
        self.refuses_with({"parameters": {"width": 1000 + 1}}, '"width"', "multiple of 8")
        self.refuses_with({"parameters": {"cfg": "high"}}, '"cfg"', "a number")
        self.refuses_with({"parameters": {"denoise": 1.5}}, '"denoise"', "0 to 1")

    def test_a_name_that_is_not_a_parameter_is_kept_when_its_value_is_one_value(self) -> None:
        # The recipe that uses the style says which node it goes to; the style cannot know.
        self.put(self.stored("style", parameters={"lora_strength": 0.8}))
        self.assertEqual(formats.read(self.path, "style")["parameters"], {"lora_strength": 0.8})
        self.refuses_with({"parameters": {"lora_strength": [1]}}, '"lora_strength"', "a text, a number or true or false")

    def test_a_palette_is_a_list_of_colours_written_as_texts(self) -> None:
        self.refuses_with({"palette": ["#fff", 3]}, '"palette"')
        self.refuses_with({"palette": [""]}, '"palette"')


class RecipeKind(Case):
    def refuses_with(self, changes: dict, *words: str) -> str:
        self.put(self.stored("recipe", **changes))
        return self.refused("recipe", *words)

    def subject(self, **changes: object) -> dict:
        return {**SAMPLES["recipe"]["subjects"][0], **changes}

    def test_seeds_may_be_a_list_or_a_first_and_a_count(self) -> None:
        for seeds in ([0, 7, 2**64 - 1], {"from": 5, "count": 3}, {"from": 2**64 - 1, "count": 1}):
            with self.subTest(seeds=seeds):
                self.put(self.stored("recipe", seeds=seeds))
                self.assertEqual(formats.read(self.path, "recipe")["seeds"], seeds)

    def test_seeds_that_are_not_sound_are_refused(self) -> None:
        for seeds, words in (
            ([], "at least one seed"),
            ([1, 1], "a seed twice"),
            ([-1], "0 to"),
            ([2**64], "0 to"),
            ([1.5], "whole numbers"),
            ([True], "whole numbers"),
            (["1"], "whole numbers"),
            ({"from": 1}, '"count"'),
            ({"count": 2}, '"from"'),
            ({"from": 1, "count": 0}, '"count"'),
            ({"from": 1, "count": 1001}, '"count"'),
            ({"from": -1, "count": 2}, '"from"'),
            ({"from": 1, "count": 2, "to": 9}, '"to"'),
            ({"from": 2**64 - 1, "count": 2}, "past the largest seed"),
            (list(range(1001)), "at most 1000"),
        ):
            with self.subTest(seeds=seeds):
                self.refuses_with({"seeds": seeds}, 'field "seeds"', words)

    def test_a_subject_needs_a_name_and_a_prompt(self) -> None:
        for change, words in (({"name": " "}, '"name"'), ({"prompt": ""}, '"prompt"'), ({"name": 4}, '"name"')):
            with self.subTest(change=change):
                self.refuses_with({"subjects": [self.subject(**change)]}, '"subjects"[0]', words)

    def test_the_exceptions_of_a_subject_are_held_to_the_same_rules(self) -> None:
        self.refuses_with({"subjects": [self.subject(negative=3)]}, '"negative"')
        self.refuses_with({"subjects": [self.subject(style="")]}, '"style"')
        self.refuses_with({"subjects": [self.subject(seeds=[])]}, '"subjects"[0]', "at least one seed")
        self.refuses_with({"subjects": [self.subject(parameters={"steps": 99999})]}, '"subjects"[0]', '"steps"')
        self.refuses_with({"subjects": [self.subject(parameters={"mystery": 1})]}, '"subjects"[0]', '"mystery"', "no node of the recipe is linked")

    def test_a_subject_with_no_seeds_of_its_own_needs_those_of_the_recipe(self) -> None:
        document = self.stored("recipe", subjects=[self.subject(), {k: v for k, v in self.subject(name="blue potion").items() if k != "seeds"}])
        del document["seeds"]
        self.put(document)
        self.refused("recipe", '"subjects"[1]', "no seeds")

    def test_no_subjects_or_the_same_name_twice_is_refused(self) -> None:
        self.refuses_with({"subjects": []}, "at least one subject")
        message = self.refuses_with({"subjects": [self.subject(), self.subject(name=" Red Potion ")]}, "used twice", '"subjects"[0] and "subjects"[1]')
        self.assertIn("red potion", message)

    def test_the_parameters_of_the_recipe_may_name_only_the_nodes_it_links(self) -> None:
        self.refuses_with({"parameters": {"mystery": 1}}, '"mystery"', "no node of the recipe is linked")
        self.refuses_with({"parameters": {"width": 100}}, '"width"')

    def test_a_linked_node_has_a_title_and_an_input(self) -> None:
        for link in ({"title": "x"}, {"input": "y"}, {"title": "", "input": "y"}, "x", {"title": "x", "input": 3}):
            with self.subTest(link=link):
                self.refuses_with({"nodes": {"lora_strength": link}}, 'field "nodes"', '"lora_strength"')

    def test_the_family_and_the_workflow_are_names(self) -> None:
        self.refuses_with({"family": " "}, '"family"')
        self.refuses_with({"workflow": ""}, '"workflow"')
        self.refuses_with({"style": ""}, '"style"')

    def test_the_models_are_file_names(self) -> None:
        self.refuses_with({"models": ["a.safetensors", 3]}, '"models"')

    def test_a_recipe_without_the_optional_fields_is_read(self) -> None:
        document = {"format": "keepcool/recipe", "version": 1, "family": "potions", "workflow": "text-to-image", "seeds": [1], "subjects": [{"name": "x", "prompt": "y"}]}
        self.put(document)
        self.assertEqual(formats.read(self.path, "recipe")["subjects"], [{"name": "x", "prompt": "y"}])


class PlanKind(Case):
    def refuses_with(self, changes: dict, *words: str) -> None:
        self.put(self.stored("plan", **changes))
        self.refused("plan", *words)

    def test_a_plan_is_read_back_whole(self) -> None:
        formats.write(self.path, "plan", SAMPLES["plan"])
        self.assertEqual(formats.read(self.path, "plan")["jobs"], SAMPLES["plan"]["jobs"])

    def test_the_id_is_the_name_of_a_folder_and_looks_like_one_that_was_made(self) -> None:
        for identifier in ("plan-1", "../plan-20260131093000-0a1b", "plan-20260131093000-0A1B", "plan-20260131093000-0a1b\n"):
            with self.subTest(identifier=identifier):
                self.refuses_with({"id": identifier}, '"id"')

    def test_the_images_are_the_jobs_and_the_ceiling_is_not_under_them(self) -> None:
        self.refuses_with({"images": 3}, '"images" says 3 and "jobs" has 2')
        self.refuses_with({"images": 0, "jobs": []}, "at least 1")
        self.refuses_with({"at_most": 1}, '"at_most" is 1')

    def test_the_ceiling_is_the_images_times_the_passes_a_plan_allows_and_no_other_number(self) -> None:
        self.refuses_with({"at_most": 999999}, '"at_most" is 999999', "2 images times 3")
        self.refuses_with({"at_most": 7}, '"at_most" is 7')
        self.assertIsNone(formats.plan_problem({**SAMPLES["plan"], "images": 2, "at_most": 6}))
        from keepcool import generate

        self.assertEqual(formats.PLAN_PASSES, generate.PASSES_ALLOWED)

    def test_an_item_is_there_once_and_has_a_seed(self) -> None:
        self.refuses_with({"jobs": [{"item": "a", "seed": 1}, {"item": "a", "seed": 2}]}, "the item", "2 times")
        self.refuses_with({"jobs": [{"item": "a", "seed": "1"}, {"item": "b", "seed": 2}]}, '"jobs"[0]', "seed")

    def test_a_fingerprint_is_a_sha256(self) -> None:
        self.refuses_with({"digest": "abc"}, '"digest"')
        self.refuses_with({"digests": {"recipe": 7}}, "digests.recipe")

    def test_the_subjects_are_names(self) -> None:
        self.refuses_with({"subjects": ["red potion", ""]}, '"subjects"')


class RunKind(Case):
    def refuses_with(self, changes: dict, *words: str) -> None:
        self.put(self.stored("run", **changes))
        self.refused("run", *words)

    def test_a_run_is_read_back_whole(self) -> None:
        formats.write(self.path, "run", SAMPLES["run"])
        self.assertEqual(formats.read(self.path, "run")["passes"], SAMPLES["run"]["passes"])

    def test_the_client_is_letters_and_digits_because_the_server_is_given_it(self) -> None:
        self.refuses_with({"client": "has space"}, '"client"')
        self.refuses_with({"client": "x" * 33}, '"client"')

    def test_the_passes_are_numbered_in_order_with_a_known_action_and_state(self) -> None:
        one = SAMPLES["run"]["passes"][0]
        self.refuses_with({"passes": [{**one, "number": 2}]}, '"passes"[0]', '"number" must be 1')
        self.refuses_with({"passes": [{**one, "action": "dance"}]}, '"action"', "run, redo")
        self.refuses_with({"passes": [{**one, "state": "lost"}]}, '"state"', "running, stopped, done, abandoned")

    def test_a_pass_says_its_jobs_because_a_run_that_goes_on_reads_them(self) -> None:
        one = SAMPLES["run"]["passes"][0]
        without = {name: value for name, value in one.items() if name != "jobs"}
        self.refuses_with({"passes": [without]}, '"passes"[0]', '"jobs"')
        self.refuses_with({"passes": [{**one, "jobs": {}}]}, '"jobs"')
        self.refuses_with({"passes": [{**one, "jobs": [{"seed": 1}]}]}, '"jobs"', '"item"')

    def test_an_item_has_a_state_and_one_that_is_done_says_where_its_file_is(self) -> None:
        one = SAMPLES["run"]["passes"][0]
        done = {"item": "a", "state": "done"}
        self.refuses_with({"passes": [{**one, "items": [done]}]}, '"items"[0]', "its \"file\"")
        self.refuses_with({"passes": [{**one, "items": [{"item": "a", "state": "maybe"}]}]}, '"state"', "waiting, queued, done, failed")
        self.refuses_with({"passes": [{**one, "items": [{**done, "file": "../x.png"}]}]}, '"file"', "inside the folder")
        self.refuses_with({"passes": [{**one, "items": [{"item": "", "state": "waiting"}]}]}, '"item"')

    def test_the_runner_says_who_it_is(self) -> None:
        self.refuses_with({"runner": {"pid": "7"}}, '"runner"', '"token"')

    def test_a_job_that_was_cut_by_a_stop_is_marked_with_true_and_a_state_of_before_the_mark_still_reads(self) -> None:
        cut = {"pass": 1, "item": "red-potion-1", "job": "j0", "out": "it never got to the server", "cut": True}
        formats.write(self.path, "run", {**SAMPLES["run"], "sent": [cut]})
        self.assertEqual(formats.read(self.path, "run")["sent"], [cut])
        for wrong in (False, "yes", 1):
            self.refuses_with({"sent": [{**cut, "cut": wrong}]}, '"sent"[0]', '"cut" (true)')

    def test_the_servers_that_keep_the_number_of_a_job_are_named_once_and_a_state_without_them_still_reads(self) -> None:
        named = {"a": "0.4.2", "http://127.0.0.1:8188": "0.3.10"}
        formats.write(self.path, "run", {**SAMPLES["run"], "honours": named})
        self.assertEqual(formats.read(self.path, "run")["honours"], named)
        formats.write(self.path, "run", {**SAMPLES["run"], "honours": ["a"]})  # the first form, with no versions: read, and never trusted
        self.assertEqual(formats.read(self.path, "run")["honours"], ["a"])
        for wrong in ({"a": ""}, {"a": 1}, {"": "0.4.2"}, ["a", "a"], [""], [1], [{"name": "a"}], "a"):
            self.refuses_with({"honours": wrong}, '"honours"')
        before = {name: value for name, value in SAMPLES["run"].items() if name != "honours"}  # a state written before the field
        formats.write(self.path, "run", before)
        self.assertNotIn("honours", formats.read(self.path, "run"))

    def test_the_servers_that_answered_under_another_number_are_named_with_their_version_and_a_state_without_them_still_reads(self) -> None:
        formats.write(self.path, "run", {**SAMPLES["run"], "ignores": {"a": "0.4.2"}})
        self.assertEqual(formats.read(self.path, "run")["ignores"], {"a": "0.4.2"})
        for wrong in ({"a": ""}, {"a": 1}, {"": "0.4.2"}, ["a"], "a"):
            self.refuses_with({"ignores": wrong}, '"ignores"')
        formats.write(self.path, "run", {name: value for name, value in SAMPLES["run"].items() if name != "ignores"})  # a state written before the field
        self.assertNotIn("ignores", formats.read(self.path, "run"))


class Models(Case):
    def model(self, **changes: object) -> dict:
        return {**SAMPLES["starter_models"]["models"][0], **changes}

    def test_a_model_that_is_whole_has_no_problem(self) -> None:
        self.assertEqual(formats.model_problems(self.model(), complete=True), [])
        self.assertEqual(formats.model_problems({"file": "x.gguf", "folder": "unet/flux"}), [])

    def test_a_model_needs_a_file_and_a_folder_and_nothing_else(self) -> None:
        self.assertEqual(formats.model_problems({}), ['field "file" is missing', 'field "folder" is missing'])
        self.assertEqual(formats.model_problems("sdxl"), ["a model must be an object, found a string"])

    def test_a_complete_model_also_needs_what_downloading_it_takes(self) -> None:
        problems = formats.model_problems({"file": "x.safetensors", "folder": "loras"}, complete=True)
        self.assertEqual(problems, [f'field "{name}" is missing' for name in ("url", "sha256", "bytes", "license")])

    def test_a_file_name_stays_one_plain_name(self) -> None:
        bad = ("../x.safetensors", "a/b.safetensors", "a\\b.safetensors", "C:x.safetensors", "x:y.safetensors", "", " x.safetensors", "x.safetensors ", "x\x00.safetensors")
        bad += ("con.safetensors", "NUL.safetensors", "lpt1.gguf", "a*b.gguf", "a?.gguf", 'a".gguf', "a|b.gguf", "a<b.gguf", "x" * 201 + ".gguf", None, 7, ["x.gguf"])
        for file in bad:
            with self.subTest(file=file):
                self.assertTrue([p for p in formats.model_problems(self.model(file=file)) if p.startswith('field "file"')])

    def test_a_folder_is_a_relative_path_of_plain_names(self) -> None:
        for folder in ("checkpoints", "unet/flux", "a b/c", "loras/.hidden"):
            with self.subTest(folder=folder):
                self.assertEqual(formats.model_problems(self.model(folder=folder)), [])
        bad = ("", "/etc", "a//b", "a/", "../x", "a/../b", ".", "a/./b", "C:/x", "C:", "a\\b", "x/con", "a/aux.d", "a/b ", "a/b.", None, 3)
        for folder in bad:
            with self.subTest(folder=folder):
                self.assertTrue([p for p in formats.model_problems(self.model(folder=folder)) if p.startswith('field "folder"')])

    def test_only_files_that_hold_numbers_are_models(self) -> None:
        for file in ("a.SafeTensors", "a.gguf", "A.GGUF"):
            self.assertEqual(formats.model_problems(self.model(file=file)), [], file)
        for file in ("a.ckpt", "a.PT", "a.pth", "a.bin"):
            with self.subTest(file=file):
                (problem,) = formats.model_problems(self.model(file=file))
                self.assertIn("can run code", problem)
                self.assertIn(".safetensors", problem)
        (problem,) = formats.model_problems(self.model(file="a.exe"))
        self.assertIn("must end in .safetensors or .gguf", problem)

    def test_an_address_is_https_with_a_host_and_no_secret(self) -> None:
        for url in ("http://example.org/x", "ftp://example.org/x", "example.org/x", "https://", "https://u:p@example.org/x", "https://example.org/a b", "https://example.org:abc/x", 5):
            with self.subTest(url=url):
                self.assertTrue([p for p in formats.model_problems(self.model(url=url)) if p.startswith('field "url"')])
        self.assertEqual(formats.model_problems(self.model(url="http://127.0.0.1:80/x"), schemes=("https", "http")), [])
        self.assertTrue(formats.model_problems(self.model(page="javascript:alert(1)")))

    def test_the_fingerprint_is_64_hexadecimal_digits_and_the_size_a_positive_whole_number(self) -> None:
        for sha in ("a" * 63, "a" * 65, "g" * 64, 5, None, "A" * 64 + "\n"):
            with self.subTest(sha=sha):
                self.assertTrue([p for p in formats.model_problems(self.model(sha256=sha)) if "sha256" in p])
        self.assertEqual(formats.model_problems(self.model(sha256="A" * 64)), [])
        for size in (0, -1, 1.5, "10", True, None):
            with self.subTest(size=size):
                self.assertTrue([p for p in formats.model_problems(self.model(bytes=size)) if '"bytes"' in p])

    def test_a_licence_has_a_name_and_says_if_it_is_commercial(self) -> None:
        for license in ({"name": "mit"}, {"name": "x", "commercial": None}, {"name": "x", "commercial": False, "url": "https://example.org/l"}):
            self.assertEqual(formats.model_problems(self.model(license=license)), [], license)
        for license in ("mit", {}, {"name": ""}, {"name": "x", "commercial": "no"}, {"name": "x", "commercial": 0}, {"name": "x", "url": "file:///l"}, None):
            with self.subTest(license=license):
                self.assertTrue([p for p in formats.model_problems(self.model(license=license)) if '"license"' in p])

    def test_every_problem_of_a_model_is_told_at_once(self) -> None:
        self.assertEqual(len(formats.model_problems({"file": "a.bin", "folder": "..", "url": "x", "sha256": "1", "bytes": 0, "license": 3})), 6)

    def test_the_config_of_a_project_keeps_its_models_as_they_are(self) -> None:
        odd = [{"file": "../x.ckpt"}, "not a model", 4]
        formats.write(self.path, "config", {"models": odd})
        self.assertEqual(formats.read(self.path, "config")["models"], odd)  # models.py tells what is wrong with each, a project is not refused for it

    def test_the_machine_says_where_comfyui_keeps_its_models(self) -> None:
        self.put(self.stored("machine", models_folder=5))
        self.refused("machine", '"models_folder"', "a string")

    def test_the_remote_machine_cannot_name_an_option_or_carry_a_character_that_a_command_line_reads(self) -> None:
        for host in ("-oProxyCommand=x", "", "a b", "host;ls", "user@host\n", "a'b", "-x", 5, "h" * 300):
            with self.subTest(host=host):
                self.put(self.stored("machine", remote={**SAMPLES["machine"]["remote"], "host": host}))
                self.refused("machine", '"host"')
        for name in ("python", "kc", "ssh"):
            for bad in ('a"b', "a%PATH%", "a!b", "a^b", "a&b", "a|b", "a<b", "a>b", "a\nb", "a'b", "", 3):
                with self.subTest(name=name, bad=bad):
                    self.put(self.stored("machine", remote={**SAMPLES["machine"]["remote"], name: bad}))
                    self.refused("machine", f'"{name}"')
        for change in ({"port": 0}, {"local_port": 70000}, {"port": "8188"}, {"port": True}, {"system": "plan9"}):
            with self.subTest(change=change):
                self.put(self.stored("machine", remote={**SAMPLES["machine"]["remote"], **change}))
                self.refused("machine", '"remote"')
        formats.write(self.path, "machine", {"remote": {**SAMPLES["machine"]["remote"], "host": "me@gpu-box.local", "python": "C:/Program Files/Python/python.exe"}})

    def test_a_starter_model_is_complete_and_has_a_key(self) -> None:
        for change, fragment in (
            ({"key": None}, '"key" is missing'),
            ({"file": "x.ckpt"}, "can run code"),
            ({"url": "http://example.org/x"}, '"url"'),
            ({"about": 3}, '"about"'),
        ):
            with self.subTest(change=change):
                self.put(self.stored("starter_models", models=[self.model(**change)]))
                self.refused("starter_models", fragment)
        for name in ("url", "sha256", "bytes", "license"):
            with self.subTest(missing=name):
                entry = self.model()
                del entry[name]
                self.put(self.stored("starter_models", models=[entry]))
                self.refused("starter_models", f'"{name}" is missing')

    def test_two_starter_models_cannot_share_a_key(self) -> None:
        self.put(self.stored("starter_models", models=[self.model(), self.model(file="b.gguf")]))
        self.refused("starter_models", '"sdxl-base"', "2 times")

    def test_the_models_of_a_machine_say_what_was_computed_of_each(self) -> None:
        known = SAMPLES["models"]["models"][0]
        for change, fragment in (
            ({"sha256": "x"}, '"sha256"'),
            ({"bytes": -1}, '"bytes"'),
            ({"mtime_ns": 1.5}, '"mtime_ns"'),
            ({"downloaded": "yes"}, '"downloaded"'),
            ({"downloaded_at": "yesterday"}, '"downloaded_at"'),
            ({"folder": "../x"}, '"folder"'),
            ({"file": "a/b"}, '"file"'),
        ):
            with self.subTest(change=change):
                self.put(self.stored("models", models=[{**known, **change}]))
                self.refused("models", '"models"[0]', fragment)
        for name in ("file", "folder", "sha256", "bytes", "mtime_ns", "downloaded"):
            with self.subTest(missing=name):
                self.put(self.stored("models", models=[{k: v for k, v in known.items() if k != name}]))
                self.refused("models", f'"{name}"')

    def test_a_model_known_twice_is_refused_and_one_that_was_not_downloaded_by_keepcool_is_fine(self) -> None:
        known = SAMPLES["models"]["models"][0]
        self.put(self.stored("models", models=[known, {**known, "sha256": "c" * 64}]))
        self.refused("models", "again", '"models"[0]')
        formats.write(self.path, "models", {"models": [{k: v for k, v in known.items() if k != "downloaded_at"} | {"downloaded": False}]})

    def test_the_starter_models_that_ship_with_the_plugin_are_sound(self) -> None:
        shipped = Path(formats.__file__).with_name("starter_models.json")
        keys = [entry["key"] for entry in formats.read(shipped, "starter_models")["models"]]
        self.assertEqual(keys, ["sdxl-base"])




class ReadingAPathNoFileCanHave(unittest.TestCase):
    """A path that no file can have is a FormatError, which every caller of read() catches, not a bare ValueError."""

    def test_a_path_with_a_nul_is_a_format_error(self) -> None:
        with self.assertRaises(formats.FormatError):
            formats.read("answers\0.json", "votes")
if __name__ == "__main__":
    unittest.main()
