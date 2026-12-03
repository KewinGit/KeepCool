"""Pictures read and shrunk without any library: PNG of every sort, GIF frames, small copies."""

import base64
import struct
import unittest
import zlib

from keepcool import pictures
from keepcool.pictures import Picture, PictureError

from .pictures_for_tests import BLUE, CLEAR, GREEN, RED, gif, png, side_by_side, solid, wav


def raw_png(width: int, height: int, depth: int, colour: int, rows: "list[bytes]", *, palette: bytes = b"", transparent: bytes = b"", interlaced: int = 0) -> bytes:
    """A PNG built by hand. Each row starts with the number of its filter."""

    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    out = pictures.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlaced))
    if palette:
        out += chunk(b"PLTE", palette)
    if transparent:
        out += chunk(b"tRNS", transparent)
    return out + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


class Png(unittest.TestCase):
    def test_what_is_written_is_read_back(self) -> None:
        picture = Picture(3, 2, bytes(range(24)))
        self.assertEqual(pictures.read_png(pictures.write_png(picture)), picture)

    def test_every_row_filter_is_undone(self) -> None:
        rows = [
            b"\0" + bytes([10, 20, 30, 40, 50, 60]),
            b"\1" + bytes([1, 2, 3, 4, 5, 6]),  # against the left: 1 2 3 5 7 9
            b"\2" + bytes([1, 1, 1, 1, 1, 1]),  # against above: 2 3 4 6 8 10
            b"\3" + bytes([10, 10, 10, 10, 10, 10]),  # against the mean of left and above: 11 11 12 18 19 21
            b"\4" + bytes([1, 1, 1, 250, 250, 250]),  # against the nearest of left, above and corner
        ]
        got = pictures.read_png(raw_png(2, 5, 8, 2, rows)).pixels
        rgb = [got[i : i + 3] for i in range(0, len(got), 4)]
        self.assertEqual(
            [tuple(colour) for colour in rgb],
            [(10, 20, 30), (40, 50, 60), (1, 2, 3), (5, 7, 9), (2, 3, 4), (6, 8, 10), (11, 11, 12), (18, 19, 21), (12, 12, 13), (12, 13, 15)],
        )

    def test_greys_palettes_and_depths(self) -> None:
        cases = (
            ("one bit", raw_png(2, 1, 1, 0, [b"\0\x40"]), [0, 0, 0, 255, 255, 255, 255, 255]),
            ("four bits", raw_png(2, 1, 4, 0, [b"\0\x0f"]), [0, 0, 0, 255, 255, 255, 255, 255]),
            ("sixteen bits", raw_png(1, 1, 16, 2, [b"\0\xff\x01\x80\x02\x00\x03"]), [255, 128, 0, 255]),
            ("grey and alpha", raw_png(1, 1, 8, 4, [b"\0\x64\x32"]), [100, 100, 100, 50]),
            ("palette", raw_png(2, 1, 2, 3, [b"\0\x10"], palette=b"\x01\x02\x03\x04\x05\x06", transparent=b"\x07"), [1, 2, 3, 7, 4, 5, 6, 255]),
            ("clear grey", raw_png(2, 1, 8, 0, [b"\0\x09\x0a"], transparent=b"\0\x0a"), [9, 9, 9, 255, 10, 10, 10, 0]),
            ("clear colour", raw_png(1, 1, 8, 2, [b"\0\1\2\3"], transparent=b"\0\1\0\2\0\3"), [1, 2, 3, 0]),
        )
        for name, data, expected in cases:
            with self.subTest(name):
                self.assertEqual(list(pictures.read_png(data).pixels), expected)

    def test_interlaced_rows_go_to_their_place(self) -> None:
        # 3 by 3, the seven passes: (0,0) | - | - | (2,0) | (0,2)(2,2) | (1,0)(1,2) | (0,1)(1,1)(2,1)
        rows = [b"\0\1", b"\0\3", b"\0\7\x09", b"\0\2", b"\0\x08", b"\0\4\5\6"]
        got = pictures.read_png(raw_png(3, 3, 8, 0, rows, interlaced=1)).pixels
        self.assertEqual([got[i] for i in range(0, len(got), 4)], [1, 2, 3, 4, 5, 6, 7, 8, 9])

    def test_a_damaged_file_is_refused_in_words(self) -> None:
        whole = png()
        for cut in range(len(whole) - 16):  # from there on only the check sums are missing, and the pixels are all there
            with self.subTest(cut=cut), self.assertRaises(PictureError):
                pictures.read_png(whole[:cut])
        with self.assertRaisesRegex(PictureError, "not in its palette"):
            pictures.read_png(raw_png(1, 1, 8, 3, [b"\0\5"], palette=b"\1\2\3"))

    def test_a_picture_too_large_is_refused_before_it_is_unpacked(self) -> None:
        with self.assertRaisesRegex(PictureError, "too large"):
            pictures.read_png(raw_png(100_000, 100_000, 8, 6, [b"\0"]))


class Gif(unittest.TestCase):
    def test_frames_come_with_their_time(self) -> None:
        frames = pictures.read_gif(gif((0, 8), (1, 12), (2, 3)))
        self.assertEqual([ms for _, ms in frames], [80, 120, 30])
        self.assertEqual([picture.pixels[:4] for picture, _ in frames], [RED, GREEN, BLUE])
        self.assertEqual((frames[0][0].width, frames[0][0].height, len(frames[0][0].pixels)), (2, 2, 16))

    def test_a_time_too_short_is_the_one_browsers_use(self) -> None:
        self.assertEqual([ms for _, ms in pictures.read_gif(gif((0, 0), (1, 1), (2, 2)))], [100, 100, 20])

    def test_pieces_are_put_over_what_was_there_and_taken_away_as_they_ask(self) -> None:
        # A 2 by 1 canvas: red everywhere, then one green pixel on the left, then one blue pixel on the right.
        # The green one asks to be taken away in three different ways.
        def file(disposal: int) -> bytes:
            out = b"GIF89a" + struct.pack("<HHBBB", 2, 1, 0x81, 0, 0) + b"\xff\0\0\0\xff\0\0\0\xff\0\0\0"
            for left, width, colour, way in ((0, 2, 0, 1), (0, 1, 1, disposal), (1, 1, 2, 1)):
                codes = [code for _ in range(width) for code in (4, colour)] + [5]
                value = sum(code << (3 * place) for place, code in enumerate(codes))
                packed = value.to_bytes(2, "little")
                out += b"\x21\xf9\x04" + bytes([way << 2]) + struct.pack("<HBB", 10, 0, 0)
                out += b"\x2c" + struct.pack("<HHHHB", left, 0, width, 1, 0) + b"\x02" + bytes([len(packed)]) + packed + b"\0"
            return out + b"\x3b"

        for disposal, expected in ((1, GREEN + BLUE), (2, CLEAR + BLUE), (3, RED + BLUE)):
            with self.subTest(disposal=disposal):
                frames = pictures.read_gif(file(disposal))
                self.assertEqual(frames[0][0].pixels, RED + RED)
                self.assertEqual(frames[1][0].pixels, GREEN + RED)
                self.assertEqual(frames[2][0].pixels, expected)

    def test_a_file_with_a_growing_table_is_read(self) -> None:
        # 64 by 64, drawn with 8 colours in a pattern long enough to make the codes grow; checked against Pillow once.
        data = base64.b64decode(GROWING)
        picture = pictures.read_gif(data)[0][0]
        for y in range(64):
            for x in range(64):
                level = (x * x + 3 * y) % 8 * 36
                place = (y * 64 + x) * 4
                self.assertEqual(tuple(picture.pixels[place : place + 4]), (level, level, level, 255), (x, y))

    def test_a_damaged_file_is_refused_in_words(self) -> None:
        whole = gif((0, 8), (1, 12))
        for cut in range(len(whole) - 1):
            with self.subTest(cut=cut), self.assertRaises(PictureError):
                pictures.read_gif(whole[:cut])


class Kinds(unittest.TestCase):
    def test_a_file_is_known_by_its_first_bytes(self) -> None:
        cases = (
            (png(), "png"),
            (gif((0, 1)), "gif"),
            (b"\xff\xd8\xff\xe0\0\x10JFIF\0", "jpeg"),
            (b"RIFF\0\0\0\0WEBPVP8 ", "webp"),
            (wav(), "wav"),
            (b"OggS\0\2", "ogg"),
            (b"ID3\4\0", "mp3"),
            (b"\xff\xfb\x90\x64", "mp3"),
            (b"\n<svg xmlns='http://www.w3.org/2000/svg'/>", "svg"),
            (b"<html>", None),
            (b"MZ\x90\0", None),
            (b"", None),
        )
        for data, expected in cases:
            with self.subTest(expected=expected, data=data[:8]):
                self.assertEqual(pictures.kind_of(data[:64]), expected)


class Smaller(unittest.TestCase):
    def test_a_picture_is_made_to_fit_and_never_enlarged(self) -> None:
        small = solid(RED, 10, 4)
        self.assertIs(pictures.shrink(small, 10), small)
        for size, expected in (((1024, 512), (256, 128)), ((512, 2048), (64, 256)), ((300, 1), (256, 1)), ((257, 257), (256, 256))):
            with self.subTest(size=size):
                result = pictures.shrink(solid(RED, *size), 256)
                self.assertEqual((result.width, result.height), expected)
                self.assertEqual(result.pixels, RED * (expected[0] * expected[1]))

    def test_colours_are_averaged_and_clear_pixels_count_only_for_their_clearness(self) -> None:
        picture = Picture(4, 2, (RED + CLEAR + GREEN + BLUE) * 2)
        result = pictures.shrink(picture, 2)
        self.assertEqual([tuple(result.pixels[i : i + 4]) for i in (0, 4)], [(255, 0, 0, 127), (0, 127, 127, 255)])

    def test_a_piece_is_cut_out(self) -> None:
        sheet = pictures.read_png(side_by_side(RED, GREEN, BLUE, width=2, height=3))
        self.assertEqual(pictures.crop(sheet, 2, 0, 2, 3), solid(GREEN, 2, 3))
        for outside in ((-1, 0, 1, 1), (5, 0, 2, 1), (0, 3, 1, 1), (0, 0, 0, 1)):
            with self.subTest(outside=outside), self.assertRaises(PictureError):
                pictures.crop(sheet, *outside)


GROWING = "R0lGODdhQABAAIcAAAAAACQkJEhISGxsbJCQkLS0tNjY2Pz8/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACwAAAAAQABAAEAI/wABBCAQQCBBgwUHJjyoEKHDhhAZSlxI8eFEixUjZryoEaPHjiA5itxI8uNIkyVDpjypEqXLljBZylxJ8+VMmzVj5rypEydOAgUAFAAqlOjQoEeLIjXKdKlTpVCTSm0alerUp1erYrXKdatXrWCziu0aluzYr2fLojXLdq1btXDTym0bl+7ct3fr4rVr18ABAQf8AhYc+G/hwYYJK07MGLHjw5AJCxhgYMDkypctU9aMeXPmz55Ddx7NuXTmxY9RR268OjVr1ZJFm5YNmnTt2bZpb4b9urfr362Dx85NHLfx28h1V+YNnLlw388BJy8+/bhy68uhO9+uvbv069XDg/8fn7259+jonYunTh67e+7m46eHvt59/fu7z8OfL3+4/fb4sVfZAAQcQACBBiJ4YIELJsigghA+KKGDFDZooYIBCFCAABlu2CGHGoLoYYgflkjiiSOmKOKKHx4AwAAAuAijjDG+WOOMNtKoY4484ujjjUDSWIABARgwZJFHGkmkkkgumeSTTkbZ5JRMVplkhBVieeGEW2bJpZYYosiimCaqWOaYZpIZ4o4/shlkj2+2CaebQkpppZ1QUpnnnXriuSSYXwbq5aBdFhpmmoiiqeiZjKq5IZ1zRirnpHFWWmefmPKp6Z6c+lkkoISCaqigoxrYaKKnLuqoqo9KaqmrkFJ1GqtQnm5aa6eZ4loZqaL2yuuvpq6a6rDCFtuqrLAmi+yytOZ667PORrtrqMCWaq2oxKJqLKvczuqtsq8yq+u40Noqra/Upnstqdly2+67a4L7LbPzAkmutPeaqym666rL76HubguvtseGa3C9CNuY78Ll5hsQADs="


if __name__ == "__main__":
    unittest.main()
