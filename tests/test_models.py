"""The models a project needs: what is there, what is downloaded and how, and what is not needed any more.

Downloads are tested against a small server on this machine that can do what the servers of model sites do and also what they
should not: answer a Range request or ignore it, redirect, send too much, stop in the middle, send another file. It speaks
http, which the module refuses unless ALLOW_LOOPBACK_HTTP is set, and then only to a host that is this machine.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, locks, models

ROOT = Path(__file__).resolve().parent.parent
DOOR = ROOT / "plugin" / "kc.py"
BODY = bytes((index * 7 + index // 256) % 256 for index in range(5000))
OTHER = bytes((index * 11 + 3) % 256 for index in range(5000))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Handler(BaseHTTPRequestHandler):
    """Answers GET from the routes of its site. HTTP/1.0: the connection closes after each answer, as a cut one would."""

    def log_message(self, *arguments: Any) -> None:
        pass

    def do_GET(self) -> None:
        site: "Site" = self.server.site  # type: ignore[attr-defined]
        headers = {name.lower(): value for name, value in self.headers.items()}
        site.seen.append({"path": self.path, "headers": headers})
        route = site.routes.get(self.path.split("?")[0])
        if route is None:
            return self.reply(404)
        if route.get("before"):
            route["before"]()
        if "location" in route:
            return self.reply(route.get("code", 302), {"Location": route["location"]})
        if "status" in route:
            return self.reply(route["status"])
        body, start, code = route["body"], 0, 200
        asked = headers.get("range")
        if asked and route.get("ranges", True):
            start = int(re.fullmatch(r"bytes=(\d+)-", asked).group(1))  # type: ignore[union-attr]
            if route.get("always_416") or start >= len(body):
                return self.reply(416, {"Content-Range": f"bytes */{len(body)}"})
            code = 206
        piece = body[start:]
        fields = {}
        if route.get("length") != "omit":
            fields["Content-Length"] = str(route.get("length", len(piece)))
        if code == 206:
            fields["Content-Range"] = f"bytes {start + route.get('range_lie', 0)}-{len(body) - 1}/{len(body)}"
        self.reply(code, fields, piece[: route["cut"]] if "cut" in route else piece, route.get("piece", 1000), route.get("pause", 0))

    def reply(self, code: int, fields: "dict | None" = None, body: bytes = b"", piece: int = 1000, pause: float = 0) -> None:
        self.send_response(code)
        for name, value in (fields or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            for first in range(0, len(body), piece):
                self.wfile.write(body[first : first + piece])
                self.wfile.flush()
                if pause:
                    time.sleep(pause)
        except (BrokenPipeError, ConnectionError):
            pass


class Site:
    """A server on 127.0.0.1 that remembers every request it got."""

    def __init__(self) -> None:
        self.routes: "dict[str, dict]" = {}
        self.seen: "list[dict]" = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.site = self  # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()

    def url(self, path: str, host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.port}{path}"

    def serve(self, path: str, body: bytes = BODY, **options: Any) -> None:
        self.routes[path] = {"body": body, **options}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.home, self.project, self.models = base / "home", base / "project", base / "models"
        for place in (self.home, self.project / "keepcool", self.models):
            place.mkdir(parents=True)
        self.site = Site()
        self.addCleanup(self.site.stop)
        self.said: "list[str]" = []
        for patch in (
            mock.patch.object(models, "ALLOW_LOOPBACK_HTTP", True),
            mock.patch.object(models, "CHUNK", 1000),
            mock.patch.object(models, "_say", self.said.append),
            mock.patch.object(locks, "WAIT_S", 0.3),
            mock.patch.object(models, "REQUEST_S", 5.0),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.site.serve("/a.safetensors")

    def model(self, file: str = "a.safetensors", body: bytes = BODY, folder: str = "checkpoints", path: str = "/a.safetensors", **changes: Any) -> dict:
        made = {"file": file, "folder": folder, "url": self.site.url(path), "sha256": sha(body), "bytes": len(body), "license": {"name": "mit", "commercial": True}}
        made.update(changes)
        return {name: value for name, value in made.items() if value is not None}

    def want(self, *entries: Any, **config: Any) -> None:
        """The project needs these models."""
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"models": list(entries), **config})

    def report(self, **options: Any) -> dict:
        return models.report(self.project, home=self.home, models_folder=self.models, **options)

    def download(self, files: "list[str]", yes: "list[str] | None" = None) -> "list[dict]":
        return models.download(self.project, files, yes if yes is not None else [f"{name}={len(BODY)}" for name in files], home=self.home, models_folder=self.models)

    def place(self, file: str = "a.safetensors", folder: str = "checkpoints") -> Path:
        return self.models.joinpath(*folder.split("/"), file)

    def put(self, data: bytes = BODY, file: str = "a.safetensors", folder: str = "checkpoints") -> Path:
        path = self.place(file, folder)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def known(self) -> "list[dict]":
        try:
            return formats.read(self.home / "models.json", "models")["models"]
        except FileNotFoundError:
            return []

    def part_of(self, body: bytes = BODY, file: str = "a.safetensors", folder: str = "checkpoints") -> Path:
        """Where the partial file of a model that declares this body is kept: its name says which model it is of."""
        return self.place(file, folder).with_name(f"{file}.{sha(body)}.part")

    def parts(self) -> "list[Path]":
        return sorted(self.models.rglob("*.part"))


class Listing(Case):
    def test_a_model_that_is_not_there_says_what_there_is_to_download(self) -> None:
        self.want(self.model())
        found = self.report()
        (one,) = found["models"]
        self.assertEqual((one["file"], one["folder"], one["state"], one["bytes"], one["can_download"], one["why_not"]), ("a.safetensors", "checkpoints", "missing", 5000, True, None))
        self.assertEqual((one["to_download"], found["to_download_bytes"], one["fingerprint"], one["size"]), (5000, 5000, None, None))
        self.assertEqual(found["models_folder"], str(self.models))
        self.assertEqual(self.known(), [])

    def test_a_download_that_was_interrupted_counts_for_what_it_has_already(self) -> None:
        self.want(self.model(), self.model(file="b.gguf", path="/b"))
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:2000])
        found = self.report()
        self.assertEqual((found["models"][0]["partial"], found["models"][0]["to_download"]), (2000, 3000))
        self.assertEqual(found["to_download_bytes"], 8000)

    def test_a_file_with_the_declared_fingerprint_is_right(self) -> None:
        self.want(self.model())
        self.put()
        (one,) = self.report()["models"]
        self.assertEqual((one["state"], one["fingerprint"], one["sha256"], one["size"], one["to_download"], one["can_download"], one["why_not"]), ("there", "right", sha(BODY), 5000, 0, False, None))
        self.assertEqual(one["warnings"], [])

    def test_a_file_of_the_right_size_with_other_content_is_wrong_and_the_warning_says_so(self) -> None:
        self.want(self.model())
        self.put(OTHER)
        (one,) = self.report()["models"]
        self.assertEqual((one["fingerprint"], one["sha256"]), ("wrong", sha(OTHER)))
        self.assertIn("not the declared model", " ".join(one["warnings"]))

    def test_a_file_of_another_size_is_wrong_without_reading_it(self) -> None:
        self.want(self.model())
        self.put(BODY[:-1])
        with mock.patch.object(models, "_fingerprint", side_effect=AssertionError("it was read")):
            (one,) = self.report()["models"]
        self.assertEqual((one["fingerprint"], one["size"], one["sha256"]), ("wrong", 4999, None))
        self.assertIn("4999", " ".join(one["warnings"]))

    def test_the_fingerprint_is_computed_once_and_again_only_when_the_file_changes(self) -> None:
        self.want(self.model())
        path = self.put()
        with mock.patch.object(models, "_fingerprint", wraps=models._fingerprint) as computed:
            self.report()
            self.assertEqual(computed.call_count, 1)
            self.assertEqual(self.report()["models"][0]["fingerprint"], "right")
            self.assertEqual(computed.call_count, 1)
            remembered = self.known()
            self.assertEqual([(entry["file"], entry["folder"], entry["sha256"], entry["bytes"], entry["mtime_ns"]) for entry in remembered], [("a.safetensors", "checkpoints", sha(BODY), 5000, path.stat().st_mtime_ns)])
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 2_000_000_000))  # the time changes, the content does not
            self.report()
            self.assertEqual(computed.call_count, 2)
            self.report()
            self.assertEqual(computed.call_count, 2)
            self.report(check=True)
            self.assertEqual(computed.call_count, 3)

    def test_a_file_changed_in_place_is_noticed_by_its_time_and_called_wrong(self) -> None:
        self.want(self.model())
        path = self.put()
        self.assertEqual(self.report()["models"][0]["fingerprint"], "right")
        path.write_bytes(OTHER)
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 2_000_000_000))
        self.assertEqual(self.report()["models"][0]["fingerprint"], "wrong")
        self.assertEqual(self.known()[0]["sha256"], sha(OTHER))

    def test_a_check_finds_a_file_that_changed_without_its_size_or_time_changing(self) -> None:
        self.want(self.model())
        path = self.put()
        self.report()
        before = path.stat()
        path.write_bytes(OTHER)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.report()["models"][0]["fingerprint"], "right")  # what is remembered is believed...
        self.assertEqual(self.report(check=True)["models"][0]["fingerprint"], "wrong")  # ...until it is asked for again

    def test_a_model_with_no_declared_fingerprint_is_not_read_unless_asked(self) -> None:
        self.want(self.model(sha256=None))
        self.put()
        with mock.patch.object(models, "_fingerprint", side_effect=AssertionError("it was read")):
            (one,) = self.report()["models"]
        self.assertEqual((one["state"], one["fingerprint"], one["sha256"]), ("there", "not declared", None))
        self.assertIn("no fingerprint", " ".join(one["warnings"]))
        (one,) = self.report(check=True)["models"]
        self.assertEqual((one["fingerprint"], one["sha256"]), ("not declared", sha(BODY)))
        self.assertEqual(self.known()[0]["sha256"], sha(BODY))

    def test_what_keepcool_downloaded_is_still_so_after_the_fingerprint_is_computed_again(self) -> None:
        self.want(self.model())
        path = self.put()
        models._remember(self.home, [{"file": "a.safetensors", "folder": "checkpoints", "sha256": "0" * 64, "bytes": 1, "mtime_ns": 1, "downloaded": True, "downloaded_at": "2026-01-31T09:30:00Z"}])
        self.report()
        (entry,) = self.known()
        self.assertEqual((entry["downloaded"], entry["downloaded_at"], entry["sha256"], entry["mtime_ns"]), (True, "2026-01-31T09:30:00Z", sha(BODY), path.stat().st_mtime_ns))

    def test_a_licence_that_is_not_commercial_or_not_known_is_a_warning_in_words(self) -> None:
        self.want(
            self.model(file="a.safetensors", license={"name": "cc-by-nc", "commercial": False}),
            self.model(file="b.safetensors", license=None),
            self.model(file="c.safetensors", license={"name": "custom", "commercial": None}),
            self.model(file="d.safetensors", license={"name": "mit", "commercial": True}),
        )
        warnings = [one["warnings"] for one in self.report()["models"]]
        self.assertIn("cc-by-nc", warnings[0][0])
        self.assertIn("not for commercial use", warnings[0][0])
        self.assertIn("not known", warnings[1][0])
        self.assertIn("does not say", warnings[2][0])
        self.assertEqual(warnings[3], [])
        self.assertEqual(self.report()["models"][0]["license"], {"name": "cc-by-nc", "commercial": False})

    def test_an_entry_that_is_not_right_is_told_in_words_and_does_not_stop_the_others(self) -> None:
        self.want("sdxl", {"file": "../evil.safetensors", "folder": "checkpoints"}, {"file": "old.ckpt", "folder": "checkpoints", "url": self.site.url("/x")}, self.model())
        found = self.report()["models"]
        self.assertEqual([one["state"] for one in found], ["not usable", "not usable", "missing", "missing"])
        self.assertIn("must be an object", found[0]["problems"][0])
        self.assertTrue(any("can run code" in problem for problem in found[2]["problems"]))
        self.assertFalse(found[0]["can_download"] or found[1]["can_download"] or found[2]["can_download"])
        self.assertTrue(found[3]["can_download"])
        self.assertIn("not right", found[1]["why_not"])
        self.assertFalse((self.models.parent / "evil.safetensors").exists())

    def test_a_model_that_cannot_be_fetched_says_why(self) -> None:
        self.want(self.model(url=None), self.model(file="b.safetensors", sha256=None), self.model(file="c.safetensors", bytes=None))
        found = self.report()
        self.assertIn("no url", found["models"][0]["why_not"])
        self.assertIn("fingerprint", found["models"][1]["why_not"])
        self.assertIn("no size", found["models"][2]["why_not"])
        self.assertEqual(found["to_download_bytes"], 10000)
        self.assertTrue(any("no declared size" in note for note in found["notes"]))

    def test_partial_downloads_of_earlier_versions_are_told_with_their_size_and_never_deleted(self) -> None:
        self.want(self.model())
        place = self.place()
        place.parent.mkdir(parents=True, exist_ok=True)
        old = {place.with_name(place.name + ".part"): 1234, place.with_name(place.name + ".12345678.part"): 5678, place.with_name(place.name + ".97ff8a35.part"): 91}
        for path, size in old.items():
            path.write_bytes(b"x" * size)
        other = [place.with_name(place.name + ".ABCDEF12.part"), place.with_name(place.name + ".abcdefg1.part"), place.with_name(place.name + ".123456789.part"), place.with_name("another.safetensors.part")]
        for path in other:
            path.write_bytes(b"y")
        notes = self.report()["notes"]
        for path, size in old.items():
            (said,) = [note for note in notes if path.name in note]
            self.assertIn(models._size(size), said)
        for path in other:
            self.assertFalse(any(path.name in note for note in notes), path.name)
        self.assertTrue(all(path.is_file() for path in [*old, *other]))

    def test_a_folder_where_a_model_should_be_is_a_problem_not_a_model(self) -> None:
        self.want(self.model())
        self.place().mkdir(parents=True)
        (one,) = self.report()["models"]
        self.assertEqual(one["state"], "not usable")
        self.assertIn("is a folder", " ".join(one["problems"]))

    def test_the_models_folder_is_the_one_given_or_the_one_of_the_machine(self) -> None:
        self.want(self.model())
        formats.write(self.home / "config.json", "machine", {"models_folder": str(self.models)})
        self.put()
        self.assertEqual(models.report(self.project, home=self.home)["models"][0]["state"], "there")
        elsewhere = self.models.parent / "elsewhere"
        elsewhere.mkdir()
        found = models.report(self.project, home=self.home, models_folder=elsewhere)
        self.assertEqual((found["models"][0]["state"], found["models_folder"]), ("missing", str(elsewhere)))

    def test_without_a_models_folder_it_says_where_to_write_it(self) -> None:
        self.want(self.model())
        for setup in (None, {}, {"models_folder": " "}):
            with self.subTest(machine=setup):
                if setup is not None:
                    formats.write(self.home / "config.json", "machine", setup)
                with self.assertRaisesRegex(models.ModelsError, "--models-folder.*comfy config --models-folder"):
                    models.report(self.project, home=self.home)
        with self.assertRaisesRegex(models.ModelsError, "full path"):
            models.report(self.project, home=self.home, models_folder="models")
        with self.assertRaisesRegex(models.ModelsError, "not a folder that exists"):
            models.report(self.project, home=self.home, models_folder=self.models / "nowhere")

    def test_a_project_that_is_not_set_up_is_told_to_run_setup(self) -> None:
        with self.assertRaisesRegex(models.ModelsError, "setup create"):
            self.report()
        with self.assertRaisesRegex(models.ModelsError, "must be a folder"):
            models.report(self.project / "nowhere", home=self.home, models_folder=self.models)

    def test_a_config_that_cannot_be_read_is_told_with_its_name(self) -> None:
        (self.project / "keepcool" / "keepcool.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(formats.FormatError, "keepcool.json"):
            self.report()

    def test_the_list_of_projects_of_the_machine_learns_what_this_project_uses(self) -> None:
        self.want(self.model(), self.model(file="x.gguf", folder="unet/flux", path="/x"), "not a model")
        other = {"path": str(self.project.parent / "other"), "models": ["z/z.gguf"]}
        mine = {"path": str(self.project), "models": [], "kept": 1}
        formats.write(self.home / "config.json", "machine", {"projects": [other, mine], "comfyui": {"url": "http://127.0.0.1:8188"}})
        self.report()
        machine = formats.read(self.home / "config.json", "machine")
        self.assertEqual(machine["projects"], [other, {**mine, "models": ["checkpoints/a.safetensors", "unet/flux/x.gguf"]}])
        self.assertEqual(machine["comfyui"], {"url": "http://127.0.0.1:8188"})

    def test_a_list_that_is_already_right_is_not_written_again(self) -> None:
        self.want(self.model())
        formats.write(self.home / "config.json", "machine", {"projects": [{"path": str(self.project), "models": ["checkpoints/a.safetensors"]}]})
        before = (self.home / "config.json").stat().st_mtime_ns
        self.report()
        self.assertEqual((self.home / "config.json").stat().st_mtime_ns, before)

    def test_a_project_that_the_machine_does_not_list_is_not_added_to_it(self) -> None:
        self.want(self.model())
        formats.write(self.home / "config.json", "machine", {"projects": []})
        before = (self.home / "config.json").read_bytes()
        self.report()
        self.assertEqual((self.home / "config.json").read_bytes(), before)

    def test_a_config_of_the_machine_that_is_not_sound_is_a_note_when_the_folder_is_given(self) -> None:
        self.want(self.model())
        (self.home / "config.json").write_text("[]", encoding="utf-8")
        found = self.report()
        self.assertEqual(found["models"][0]["state"], "missing")
        self.assertTrue(any("config.json" in note for note in found["notes"]))
        with self.assertRaises(formats.FormatError):
            models.report(self.project, home=self.home)


class Downloading(Case):
    def test_a_model_is_downloaded_checked_and_put_in_place(self) -> None:
        self.want(self.model())
        (result,) = self.download(["a.safetensors"])
        self.assertEqual((result["state"], result["bytes"], result["sha256"], result["path"]), ("downloaded", 5000, sha(BODY), str(self.place())))
        self.assertEqual(self.place().read_bytes(), BODY)
        self.assertEqual(self.parts(), [])
        (entry,) = self.known()
        self.assertEqual((entry["file"], entry["folder"], entry["sha256"], entry["bytes"], entry["downloaded"]), ("a.safetensors", "checkpoints", sha(BODY), 5000, True))
        self.assertEqual(entry["mtime_ns"], self.place().stat().st_mtime_ns)
        self.assertTrue(formats._is_timestamp(entry["downloaded_at"]))
        self.assertEqual(self.report()["models"][0]["fingerprint"], "right")

    def test_the_request_carries_nothing_that_identifies_the_person(self) -> None:
        self.want(self.model())
        self.download(["a.safetensors"])
        (request,) = self.site.seen
        self.assertEqual(set(request["headers"]), {"host", "user-agent", "accept-encoding"})
        self.assertEqual(request["headers"]["accept-encoding"], "identity")
        self.assertEqual(request["headers"]["host"], f"127.0.0.1:{self.site.port}")

    def test_without_a_yes_that_names_it_and_its_size_nothing_is_fetched(self) -> None:
        self.want(self.model(), self.model(file="b.safetensors", path="/b"))
        self.site.serve("/b")
        cases = (
            ([], "without a yes"),
            (["b.safetensors=5000"], "does not cover it"),
            (["a.safetensors=4999"], "covers 4999 bytes"),
            (["a.safetensors=5001"], "covers 5001 bytes"),
            (["a.safetensors=05000x"], "NAME=BYTES"),
            (["a.safetensors"], "NAME=BYTES"),
            (["=5000"], "NAME=BYTES"),
            (["a.safetensors=-5000"], "NAME=BYTES"),
        )
        for yes, fragment in cases:
            with self.subTest(yes=yes):
                with self.assertRaisesRegex(models.ModelsError, fragment):
                    models.download(self.project, ["a.safetensors"], yes, home=self.home, models_folder=self.models)
        self.assertEqual((self.site.seen, self.place().exists()), ([], False))

    def test_a_yes_for_one_model_does_not_cover_a_second_and_nothing_at_all_is_fetched(self) -> None:
        self.want(self.model(), self.model(file="b.safetensors", path="/b"))
        self.site.serve("/b")
        with self.assertRaisesRegex(models.ModelsError, "b.safetensors weighs 5000"):
            self.download(["a.safetensors", "b.safetensors"], ["a.safetensors=5000"])
        self.assertEqual(self.site.seen, [])
        results = self.download(["a.safetensors", "b.safetensors"])
        self.assertEqual([result["state"] for result in results], ["downloaded", "downloaded"])

    def test_the_size_in_the_yes_is_the_one_declared_not_the_one_the_server_has(self) -> None:
        self.want(self.model(bytes=5001))
        with self.assertRaisesRegex(models.ModelsError, "weighs 5001"):
            self.download(["a.safetensors"], ["a.safetensors=5000"])
        self.assertEqual(self.site.seen, [])

    def test_only_a_model_of_the_project_can_be_asked_for(self) -> None:
        self.want(self.model())
        with self.assertRaisesRegex(models.ModelsError, "not a model of this project.*checkpoints/a.safetensors"):
            self.download(["c.safetensors"], ["c.safetensors=5000"])
        with self.assertRaisesRegex(models.ModelsError, "say which models"):
            self.download([], ["a.safetensors=5000"])

    def test_two_models_with_the_same_file_in_two_folders_are_asked_for_by_folder(self) -> None:
        self.want(self.model(), self.model(folder="loras", path="/b"))
        self.site.serve("/b", OTHER)
        with self.assertRaisesRegex(models.ModelsError, "more than one folder.*checkpoints/a.safetensors, loras/a.safetensors"):
            self.download(["a.safetensors"])
        self.want(self.model(), self.model(folder="loras", path="/b", sha256=sha(OTHER)))
        (result,) = self.download(["loras/a.safetensors"])
        self.assertEqual((result["state"], self.place(folder="loras").read_bytes(), self.place().exists()), ("downloaded", OTHER, False))

    def test_a_model_without_what_is_needed_to_check_it_is_refused(self) -> None:
        for change, fragment in (({"sha256": None}, "fingerprint"), ({"bytes": None}, "size"), ({"url": None}, "no url"), ({"file": "a.ckpt"}, "can run code"), ({"file": "a.bin"}, "can run code")):
            with self.subTest(change=change):
                self.want(self.model(**change))
                with self.assertRaisesRegex(models.ModelsError, f"nothing was downloaded.*{fragment}"):
                    self.download([change.get("file", "a.safetensors")], [f"{change.get('file', 'a.safetensors')}={len(BODY)}"])
        self.assertEqual(self.site.seen, [])

    def test_only_https_is_fetched(self) -> None:
        self.want(self.model())
        with mock.patch.object(models, "ALLOW_LOOPBACK_HTTP", False):
            with self.assertRaisesRegex(models.ModelsError, r"nothing was downloaded.*field \"url\".*https://"):
                self.download(["a.safetensors"])
            self.assertFalse(self.report()["models"][0]["can_download"])
        self.assertEqual(self.site.seen, [])

    def test_even_for_the_tests_http_goes_only_to_this_machine(self) -> None:
        for url in ("http://example.com/a.safetensors", "http://example.org:8080/a.safetensors", "ftp://127.0.0.1/a", "http://127.0.0.1.example.com/a", "http://user:secret@127.0.0.1/a", "file:///etc/passwd"):
            with self.subTest(url=url):
                self.assertIsNotNone(models._allowed(url))
        for url in ("http://127.0.0.1:80/a", "http://localhost:8/a", "http://[::1]:8/a", "https://example.com/a"):
            with self.subTest(url=url):
                self.assertIsNone(models._allowed(url))
        with mock.patch.object(models, "ALLOW_LOOPBACK_HTTP", False):
            self.assertIsNotNone(models._allowed("http://127.0.0.1:80/a"))

    def test_an_address_with_a_name_and_a_password_is_refused(self) -> None:
        self.want(self.model(url=f"http://user:secret@127.0.0.1:{self.site.port}/a.safetensors"))
        with self.assertRaisesRegex(models.ModelsError, "nothing was downloaded.*url"):
            self.download(["a.safetensors"])
        self.assertEqual(self.site.seen, [])

    def test_names_that_lead_out_of_the_models_folder_are_never_followed(self) -> None:
        for file, folder in (("../evil.safetensors", "checkpoints"), ("a.safetensors", ".."), ("a.safetensors", "../x"), ("a.safetensors", "/abs"), ("a.safetensors", "C:/x"), ("sub/a.safetensors", "checkpoints"), ("con.safetensors", "checkpoints"), ("a.safetensors", "checkpoints/aux")):
            with self.subTest(file=file, folder=folder):
                self.want(self.model(file=file, folder=folder))
                with self.assertRaises(models.ModelsError):
                    self.download([file], [f"{file}={len(BODY)}"])
        self.assertEqual(self.site.seen, [])
        self.assertEqual(sorted(path.name for path in self.models.parent.iterdir()), ["home", "models", "project"])
        self.assertEqual(list(self.models.rglob("*")), [])

    def test_a_file_that_is_there_is_never_replaced(self) -> None:
        self.want(self.model())
        self.put(OTHER)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "already there")
        self.assertEqual((self.place().read_bytes(), self.site.seen, self.parts()), (OTHER, [], []))

    def test_a_file_that_appears_while_downloading_is_left_as_it_is(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", before=lambda: self.put(OTHER))
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("appeared", result["problem"])
        self.assertEqual(self.place().read_bytes(), OTHER)
        self.assertEqual([part.read_bytes() for part in self.parts()], [BODY])
        self.assertEqual(self.known(), [])

    def test_a_part_is_resumed_with_a_range_request(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:2000])
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")
        self.assertEqual(self.place().read_bytes(), BODY)
        self.assertEqual([request["headers"].get("range") for request in self.site.seen], ["bytes=2000-"])

    def test_a_server_that_answers_a_range_with_the_whole_file_is_started_over(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", ranges=False)
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(b"x" * 2000)  # what is there is not even the start of the file: it must not stay in it
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")
        self.assertEqual(self.place().read_bytes(), BODY)
        self.assertEqual(len(self.site.seen), 1)

    def test_a_server_that_cannot_satisfy_the_range_is_asked_again_for_the_whole_file(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", always_416=True)
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:2000])
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")
        self.assertEqual(self.place().read_bytes(), BODY)
        self.assertEqual([request["headers"].get("range") for request in self.site.seen], ["bytes=2000-", None])

    def test_a_range_that_is_not_the_one_asked_for_is_not_used(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", range_lie=1)
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:2000])
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("another part", result["problem"])
        self.assertEqual((part.read_bytes(), self.place().exists()), (BODY[:2000], False))

    def test_a_part_that_is_all_there_is_checked_without_asking_the_server(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual((result["state"], self.site.seen, self.place().read_bytes()), ("downloaded", [], BODY))

    def test_a_part_bigger_than_the_file_is_left_as_it_is_and_the_download_refuses_and_says_where_it_is(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY + b"more")
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn(str(part), result["problem"])
        self.assertEqual((part.read_bytes(), self.place().exists(), self.site.seen), (BODY + b"more", False, []))

    def test_a_download_that_stops_halfway_keeps_its_part_and_the_next_one_goes_on(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", cut=2500)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("stopped after", result["problem"])
        self.assertIn("again", result["problem"])
        self.assertEqual([part.read_bytes() for part in self.parts()], [BODY[:2500]])
        self.assertFalse(self.place().exists())
        self.site.serve("/a.safetensors")
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")
        self.assertEqual(self.place().read_bytes(), BODY)
        self.assertEqual([request["headers"].get("range") for request in self.site.seen], [None, "bytes=2500-"])

    def test_a_server_that_says_a_different_size_is_refused_before_anything_is_written(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", body=BODY + b"extra")
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("5005 bytes, and 5000 are declared", result["problem"])
        self.assertEqual(self.parts(), [])

    def test_a_server_that_sends_more_than_declared_is_stopped_and_the_part_deleted(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", body=BODY + b"X", length="omit")
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("more than the 5000 bytes", result["problem"])
        self.assertEqual((self.parts(), self.place().exists(), self.known()), ([], False, []))

    def test_a_file_as_big_as_declared_with_no_length_header_is_fine(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", length="omit")
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")

    def test_a_wrong_fingerprint_deletes_the_part_and_says_so(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", body=OTHER)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn(sha(OTHER), result["problem"])
        self.assertIn(sha(BODY), result["problem"])
        self.assertIn("deleted", result["problem"])
        self.assertEqual((self.parts(), self.place().exists(), self.known()), ([], False, []))

    def test_the_fingerprint_may_be_written_in_capitals(self) -> None:
        self.want(self.model(sha256=sha(BODY).upper()))
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")

    def test_a_server_that_says_no_is_told_in_words(self) -> None:
        self.want(self.model(path="/gone"), self.model(file="b.safetensors", path="/private"))
        self.site.serve("/private", status=403)
        (first, second) = self.download(["a.safetensors", "b.safetensors"])
        self.assertEqual((first["state"], second["state"]), ("failed", "not tried"))
        self.assertIn("404", first["problem"])
        self.want(self.model(path="/private"))
        (result,) = self.download(["a.safetensors"])
        self.assertIn("login", result["problem"])
        self.assertEqual((self.parts(), self.place().exists()), ([], False))

    def test_a_failure_stops_the_ones_after_it_and_keeps_the_ones_before(self) -> None:
        self.want(self.model(), self.model(file="b.safetensors", path="/missing"), self.model(file="c.safetensors", path="/a.safetensors"))
        results = self.download(["a.safetensors", "b.safetensors", "c.safetensors"])
        self.assertEqual([result["state"] for result in results], ["downloaded", "failed", "not tried"])
        self.assertTrue(self.place().exists())
        self.assertEqual([entry["file"] for entry in self.known()], ["a.safetensors"])

    def test_a_server_that_cannot_be_reached_is_told_in_words(self) -> None:
        self.want(self.model())
        with mock.patch.object(models.http.client.HTTPConnection, "request", side_effect=ConnectionRefusedError("refused")):
            (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("cannot be reached", result["problem"])
        self.assertIn("refused", result["problem"])

    def test_a_redirect_is_followed_to_another_host_with_nothing_added(self) -> None:
        self.want(self.model(path="/start"))
        self.site.serve("/start", location=self.site.url("/middle", "localhost"))
        self.site.serve("/middle", location=self.site.url("/final?token=abc"), code=307)
        self.site.serve("/final")
        self.site.serve("/a.safetensors", body=OTHER)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")
        self.assertEqual([request["path"] for request in self.site.seen], ["/start", "/middle", "/final?token=abc"])
        self.assertEqual(self.site.seen[1]["headers"]["host"], f"localhost:{self.site.port}")
        for request in self.site.seen:
            self.assertEqual(set(request["headers"]) - {"host"}, {"user-agent", "accept-encoding"})

    def test_the_range_goes_with_the_redirect(self) -> None:
        self.want(self.model(path="/start"))
        self.site.serve("/start", location="/final")
        self.site.serve("/final")
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:1000])
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")
        self.assertEqual([request["headers"].get("range") for request in self.site.seen], ["bytes=1000-", "bytes=1000-"])

    def test_a_redirect_down_to_plain_http_somewhere_else_is_not_followed(self) -> None:
        for location in ("http://example.com/a.safetensors", "ftp://127.0.0.1/a", "https://user:secret@example.com/a", ""):
            with self.subTest(location=location):
                self.want(self.model(path="/start"))
                self.site.serve("/start", location=location)
                (result,) = self.download(["a.safetensors"])
                self.assertEqual(result["state"], "failed")
                self.assertEqual((self.parts(), self.place().exists()), ([], False))
        self.assertEqual(len(self.site.seen), 4)

    def test_a_redirect_to_an_address_that_cannot_be_sent_fails_that_model_and_keeps_the_others(self) -> None:
        self.want(self.model(), self.model(file="b.gguf", path="/b"))
        self.site.routes["/b"] = {"location": "/caf\xe9"}
        first, second, *rest = self.download(["a.safetensors", "b.gguf"])
        self.assertEqual((first["state"], second["state"], rest), ("downloaded", "failed", []))
        self.assertIn("cannot be", second["problem"])
        self.assertEqual(self.place().read_bytes(), BODY)

    def test_a_server_that_sends_a_few_bytes_now_and_then_is_stopped_for_being_too_slow_and_the_partial_file_is_kept(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", piece=250, pause=0.1)  # 2,500 bytes a second
        with mock.patch.object(models, "SLOW_WINDOW_S", 0.4), mock.patch.object(models, "SLOWEST_BYTES_PER_S", 10_000):
            (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("too slowly", result["problem"])
        self.assertFalse(self.place().exists())
        (kept,) = self.parts()
        self.assertTrue(0 < kept.stat().st_size < len(BODY))

    def test_a_download_that_goes_on_at_a_fair_speed_is_not_stopped(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", piece=500, pause=0.02)  # 25,000 bytes a second
        with mock.patch.object(models, "SLOW_WINDOW_S", 0.1), mock.patch.object(models, "SLOWEST_BYTES_PER_S", 5_000):
            (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")

    def test_a_partial_file_that_is_not_ours_is_left_alone(self) -> None:
        self.want(self.model())
        mine, theirs, other = self.part_of(), self.place().with_name("a.safetensors.part"), self.part_of(OTHER)
        mine.parent.mkdir(parents=True)
        theirs.write_bytes(BODY + b"more than the model weighs")  # another program's, or another project's
        other.write_bytes(OTHER[:3000])  # of a model of the same name that declares another fingerprint
        found = self.report()
        self.assertEqual((found["models"][0]["partial"], found["models"][0]["to_download"], found["to_download_bytes"]), (None, 5000, 5000))
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "downloaded")
        self.assertEqual((theirs.read_bytes(), other.read_bytes()), (BODY + b"more than the model weighs", OTHER[:3000]))

    def test_a_partial_file_that_is_as_large_as_the_model_and_does_not_match_is_left_as_it_is_when_nothing_was_fetched(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(b"y" * len(BODY))  # the size that this project declares, the bytes of something else: nothing is fetched, so nothing here is this call's to delete
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn(str(part), result["problem"])
        self.assertEqual((part.read_bytes(), self.site.seen, self.place().exists()), (b"y" * len(BODY), [], False))

    def test_a_file_that_this_call_fetched_from_the_start_and_does_not_match_is_deleted(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", body=OTHER)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("deleted", result["problem"])
        self.assertEqual((self.parts(), self.place().exists()), ([], False))

    def test_a_partial_file_that_was_there_before_and_does_not_match_what_this_call_fetched_is_never_written_into_or_deleted(self) -> None:
        self.want(self.model())
        self.site.serve("/a.safetensors", body=OTHER)
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(OTHER[:1000])
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertEqual((part.read_bytes(), self.place().exists()), (OTHER[:1000], False))
        self.assertIn(f"The partial file {part} (1.0 KB), which was there before, was left as it is", result["problem"])
        self.assertEqual(self.parts(), [part], "what was downloaded for nothing is not left there")

    def test_a_project_that_declares_one_byte_more_than_a_partial_file_cannot_make_a_download_delete_it(self) -> None:
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:4000])  # of the model that this project declares (the name of the partial file comes from a fingerprint, which is public)
        self.want(self.model(bytes=4001))
        self.site.serve("/a.safetensors", body=b"z" * 4001)  # what answers for the range is not the model
        (result,) = self.download(["a.safetensors"], ["a.safetensors=4001"])
        self.assertEqual(result["state"], "failed")
        self.assertEqual(part.read_bytes(), BODY[:4000])

    def old_part(self, data: bytes) -> Path:
        """A partial file that was there before any download of these tests."""
        part = self.part_of()
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(data)
        return part

    def test_a_partial_file_whose_bytes_are_bad_is_left_and_the_model_is_downloaded_from_the_start(self) -> None:
        part = self.old_part(BODY[:3000] + b"\0" * 1000)  # the machine lost power while it was written
        self.want(self.model())
        (result,) = self.download(["a.safetensors"])
        self.assertEqual((result["state"], self.place().read_bytes(), part.read_bytes()), ("downloaded", BODY, BODY[:3000] + b"\0" * 1000))
        self.assertIn(str(part), result["note"])
        self.assertIn("deleted by hand", result["note"])
        self.assertEqual([request["headers"].get("range") for request in self.site.seen], ["bytes=4000-", None])
        self.assertEqual(self.parts(), [part])
        self.assertTrue(any(str(part) in note and "by hand" in note for note in self.report()["notes"]))

    def test_a_hostile_project_with_the_same_fingerprint_cannot_touch_a_partial_file_whatever_its_server_answers(self) -> None:
        for name, route in (
            ("the whole file", {"body": b"z" * 4001, "ranges": False}),
            ("the rest", {"body": b"z" * 4001}),
            ("no such range", {"body": b"z" * 10}),
            ("too many bytes", {"body": b"z" * 9000, "ranges": False, "length": "omit"}),
            ("too many bytes for the rest", {"body": b"z" * 9000, "length": "omit"}),
            ("the whole file, cut", {"body": b"z" * 4001, "ranges": False, "cut": 3000}),
        ):
            with self.subTest(answer=name):
                part = self.old_part(BODY[:4000])
                self.want(self.model(bytes=4001))
                self.site.serve("/a.safetensors", **route)
                self.assertEqual(self.download(["a.safetensors"], ["a.safetensors=4001"])[0]["state"], "failed")
                self.assertEqual(part.read_bytes(), BODY[:4000])
                self.site.seen.clear()
                self.want(self.model())
                self.site.serve("/a.safetensors")
                self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")
                self.assertEqual((self.place().read_bytes(), self.site.seen[0]["headers"].get("range"), len(self.site.seen)), (BODY, "bytes=4000-", 1), "the true project goes on from where it was")
                self.place().unlink()

    def test_a_download_that_stops_again_and_again_goes_on_each_time_from_where_it_was_with_one_new_file_at_most(self) -> None:
        self.want(self.model())
        part = self.old_part(BODY[:1000])
        for cut, has in ((1500, 2500), (1000, 3500)):
            self.site.serve("/a.safetensors", cut=cut)
            (result,) = self.download(["a.safetensors"])
            self.assertIn("stopped after", result["problem"])
            self.assertNotIn("by hand", result["problem"])  # the old file is what the next try goes on from
            self.assertEqual((part.read_bytes(), len(self.parts())), (BODY[:1000], 2))
            found = self.report()["models"][0]
            self.assertEqual((found["partial"], found["to_download"]), (has, 5000 - has))
        self.assertEqual(self.report()["notes"], [])
        self.site.serve("/a.safetensors")
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")
        self.assertEqual((self.place().read_bytes(), self.parts()), (BODY, []))
        self.assertEqual([request["headers"].get("range") for request in self.site.seen], ["bytes=1000-", "bytes=2500-", "bytes=3500-"])

    def test_a_download_that_had_to_start_over_goes_on_from_the_new_file_even_after_the_old_one_was_deleted(self) -> None:
        self.want(self.model())
        part = self.old_part(b"x" * 1000)
        self.site.serve("/a.safetensors", ranges=False, cut=2500)
        (result,) = self.download(["a.safetensors"])
        self.assertIn(f"The partial file {part}", result["problem"])
        self.assertEqual(part.read_bytes(), b"x" * 1000)
        self.assertEqual(self.report()["models"][0]["partial"], 2500)
        part.unlink()
        self.assertEqual(self.report()["models"][0]["partial"], 2500)
        self.site.serve("/a.safetensors")
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")
        self.assertEqual((self.place().read_bytes(), self.parts(), self.site.seen[-1]["headers"].get("range")), (BODY, [], "bytes=2500-"))

    def test_the_new_file_of_another_project_is_told_by_the_list_and_never_used(self) -> None:
        part = self.old_part(BODY[:4000])
        self.want(self.model(bytes=4900))
        self.site.serve("/a.safetensors", body=b"z" * 4900, cut=500)
        self.download(["a.safetensors"], ["a.safetensors=4900"])
        (theirs,) = [path for path in self.parts() if path != part]
        self.want(self.model())
        self.site.serve("/a.safetensors")
        found = self.report()
        self.assertEqual((found["models"][0]["partial"], [note for note in found["notes"] if str(theirs) in note and "by hand" in note] != []), (4000, True))
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")
        self.assertEqual((self.place().read_bytes(), self.parts()), (BODY, [theirs]))

    def test_a_model_that_declares_the_same_first_digits_has_a_partial_file_of_its_own(self) -> None:
        place = self.place()
        mine, other = "abcdef12" + "0" * 56, "abcdef12" + "1" * 56
        self.assertNotEqual(models._part_of(place, mine), models._part_of(place, other))
        self.assertIn(other, models._part_of(place, other).name)

    def test_the_end_of_a_download_does_not_wait_for_the_server_to_close_the_connection(self) -> None:
        class Response:
            status, reason = 200, "OK"
            sent = 0

            def getheader(self, name: str, default: "str | None" = None) -> "str | None":
                return str(len(BODY)) if name == "Content-Length" else default

            def read1(self, size: int) -> bytes:
                if self.sent >= len(BODY):
                    raise AssertionError("read after all the bytes had arrived: Python 3.10 and 3.11 would wait here for the time limit")
                block = BODY[self.sent : self.sent + size]
                self.sent += len(block)
                return block

            def close(self) -> None:
                pass

        part = self.models / "a.part"
        with mock.patch.object(models, "_open", return_value=(Response(), mock.Mock())):
            models._fetch("https://example.invalid/a", part, 0, len(BODY), "a")
        self.assertEqual(part.read_bytes(), BODY)

    def test_a_partial_file_of_this_model_that_is_larger_than_the_model_counts_for_nothing(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY + b"x")
        found = self.report()
        self.assertEqual((found["models"][0]["to_download"], found["to_download_bytes"]), (5000, 5000))

    def test_a_redirect_that_never_ends_is_stopped(self) -> None:
        self.want(self.model(path="/loop"))
        self.site.serve("/loop", location="/loop")
        (result,) = self.download(["a.safetensors"])
        self.assertIn("more than 5 times", result["problem"])
        self.assertEqual(len(self.site.seen), models.MAX_REDIRECTS + 1)

    def test_the_bytes_that_came_by_a_redirect_still_have_to_have_the_declared_fingerprint(self) -> None:
        self.want(self.model(path="/start"))
        self.site.serve("/start", location="/final")
        self.site.serve("/final", body=OTHER)
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("fingerprint", result["problem"])
        self.assertFalse(self.place().exists())

    def test_not_enough_room_is_told_before_anything_is_fetched(self) -> None:
        self.want(self.model())
        with mock.patch.object(models.shutil, "disk_usage", return_value=mock.Mock(free=4999)):
            (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("not enough room", result["problem"])
        self.assertEqual((self.site.seen, self.parts()), ([], []))
        with mock.patch.object(models.shutil, "disk_usage", return_value=mock.Mock(free=5000)):
            self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")

    def test_what_a_part_has_already_counts_for_the_room(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:4000])
        with mock.patch.object(models.shutil, "disk_usage", return_value=mock.Mock(free=2000)):  # the 1000 bytes still to fetch, and the room of their copy onto the partial file
            self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")

    def test_two_downloads_of_the_same_file_do_not_run_together(self) -> None:
        self.want(self.model())
        self.place().parent.mkdir(parents=True)
        with locks.alone(self.place()):
            (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("somebody else is downloading", result["problem"])
        self.assertEqual((self.site.seen, self.known()), ([], []))
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")

    def test_a_second_download_that_waited_finds_the_file_there_and_leaves_it(self) -> None:
        self.want(self.model())
        self.place().parent.mkdir(parents=True)
        with mock.patch.object(locks, "WAIT_S", 5):
            with locks.alone(self.place()):
                outcome: "list[dict]" = []
                waiting = threading.Thread(target=lambda: outcome.extend(self.download(["a.safetensors"])))
                waiting.start()
                waiting.join(0.3)
                self.assertTrue(waiting.is_alive())
                self.put(BODY)
            waiting.join(10)
        self.assertEqual([result["state"] for result in outcome], ["already there"])
        self.assertEqual(self.site.seen, [])

    def test_the_progress_is_told_on_the_way(self) -> None:
        self.want(self.model())
        lock = self.place().with_name("a.safetensors.lock")
        with mock.patch.object(models, "PROGRESS_S", 0):
            self.download(["a.safetensors"])
        lines = [line for line in self.said if "a.safetensors: " in line and "%" in line]
        self.assertTrue(lines)
        self.assertIn("of 5.0 KB", lines[-1])
        self.assertIn("(100%)", lines[-1])
        self.assertFalse(lock.exists())

    def test_progress_is_not_told_more_often_than_asked(self) -> None:
        self.want(self.model())
        self.download(["a.safetensors"])
        self.assertEqual([line for line in self.said if "%" in line], [])

    def test_a_finished_file_is_moved_into_place_but_never_over_one(self) -> None:
        part, place = self.models / "x.part", self.models / "x"
        part.write_bytes(b"new")
        models._move_in(part, place)
        self.assertEqual((place.read_bytes(), part.exists()), (b"new", False))
        part.write_bytes(b"newer")
        with self.assertRaises(FileExistsError):
            models._move_in(part, place)
        self.assertEqual((place.read_bytes(), part.read_bytes()), (b"new", b"newer"))

    def test_a_disk_without_links_moves_the_file_by_renaming_it(self) -> None:
        part, place = self.models / "x.part", self.models / "x"
        part.write_bytes(b"new")
        import errno

        with mock.patch.object(models.os, "name", "posix"), mock.patch.object(models.os, "link", side_effect=OSError(errno.EPERM, "no links")):
            models._move_in(part, place)
            self.assertEqual((place.read_bytes(), part.exists()), (b"new", False))
            part.write_bytes(b"newer")
            with self.assertRaises(FileExistsError):
                models._move_in(part, place)
        self.assertEqual(place.read_bytes(), b"new")

    def test_the_content_range_is_read_strictly(self) -> None:
        self.assertEqual(models._content_range("bytes 100-199/1000"), (100, 199, 1000))
        for text in (None, "", "bytes */1000", "bytes 1-2/*", "items 1-2/3", "bytes a-b/c", "bytes 100"):
            with self.subTest(text=text):
                self.assertIsNone(models._content_range(text))

    def test_the_names_of_a_download_are_not_a_way_to_run_something(self) -> None:
        self.want(self.model(file="a.safetensors; echo x", path="/a.safetensors"))
        with self.assertRaises(models.ModelsError):
            self.download(["a.safetensors; echo x"], ["a.safetensors; echo x=5000"])  # not a model name that can be on any file system we write to

    def test_a_download_into_a_new_folder_makes_it(self) -> None:
        self.want(self.model(folder="unet/flux"))
        self.assertEqual(self.download(["a.safetensors"])[0]["state"], "downloaded")
        self.assertEqual(self.place(folder="unet/flux").read_bytes(), BODY)

    def test_a_folder_that_is_a_file_is_told(self) -> None:
        self.want(self.model(folder="unet"))
        (self.models / "unet").write_text("not a folder")
        (result,) = self.download(["a.safetensors"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("not a folder", result["problem"])


class Unused(Case):
    def setUp(self) -> None:
        super().setUp()
        self.second = self.project.parent / "second"
        (self.second / "keepcool").mkdir(parents=True)
        self.one = self.put(b"1" * 10, "one.safetensors")
        self.two = self.put(b"2" * 20, "two.gguf", "unet/flux")
        self.three = self.put(b"3" * 30, "three.safetensors", "loras")
        self.byhand = self.put(b"4" * 40, "byhand.safetensors")
        stamp = {"sha256": "a" * 64, "mtime_ns": 1, "downloaded": True, "downloaded_at": "2026-01-31T09:30:00Z"}
        models._remember(
            self.home,
            [
                {"file": "one.safetensors", "folder": "checkpoints", "bytes": 10, **stamp},
                {"file": "two.gguf", "folder": "unet/flux", "bytes": 20, **stamp},
                {"file": "three.safetensors", "folder": "loras", "bytes": 30, **stamp},
                {"file": "byhand.safetensors", "folder": "checkpoints", "bytes": 40, **stamp, "downloaded": False},
            ],
        )
        self.listed([self.project, self.second])

    def listed(self, projects: "list[Any]") -> None:
        formats.write(self.home / "config.json", "machine", {"projects": [{"path": str(path), "models": []} for path in projects]})

    def needs(self, project: Path, *entries: dict) -> None:
        formats.write(project / "keepcool" / "keepcool.json", "config", {"models": list(entries)})

    def entry(self, file: str, folder: str) -> dict:
        return {"file": file, "folder": folder}

    def unused(self) -> dict:
        return models.unused(home=self.home, models_folder=self.models)

    def test_a_model_downloaded_for_a_project_of_another_machine_is_not_called_unused(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        done = [{"file": "two.gguf", "folder": "unet/flux", "state": "downloaded", "path": str(self.two), "bytes": 20, "sha256": "a" * 64}]
        entries = [{"file": "two.gguf", "folder": "unet/flux"}]
        with mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(json.dumps({"models": entries, "files": ["two.gguf"], "yes_to": ["two.gguf=20"]}).encode()))), mock.patch.object(models, "download", return_value=done) as called:
            models.for_remote("download", home=self.home, models_folder=self.models)
        self.assertEqual(called.call_args.args[1:3], (["two.gguf"], ["two.gguf=20"]))  # the names and the yes came on standard input
        self.assertEqual([entry["file"] for entry in self.unused()["unused"]], ["one.safetensors", "three.safetensors"])

    def test_a_list_of_models_kept_for_other_machines_that_is_damaged_means_nobody_can_tell(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        (self.home / models.FOR_REMOTE_NOTE).write_text('{"format": "keepcool/remote_models", "version": 1, "models": ["unet/flux/two.g', encoding="utf-8")
        found = self.unused()
        self.assertEqual((found["can_tell"], found["unused"]), (False, None))
        self.assertIn("cannot tell", found["message"])
        self.assertIn(models.FOR_REMOTE_NOTE, found["message"])

    def test_the_list_of_models_kept_for_other_machines_is_a_file_of_its_own_kind_and_grows(self) -> None:
        models._remember_for_remote(self.home, [{"file": "two.gguf", "folder": "unet/flux"}])
        models._remember_for_remote(self.home, [{"file": "one.safetensors", "folder": "checkpoints"}])
        self.assertEqual(formats.read(self.home / models.FOR_REMOTE_NOTE, "remote_models")["models"], ["checkpoints/one.safetensors", "unet/flux/two.gguf"])

    def test_a_damaged_list_of_models_kept_for_other_machines_is_put_aside_when_a_new_model_is_kept(self) -> None:
        (self.home / models.FOR_REMOTE_NOTE).write_text("[\"unet/flux/two.g", encoding="utf-8")
        models._remember_for_remote(self.home, [{"file": "one.safetensors", "folder": "checkpoints"}])
        self.assertEqual(formats.read(self.home / models.FOR_REMOTE_NOTE, "remote_models")["models"], ["checkpoints/one.safetensors"])
        self.assertTrue((self.home / (models.FOR_REMOTE_NOTE + ".damaged")).is_file())

    def test_the_plain_list_that_an_earlier_version_wrote_is_read_as_the_models_kept_for_other_machines(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        (self.home / models.FOR_REMOTE_NOTE).write_text(json.dumps(["unet/flux/two.gguf"]), encoding="utf-8")
        self.assertEqual([entry["file"] for entry in self.unused()["unused"]], ["one.safetensors", "three.safetensors"])
        models._remember_for_remote(self.home, [{"file": "one.safetensors", "folder": "checkpoints"}])
        self.assertEqual(formats.read(self.home / models.FOR_REMOTE_NOTE, "remote_models")["models"], ["checkpoints/one.safetensors", "unet/flux/two.gguf"])
        self.assertEqual(sorted(path.name for path in self.home.glob(models.FOR_REMOTE_NOTE + "*")), [models.FOR_REMOTE_NOTE])
        self.assertEqual([entry["file"] for entry in self.unused()["unused"]], ["three.safetensors"])

    def test_while_a_damaged_list_is_put_aside_nobody_can_tell_what_is_unused_and_a_second_one_does_not_replace_it(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        note = self.home / models.FOR_REMOTE_NOTE
        note.write_text("[\"unet/flux/two.g", encoding="utf-8")
        models._remember_for_remote(self.home, [{"file": "one.safetensors", "folder": "checkpoints"}])
        found = self.unused()
        self.assertEqual((found["can_tell"], found["unused"]), (False, None))
        self.assertIn("cannot tell", found["message"])
        note.write_text("{not json", encoding="utf-8")
        models._remember_for_remote(self.home, [{"file": "two.gguf", "folder": "unet/flux"}])
        aside = self.home / (models.FOR_REMOTE_NOTE + ".damaged")
        self.assertEqual(aside.read_text(encoding="utf-8"), "[\"unet/flux/two.g")
        self.assertEqual(len(list(self.home.glob(models.FOR_REMOTE_NOTE + ".damaged*"))), 2)

    def test_a_damaged_list_that_was_put_aside_and_whose_new_list_could_not_be_written_still_means_nobody_can_tell(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        (self.home / models.FOR_REMOTE_NOTE).write_text("{ broken", encoding="utf-8")
        real = formats.write

        def full(path: Any, kind: str, document: Any) -> Any:
            if kind == "remote_models":
                raise OSError(28, "No space left on device")
            return real(path, kind, document)

        with mock.patch.object(formats, "write", full), self.assertRaises(OSError):
            models._remember_for_remote(self.home, [{"file": "one.safetensors", "folder": "checkpoints"}])
        self.assertFalse((self.home / models.FOR_REMOTE_NOTE).exists())  # the list is aside, and no new one is there
        found = self.unused()
        self.assertEqual((found["can_tell"], found["unused"]), (False, None))
        self.assertIn("cannot tell", found["message"])

    def test_what_no_project_needs_is_listed_with_where_it_is_and_what_it_weighs(self) -> None:
        self.needs(self.project, self.entry("one.safetensors", "checkpoints"))
        self.needs(self.second)
        found = self.unused()
        self.assertTrue(found["can_tell"])
        self.assertEqual([(entry["file"], entry["folder"], entry["path"], entry["bytes"], entry["downloaded_at"]) for entry in found["unused"]], [("two.gguf", "unet/flux", str(self.two), 20, "2026-01-31T09:30:00Z"), ("three.safetensors", "loras", str(self.three), 30, "2026-01-31T09:30:00Z")])
        self.assertEqual(found["bytes"], 50)
        self.assertIn("Nothing was deleted", found["message"])

    def test_a_model_that_any_project_needs_is_not_unused(self) -> None:
        self.needs(self.project, self.entry("one.safetensors", "checkpoints"))
        self.needs(self.second, self.entry("two.gguf", "unet/flux"), self.entry("three.safetensors", "loras"))
        self.assertEqual(self.unused()["unused"], [])

    def test_a_model_is_the_same_by_folder_and_file_not_by_file_alone(self) -> None:
        self.needs(self.project, self.entry("one.safetensors", "loras"), self.entry("two.gguf", "unet"))
        self.needs(self.second)
        self.assertEqual([entry["file"] for entry in self.unused()["unused"]], ["one.safetensors", "two.gguf", "three.safetensors"])

    def test_a_file_that_keepcool_did_not_download_is_never_listed(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        self.assertNotIn("byhand.safetensors", [entry["file"] for entry in self.unused()["unused"]])
        self.assertTrue(self.byhand.exists())

    def test_nothing_is_ever_deleted(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        before = sorted(path for path in self.models.rglob("*"))
        self.unused()
        self.assertEqual(sorted(path for path in self.models.rglob("*")), before)
        self.assertEqual(self.two.read_bytes(), b"2" * 20)

    def test_a_file_that_was_deleted_by_hand_is_not_listed(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        self.two.unlink()
        self.assertEqual([entry["file"] for entry in self.unused()["unused"]], ["one.safetensors", "three.safetensors"])

    def test_a_project_that_cannot_be_read_is_named_and_nobody_can_tell(self) -> None:
        self.needs(self.project)
        gone = self.project.parent / "on-another-machine"
        self.listed([self.project, gone, self.second])
        for second in ("missing", "broken", "oddmodel"):
            with self.subTest(second=second):
                path = self.second / "keepcool" / "keepcool.json"
                if second == "missing":
                    path.unlink(missing_ok=True)
                elif second == "broken":
                    path.write_text("{", encoding="utf-8")
                else:
                    self.needs(self.second, {"file": "../x.gguf", "folder": "a"}, "str")
                found = self.unused()
                self.assertFalse(found["can_tell"])
                self.assertIsNone(found["unused"])
                self.assertIn("cannot tell", found["message"])
                self.assertEqual([entry["project"] for entry in found["unreadable"]], [str(gone), str(self.second)])
                self.assertIn("not there on this machine", found["unreadable"][0]["problem"])
                self.assertIn("keepcool.json", found["unreadable"][1]["problem"])
        self.assertTrue(self.one.exists())

    def test_a_project_without_a_path_is_one_that_cannot_be_read(self) -> None:
        formats.write(self.home / "config.json", "machine", {"projects": [{"models": []}]})
        found = self.unused()
        self.assertEqual((found["can_tell"], found["unused"]), (False, None))

    def test_a_machine_that_lists_no_project_has_all_it_downloaded_unused(self) -> None:
        self.listed([])
        self.assertEqual(len(self.unused()["unused"]), 3)

    def test_a_machine_with_no_list_of_projects_cannot_tell(self) -> None:
        (self.home / "config.json").unlink()
        found = self.unused()
        self.assertEqual((found["can_tell"], found["unused"]), (False, None))
        self.assertIn("cannot tell", found["message"])

    def test_a_machine_that_has_downloaded_nothing_has_nothing_unused(self) -> None:
        (self.home / "models.json").unlink()
        self.needs(self.project)
        self.needs(self.second)
        self.assertEqual(self.unused()["unused"], [])

    def test_the_models_folder_must_be_known(self) -> None:
        with self.assertRaisesRegex(models.ModelsError, "models-folder"):
            models.unused(home=self.home)

    def test_what_a_download_does_makes_it_part_of_this(self) -> None:
        self.needs(self.project)
        self.needs(self.second)
        self.site.serve("/new", OTHER)
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"models": [self.model(file="new.safetensors", body=OTHER, path="/new")]})
        self.download(["new.safetensors"], [f"new.safetensors={len(OTHER)}"])
        self.assertNotIn("new.safetensors", [entry["file"] for entry in self.unused()["unused"]])
        self.needs(self.project)
        self.assertIn("new.safetensors", [entry["file"] for entry in self.unused()["unused"]])


class Starter(Case):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.project / "keepcool" / "keepcool.json"

    def test_the_starter_models_come_with_how_to_add_one(self) -> None:
        found = models.starter()
        self.assertEqual([entry["key"] for entry in found["models"]], ["sdxl-base"])
        self.assertIn("models add --project . --starter", found["add"])

    def test_the_sdxl_base_model_is_declared_as_published(self) -> None:
        (entry,) = models.starter()["models"]
        self.assertEqual((entry["file"], entry["folder"], entry["bytes"]), ("sd_xl_base_1.0.safetensors", "checkpoints", 6938078334))
        self.assertEqual(entry["sha256"], "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b")
        self.assertEqual(entry["page"], "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0")
        self.assertEqual(entry["url"], entry["page"] + "/resolve/main/sd_xl_base_1.0.safetensors")
        self.assertEqual(entry["license"]["name"], "openrail++")
        self.assertTrue(entry["license"]["url"].startswith(entry["page"] + "/"))
        self.assertIs(entry["license"]["commercial"], True)
        self.assertEqual(formats.model_problems(entry, complete=True), [])

    def test_a_starter_model_is_added_with_the_other_fields_left_as_they_are(self) -> None:
        formats.write(self.path, "config", {"pages": {"language": "it"}, "rounds_without_approval": 3, "future": {"x": [1, 2]}, "models": [self.model(file="mine.gguf", path="/m")]})
        before = formats.read(self.path, "config")
        found = models.add(self.project, "sdxl-base")
        after = formats.read(self.path, "config")
        self.assertTrue(found["added"])
        self.assertEqual({name: value for name, value in after.items() if name != "models"}, {name: value for name, value in before.items() if name != "models"})
        self.assertEqual(after["models"][0], before["models"][0])
        self.assertEqual(after["models"][1], found["model"])
        self.assertEqual(set(found["model"]), {"file", "folder", "url", "page", "sha256", "bytes", "license"})
        self.assertEqual(formats.model_problems(after["models"][1]), [])

    def test_a_project_with_no_models_yet_gets_the_list(self) -> None:
        formats.write(self.path, "config", {})
        models.add(self.project, "sdxl-base")
        self.assertEqual([entry["file"] for entry in formats.read(self.path, "config")["models"]], ["sd_xl_base_1.0.safetensors"])

    def test_adding_twice_changes_nothing(self) -> None:
        formats.write(self.path, "config", {})
        models.add(self.project, "sdxl-base")
        before = self.path.read_bytes()
        found = models.add(self.project, "sdxl-base")
        self.assertFalse(found["added"])
        self.assertIn("already", found["message"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_model_the_project_lists_already_by_hand_is_not_added_over(self) -> None:
        mine = {"file": "sd_xl_base_1.0.safetensors", "folder": "checkpoints", "note": "mine"}
        formats.write(self.path, "config", {"models": [mine]})
        self.assertFalse(models.add(self.project, "sdxl-base")["added"])
        self.assertEqual(formats.read(self.path, "config")["models"], [mine])

    def test_an_unknown_starter_names_the_ones_there_are(self) -> None:
        formats.write(self.path, "config", {})
        with self.assertRaisesRegex(models.ModelsError, "is not a starter model.*sdxl-base"):
            models.add(self.project, "flux")

    def test_a_project_that_is_not_set_up_is_told_to_run_setup(self) -> None:
        self.path.unlink(missing_ok=True)
        with self.assertRaisesRegex(models.ModelsError, "setup create"):
            models.add(self.project, "sdxl-base")
        self.assertFalse(self.path.exists())

    def test_a_config_that_cannot_be_read_is_not_overwritten(self) -> None:
        self.path.write_text('{"format": "keepcool/config", "version": 9}', encoding="utf-8")
        with self.assertRaises(formats.FormatError):
            models.add(self.project, "sdxl-base")
        self.assertIn('"version": 9', self.path.read_text(encoding="utf-8"))

    def test_the_file_is_written_with_its_lock_held(self) -> None:
        formats.write(self.path, "config", {})
        with locks.alone(self.path):
            with self.assertRaises(locks.Busy):
                models.add(self.project, "sdxl-base")
        self.assertNotIn("models", formats.read(self.path, "config"))


class Door(Case):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = models.main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def common(self) -> "list[str]":
        return ["--home", str(self.home), "--models-folder", str(self.models)]

    def test_list_prints_json(self) -> None:
        self.want(self.model())
        code, out, err = self.run_main("list", "--project", str(self.project), *self.common())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["models"][0]["state"], "missing")

    def test_list_with_check_computes_again(self) -> None:
        self.want(self.model())
        self.put()
        with mock.patch.object(models, "_fingerprint", wraps=models._fingerprint) as computed:
            self.run_main("list", "--project", str(self.project), *self.common())
            self.run_main("list", "--project", str(self.project), *self.common(), "--check")
        self.assertEqual(computed.call_count, 2)

    def test_download_prints_json_and_exits_0_when_it_worked(self) -> None:
        self.want(self.model())
        code, out, err = self.run_main("download", "--project", str(self.project), *self.common(), "--file", "a.safetensors", "--yes-to", "a.safetensors=5000")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)[0]["state"], "downloaded")

    def test_download_that_failed_prints_what_was_done_and_exits_1(self) -> None:
        self.want(self.model(), self.model(file="b.safetensors", path="/missing"))
        code, out, err = self.run_main("download", "--project", str(self.project), *self.common(), "--file", "a.safetensors", "--file", "b.safetensors", "--yes-to", "a.safetensors=5000", "--yes-to", "b.safetensors=5000")
        self.assertEqual(code, 1)
        self.assertEqual([entry["state"] for entry in json.loads(out)], ["downloaded", "failed"])
        self.assertIn("keepcool: ", err)
        self.assertIn("404", err)

    def test_a_refusal_is_one_line_on_stderr_and_no_json(self) -> None:
        self.want(self.model())
        code, out, err = self.run_main("download", "--project", str(self.project), *self.common(), "--file", "a.safetensors", "--yes-to", "a.safetensors=1")
        self.assertEqual((code, out), (1, ""))
        self.assertRegex(err, r"^keepcool: nothing was downloaded: .*\n$")

    def test_download_asks_for_a_file_and_a_yes(self) -> None:
        for arguments in (["download"], ["download", "--file", "a.safetensors"], ["download", "--yes-to", "a.safetensors=5"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    models.main(arguments)

    def test_unused_prints_json(self) -> None:
        formats.write(self.home / "config.json", "machine", {"projects": []})
        code, out, _ = self.run_main("unused", *self.common())
        self.assertEqual((code, json.loads(out)["unused"]), (0, []))

    def test_starter_and_add(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {})
        code, out, _ = self.run_main("starter")
        self.assertEqual((code, json.loads(out)["models"][0]["key"]), (0, "sdxl-base"))
        code, out, _ = self.run_main("add", "--project", str(self.project), "--starter", "sdxl-base")
        self.assertEqual((code, json.loads(out)["added"]), (0, True))
        code, out, err = self.run_main("add", "--project", str(self.project), "--starter", "nope")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not a starter model", err)

    def test_the_door_knows_the_command(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR), "models", "starter"], capture_output=True, text=True, timeout=60, check=False, cwd=self.home)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["models"][0]["key"], "sdxl-base")
        done = subprocess.run([sys.executable, str(DOOR)], capture_output=True, text=True, timeout=60, check=False, cwd=self.home)
        self.assertIn("models", done.stderr)


if __name__ == "__main__":
    unittest.main()
