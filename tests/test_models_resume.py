"""Resuming a download: the room that it needs, and what is said of an old partial file."""

import collections
import shutil
from unittest import mock

from keepcool import models

from .test_models import BODY, Case


class Resuming(Case):
    def tight_disk(self, free: int) -> mock._patch:
        """A disk with this many bytes free before anything of the models folder is on it."""
        usage = collections.namedtuple("usage", "total used free")

        def look(path: object) -> object:
            used = sum(each.stat().st_size for each in self.models.rglob("*") if each.is_file())
            return usage(free + used, used, free - used)

        return mock.patch.object(shutil, "disk_usage", look)

    def test_a_download_that_goes_on_asks_for_the_room_of_the_copy_too_before_it_fetches_and_names_the_partial_file(self) -> None:
        self.want(self.model())
        with self.tight_disk(6500):  # the model is 5000 bytes: it fits once, with room to spare, and not twice
            self.site.serve("/a.safetensors", cut=2000)
            (cut,) = self.download(["a.safetensors"])
            self.assertEqual(cut["state"], "failed")
            (part,) = self.parts()
            asked = len(self.site.seen)
            self.site.serve("/a.safetensors")
            (second,) = self.download(["a.safetensors"])
            self.assertEqual(second["state"], "failed")
            self.assertIn("not enough room", second["problem"])
            self.assertIn(str(part), second["problem"])
            self.assertIn("start over", second["problem"])
            self.assertEqual(len(self.site.seen), asked, "nothing was fetched for a copy that would not fit")
            part.unlink()
            (third,) = self.download(["a.safetensors"])
            self.assertEqual((third["state"], self.place().read_bytes()), ("downloaded", BODY), "starting over fits")

    def test_the_room_that_is_missing_names_the_partial_file_that_is_there_and_not_one_that_is_not(self) -> None:
        part = self.part_of()
        part.parent.mkdir(parents=True)
        with self.tight_disk(10):
            with self.assertRaises(models.ModelsError) as nothing_there:
                models._room_for(part, 100, "a.safetensors")
            part.write_bytes(b"x")
            with self.assertRaises(models.ModelsError) as there:
                models._room_for(part, 100, "a.safetensors")
        self.assertNotIn("partial file", str(nothing_there.exception))
        self.assertIn(str(part), str(there.exception))

    def test_a_download_cut_again_after_the_server_ignored_the_range_does_not_tell_what_to_do_with_the_old_partial_file(self) -> None:
        self.want(self.model())
        part = self.part_of()
        part.parent.mkdir(parents=True)
        part.write_bytes(BODY[:2000])
        self.site.serve("/a.safetensors", ranges=False, cut=3000)
        (cut,) = self.download(["a.safetensors"])
        self.assertEqual(cut["state"], "failed")
        self.assertIn("go on from there", cut["problem"])
        self.assertNotIn("by hand", cut["problem"])
        self.assertIn("is not used any more", cut["problem"])
        self.site.serve("/a.safetensors", ranges=False)
        (done,) = self.download(["a.safetensors"])
        self.assertEqual((done["state"], self.place().read_bytes()), ("downloaded", BODY))
        self.assertIn(str(part), done["note"], "it is told when the download is over")
