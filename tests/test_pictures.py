"""Pictures read and shrunk without any library: PNG of every sort, GIF frames, small copies."""

import base64
import struct
import unittest
import zlib
from unittest import mock

from keepcool import pictures
from keepcool.pictures import Picture, PictureError

from .pictures_for_tests import (
    BLUE,
    CLEAR,
    GREEN,
    RED,
    gif,
    png,
    side_by_side,
    solid,
    wav,
)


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


def lzw(indexes: bytes, smallest: int) -> "tuple[bytes, int]":
    """GIF compression with a clear code first and no other, so that a long picture fills the table. Gives the bytes and the number of codes."""
    clear, stop = 1 << smallest, (1 << smallest) + 1
    base = stop + 1
    table = {bytes([i]): i for i in range(clear)}
    following, held, held_bits, out, count = base, 0, 0, bytearray(), 0

    def emit(code: int, known: int) -> None:
        nonlocal held, held_bits, count
        size = smallest + 1
        while known >= 1 << size and size < 12:  # the size the reader has by then: it is one entry behind
            size += 1
        held |= code << held_bits
        held_bits += size
        count += 1
        while held_bits >= 8:
            out.append(held & 255)
            held >>= 8
            held_bits -= 8

    emit(clear, base)
    current = b""
    for value in indexes:
        longer = current + bytes([value])
        if longer in table:
            current = longer
            continue
        emit(table[current], max(following - 1, base))
        if following < 4096:
            table[longer] = following
            following += 1
        current = bytes([value])
    emit(table[current], max(following - 1, base))
    emit(stop, following)
    if held_bits:
        out.append(held & 255)
    return bytes(out), count


def blocks(data: bytes) -> bytes:
    """Data as the sub-blocks of a GIF, with their terminator."""
    return b"".join(bytes([len(data[i : i + 255])]) + data[i : i + 255] for i in range(0, len(data), 255)) + b"\0"


def palette_of(colours: "list[bytes]") -> "tuple[bytes, int]":
    """The bytes of a colour table (padded to a power of two) and its size field."""
    size = 1
    while 2 << size < len(colours):
        size += 1
    wanted = 2 << size
    return b"".join(colour[:3] for colour in colours) + bytes(3 * (wanted - len(colours))), size


def frame_of(indexes: bytes, columns: int, rows: int, *, left: int = 0, top: int = 0, local: "list[bytes] | None" = None, control: "tuple[int, int, int | None] | None" = None, smallest: int = 2, interlaced: bool = False) -> bytes:
    """One GIF frame: its optional control block (disposal, hundredths of a second, clear colour), descriptor and data."""
    out = b""
    if control is not None:
        disposal, wait, clear = control
        out += b"\x21\xf9\x04" + bytes([disposal << 2 | (clear is not None)]) + struct.pack("<HBB", wait, clear or 0, 0)
    flags, table = (0x40 if interlaced else 0), b""
    if local is not None:
        table, size = palette_of(local)
        flags |= 0x80 | size
    packed, _ = lzw(indexes, smallest)
    return out + b"\x2c" + struct.pack("<HHHHB", left, top, columns, rows, flags) + table + bytes([smallest]) + blocks(packed)


def gif_file(width: int, height: int, frames: "list[bytes]", colours: "list[bytes]", *, end: bytes = b"\x3b") -> bytes:
    table, size = palette_of(colours)
    return b"GIF89a" + struct.pack("<HHBBB", width, height, 0x80 | size, 0, 0) + table + b"".join(frames) + end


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
        self.assertEqual(pictures.MAX_PIXELS, 16 * 1024 * 1024)
        with self.assertRaisesRegex(PictureError, "too large"):
            pictures.read_png(raw_png(4097, 4096, 8, 6, [b"\0"]))
        with self.assertRaisesRegex(PictureError, "cut short"):  # the size is allowed, the pixels are not there
            pictures.read_png(raw_png(4096, 4096, 8, 6, [b"\0"]))
        with self.assertRaisesRegex(PictureError, "no pixels"):
            pictures.read_png(raw_png(0, 5, 8, 6, [b"\0"]))

    def test_a_clear_colour_that_is_too_short_is_ignored(self) -> None:
        self.assertEqual(list(pictures.read_png(raw_png(1, 1, 8, 0, [b"\0\x09"], transparent=b"\0")).pixels), [9, 9, 9, 255])
        self.assertEqual(list(pictures.read_png(raw_png(1, 1, 8, 2, [b"\0\1\2\3"], transparent=b"\0\1\0\2")).pixels), [1, 2, 3, 255])
        palette = b"\1\1\1\2\2\2\3\3\3"
        got = pictures.read_png(raw_png(3, 1, 8, 3, [b"\0\0\1\2"], palette=palette, transparent=b"\0\x80")).pixels
        self.assertEqual([got[i] for i in (3, 7, 11)], [0, 128, 255])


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

    def test_a_file_cut_short_is_refused_unless_it_only_lacks_its_end(self) -> None:
        whole, first = gif((0, 8), (1, 12)), pictures.read_gif(gif((0, 8), (1, 12)))
        after_first = len(gif((0, 8))) - 1  # where the second frame starts
        for cut in range(after_first):
            with self.subTest(cut=cut), self.assertRaises(PictureError):
                pictures.read_gif(whole[:cut])
        self.assertEqual(pictures.read_gif(whole[:after_first]), first[:1])
        for cut in range(after_first + 1, len(whole) - 1):  # inside the second frame, its control block included
            with self.subTest(cut=cut), self.assertRaises(PictureError):
                pictures.read_gif(whole[:cut])
        self.assertEqual(pictures.read_gif(whole[:-1]), first)

    def test_zero_bytes_between_blocks_are_skipped(self) -> None:
        whole = gif((0, 8), (1, 12))
        after_first = len(gif((0, 8))) - 1
        padded = whole[:25] + b"\0\0" + whole[25:after_first] + b"\0" + whole[after_first:-1] + b"\0\0\0"  # even before an end that is not there
        self.assertEqual(pictures.read_gif(padded), pictures.read_gif(whole))

    def test_colours_that_are_clear_stay_as_they_were(self) -> None:
        colours = [b"\xff\0\0", b"\0\xff\0"]
        solid_red = frame_of(bytes([0, 0]), 2, 1, control=(1, 5, None))
        holes = frame_of(bytes([0, 1]), 2, 1, control=(1, 5, 0))
        alone = pictures.read_gif(gif_file(2, 1, [holes], colours))
        self.assertEqual(alone[0][0].pixels, CLEAR + GREEN)
        over = pictures.read_gif(gif_file(2, 1, [solid_red, holes], colours))
        self.assertEqual(over[1][0].pixels, RED + GREEN)

    def test_a_frame_can_have_a_palette_of_its_own(self) -> None:
        colours = [b"\xff\0\0", b"\0\xff\0"]
        own = frame_of(bytes([0, 1]), 2, 1, local=[b"\0\0\xff", b"\xff\xff\0"])
        shared = frame_of(bytes([0, 1]), 2, 1)
        frames = pictures.read_gif(gif_file(2, 1, [own, shared], colours))
        self.assertEqual(frames[0][0].pixels, BLUE + b"\xff\xff\0\xff")
        self.assertEqual(frames[1][0].pixels, RED + GREEN)

    def test_a_piece_that_sticks_out_of_the_picture_is_cut_at_its_edge(self) -> None:
        colours = [b"\xff\0\0", b"\0\xff\0"]
        outside = [frame_of(bytes([1] * 9), 3, 3, left=1, top=1), frame_of(bytes([1] * 4), 2, 2, left=5, top=5, control=(2, 5, None)), frame_of(bytes([0] * 9), 3, 3, left=1, top=1, interlaced=True)]
        frames = pictures.read_gif(gif_file(2, 2, outside, colours))
        self.assertEqual(frames[0][0].pixels, CLEAR * 3 + GREEN)
        self.assertEqual(frames[1][0].pixels, frames[0][0].pixels)
        self.assertEqual(frames[2][0].pixels, CLEAR * 3 + RED)

    def test_rows_that_are_interlaced_go_to_their_place(self) -> None:
        colours = [b"\xff\0\0", b"\0\xff\0", b"\0\0\xff", b"\0\0\0"]
        # 1 by 5 rows, stored as rows 0, 4, 2, 1, 3
        picture = pictures.read_gif(gif_file(1, 5, [frame_of(bytes([0, 1, 2, 3, 0]), 1, 5, interlaced=True)], colours))[0][0]
        self.assertEqual([picture.pixels[i : i + 3] for i in range(0, 20, 4)], [b"\xff\0\0", b"\0\0\0", b"\0\0\xff", b"\xff\0\0", b"\0\xff\0"])

    def test_nothing_of_one_frame_is_taken_to_the_next(self) -> None:
        colours = [b"\xff\0\0", b"\0\xff\0"]
        first = frame_of(bytes([0, 1]), 2, 1, control=(2, 50, 1))  # slow, clears itself away, green is clear
        second = frame_of(bytes([1, 1]), 2, 1)  # no control block: green is a colour again, nothing is cleared away
        third = frame_of(bytes([0]), 1, 1)
        frames = pictures.read_gif(gif_file(2, 1, [first, second, third], colours))
        self.assertEqual([(picture.pixels, ms) for picture, ms in frames], [(RED + CLEAR, 500), (GREEN + GREEN, 100), (RED + GREEN, 100)])

    def test_a_table_that_fills_up_is_read_to_the_end(self) -> None:
        side, seed, indexes = 160, 12345, bytearray()
        for _ in range(side * side):
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            indexes.append(seed >> 16 & 255)
        _, count = lzw(bytes(indexes), 8)
        self.assertGreater(count, 4096 + 2000, "the table was full for a long time")
        colours = [bytes((i, 255 - i, i * 7 % 256)) for i in range(256)]
        picture = pictures.read_gif(gif_file(side, side, [frame_of(bytes(indexes), side, side, smallest=8)], colours))[0][0]
        self.assertEqual(picture.pixels, b"".join(colours[value] + b"\xff" for value in indexes))

    def test_too_many_frames_or_pixels_are_refused_while_reading(self) -> None:
        self.assertEqual(len(pictures.read_gif(gif(*[(0, 1)] * pictures.MAX_FRAMES))), 1000)
        with self.assertRaisesRegex(PictureError, "too many frames"):
            pictures.read_gif(gif(*[(0, 1)] * (pictures.MAX_FRAMES + 1)))
        with mock.patch.object(pictures, "MAX_GIF_PIXELS", 12):
            self.assertEqual(len(pictures.read_gif(gif((0, 1), (1, 1), (2, 1)))), 3)
            with self.assertRaisesRegex(PictureError, "together"):
                pictures.read_gif(gif((0, 1), (1, 1), (2, 1), (3, 1)))

    def test_a_picture_too_large_is_refused_before_its_pixels_are_read(self) -> None:
        screen = b"GIF89a" + struct.pack("<HHBBB", 4097, 4096, 0, 0, 0) + b"\x3b"
        with self.assertRaisesRegex(PictureError, "too large"):
            pictures.read_gif(screen)
        frame = b"\x2c" + struct.pack("<HHHHB", 0, 0, 4097, 4096, 0)  # no data after it: the size alone is enough
        with self.assertRaisesRegex(PictureError, "too large"):
            pictures.read_gif(gif((0, 1))[:13] + b"\xff\0\0\0\xff\0\0\0\xff\0\0\0" + frame)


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


class Sounds(unittest.TestCase):
    def test_an_mp3_without_a_tag_needs_a_frame_header_that_could_be_one(self) -> None:
        good = b"\xff\xfb\x90\x64"
        self.assertEqual(pictures.kind_of(good), "mp3")
        self.assertEqual(pictures.kind_of(b"\xff\xe3\x18\xc4"), "mp3", "MPEG 2.5, layer III")
        bad = {
            "no sync": b"\xff\x1b\x90\x64",
            "reserved version": b"\xff\xeb\x90\x64",
            "reserved layer": b"\xff\xf9\x90\x64",
            "bitrate field of all ones": b"\xff\xfb\xf0\x64",
            "free bitrate": b"\xff\xfb\x00\x64",
            "reserved sample rate": b"\xff\xfb\x9c\x64",
            "no more bytes": b"\xff\xfb",
            "all ones": b"\xff\xff\xff\xff",
        }
        for name, data in bad.items():
            with self.subTest(name):
                self.assertIsNone(pictures.kind_of(data))
        self.assertEqual(pictures.kind_of(b"ID3\x04\0\0\0\0\0\0"), "mp3")


class Drawings(unittest.TestCase):
    ROOT = b"<svg xmlns='http://www.w3.org/2000/svg' width='4'/>"

    def test_what_may_come_before_the_svg(self) -> None:
        before = (
            b"",
            b"\xef\xbb\xbf",
            b"<?xml version='1.0' encoding='UTF-8'?>\n",
            b"<!-- made by hand: <svg> -->\n<?xml version='1.0'?><!-- again -->",
            b"<!DOCTYPE svg PUBLIC '-//W3C//DTD SVG 1.1//EN' 'http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd'>",
            b"<!DOCTYPE svg [ <!ENTITY a 'b'> ]>\n",
            b"\xef\xbb\xbf<?xml version='1.0'?>\r\n<!--\xc3\xa8-->\n  ",
        )
        for start in before:
            with self.subTest(start=start):
                self.assertEqual(pictures.kind_of(start + self.ROOT), "svg")

    def test_what_is_not_a_drawing(self) -> None:
        other = {
            "only a comment": b"<!-- <svg> -->",
            "only a declaration": b"<?xml version='1.0'?>",
            "another root": b"<?xml version='1.0'?><html><svg/></html>",
            "a longer name": b"<svgx/>",
            "late": b"<!--" + b"x" * 2100 + b"--><svg/>",
            "not text": b"<svg \xff\xfe xmlns=''/>",
            "a zero in it": b"<svg \0 />",
            "utf-16": "<svg/>".encode("utf-16"),
        }
        for name, data in other.items():
            with self.subTest(name):
                self.assertIsNone(pictures.kind_of(data))

    def test_the_first_two_thousand_bytes_decide_and_a_cut_character_is_no_harm(self) -> None:
        padded = b"<!--" + b"\xc3\xa8" * 900 + b"-->" + self.ROOT
        self.assertLess(len(padded), 2000)
        self.assertEqual(pictures.kind_of(padded + b"\xc3\xa8" * 1500), "svg")
        self.assertIsNone(pictures.kind_of(padded + b"\xff"), "text up to the end of what is looked at")
        edge = padded + b" " * (2003 - len(padded)) + b"\xc3\xa8"  # the character starts at the last byte looked at
        self.assertEqual(pictures.kind_of(edge), "svg")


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

    def test_a_partly_clear_pixel_weighs_its_colour_by_how_much_of_it_there_is(self) -> None:
        picture = Picture(4, 1, b"\xff\0\0\xff" + b"\0\0\xff\x80" + b"\0\xff\0\0" + b"\0\xff\0\x40")
        result = pictures.shrink(picture, 2)
        self.assertEqual((result.width, result.height), (2, 1))
        self.assertEqual(list(result.pixels), [169, 0, 85, 191, 0, 255, 0, 32])

    def test_a_piece_is_cut_out(self) -> None:
        sheet = pictures.read_png(side_by_side(RED, GREEN, BLUE, width=2, height=3))
        self.assertEqual(pictures.crop(sheet, 2, 0, 2, 3), solid(GREEN, 2, 3))
        for outside in ((-1, 0, 1, 1), (5, 0, 2, 1), (0, 3, 1, 1), (0, 0, 0, 1)):
            with self.subTest(outside=outside), self.assertRaises(PictureError):
                pictures.crop(sheet, *outside)


class Marks(unittest.TestCase):
    """The marks drawn over a picture that is almost right: where they go, how thick they are."""

    INK = b"\xff\xb2\x1f\xff"

    def painted(self, marks: "list[dict]", size: int = 21) -> "set[tuple[int, int]]":
        result = pictures.draw_marks(solid(BLUE, size, size), marks)
        return {(x, y) for y in range(size) for x in range(size) if result.pixels[(y * size + x) * 4 :][:4] == self.INK}

    def test_a_line_is_three_pixels_thick(self) -> None:
        horizontal = self.painted([{"type": "line", "x0": 0, "y0": 0.5, "x1": 1, "y1": 0.5}])
        self.assertEqual({y for x, y in horizontal if x == 10}, {9, 10, 11})
        self.assertEqual({x for x, y in horizontal}, set(range(21)))
        vertical = self.painted([{"type": "line", "x0": 0.5, "y0": 0, "x1": 0.5, "y1": 1}])
        self.assertEqual({x for x, y in vertical if y == 10}, {9, 10, 11})

    def test_a_line_goes_from_its_first_point_to_its_second(self) -> None:
        down = self.painted([{"type": "line", "x0": 0, "y0": 0, "x1": 1, "y1": 1}])
        self.assertTrue({(0, 0), (10, 10), (20, 20)} <= down)
        self.assertFalse({(20, 0), (0, 20), (15, 5), (5, 15)} & down)
        up = self.painted([{"type": "line", "x0": 0, "y0": 1, "x1": 1, "y1": 0}])
        self.assertTrue({(0, 20), (10, 10), (20, 0)} <= up)
        self.assertFalse({(0, 0), (20, 20)} & up)

    def test_a_rectangle_is_its_outline_and_the_inside_stays(self) -> None:
        outline = self.painted([{"type": "rectangle", "x0": 0.25, "y0": 0.25, "x1": 0.75, "y1": 0.75}])
        self.assertTrue({(5, 5), (15, 5), (5, 15), (15, 15), (10, 5), (10, 15), (5, 10), (15, 10)} <= outline)
        self.assertFalse({(10, 10), (0, 0), (20, 20), (10, 1), (10, 19)} & outline)
        self.assertEqual({y for x, y in outline if x == 10}, {4, 5, 6, 14, 15, 16})

    def test_nothing_is_drawn_outside_the_picture_and_nothing_else_changes(self) -> None:
        result = pictures.draw_marks(solid(BLUE, 5, 5), [{"type": "rectangle", "x0": 0, "y0": 0, "x1": 1, "y1": 1}])
        self.assertEqual((result.width, result.height, len(result.pixels)), (5, 5, 100))
        self.assertEqual(result.pixels[(2 * 5 + 2) * 4 :][:4], BLUE)


GROWING = "R0lGODdhQABAAIcAAAAAACQkJEhISGxsbJCQkLS0tNjY2Pz8/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACwAAAAAQABAAEAI/wABBCAQQCBBgwUHJjyoEKHDhhAZSlxI8eFEixUjZryoEaPHjiA5itxI8uNIkyVDpjypEqXLljBZylxJ8+VMmzVj5rypEydOAgUAFAAqlOjQoEeLIjXKdKlTpVCTSm0alerUp1erYrXKdatXrWCziu0aluzYr2fLojXLdq1btXDTym0bl+7ct3fr4rVr18ABAQf8AhYc+G/hwYYJK07MGLHjw5AJCxhgYMDkypctU9aMeXPmz55Ddx7NuXTmxY9RR268OjVr1ZJFm5YNmnTt2bZpb4b9urfr362Dx85NHLfx28h1V+YNnLlw388BJy8+/bhy68uhO9+uvbv069XDg/8fn7259+jonYunTh67e+7m46eHvt59/fu7z8OfL3+4/fb4sVfZAAQcQACBBiJ4YIELJsigghA+KKGDFDZooYIBCFCAABlu2CGHGoLoYYgflkjiiSOmKOKKHx4AwAAAuAijjDG+WOOMNtKoY4484ujjjUDSWIABARgwZJFHGkmkkkgumeSTTkbZ5JRMVplkhBVieeGEW2bJpZYYosiimCaqWOaYZpIZ4o4/shlkj2+2CaebQkpppZ1QUpnnnXriuSSYXwbq5aBdFhpmmoiiqeiZjKq5IZ1zRirnpHFWWmefmPKp6Z6c+lkkoISCaqigoxrYaKKnLuqoqo9KaqmrkFJ1GqtQnm5aa6eZ4loZqaL2yuuvpq6a6rDCFtuqrLAmi+yytOZ667PORrtrqMCWaq2oxKJqLKvczuqtsq8yq+u40Noqra/Upnstqdly2+67a4L7LbPzAkmutPeaqym666rL76HubguvtseGa3C9CNuY78Ll5hsQADs="


if __name__ == "__main__":
    unittest.main()


def png_with(chunks: "list[tuple[bytes, bytes]]", picture: Picture = solid(RED, 3, 2)) -> bytes:
    """A PNG of that picture with the given chunks put in after its header, as an encoder that kept the colour information would."""

    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    plain = pictures.write_png(picture)
    header = len(pictures.PNG) + 12 + 13
    return plain[:header] + b"".join(chunk(name, body) for name, body in chunks) + plain[header:]


def names_of(data: bytes) -> "list[bytes]":
    found, at = [], len(pictures.PNG)
    while at < len(data):
        length, name = struct.unpack(">I4s", data[at : at + 8])
        found.append(name)
        at += 12 + length
    return found


PROFILE = b"test profile\0\0" + zlib.compress(b"\1" * 300)
COLOUR = [(b"gAMA", struct.pack(">I", 45455)), (b"cHRM", struct.pack(">8I", 31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000)), (b"sRGB", b"\x00"), (b"iCCP", PROFILE), (b"cICP", bytes((1, 13, 0, 1)))]


class ColourInformation(unittest.TestCase):
    def test_every_kind_of_colour_chunk_of_a_png_is_found_with_its_body(self) -> None:
        self.assertEqual(pictures.colour_chunks(png_with(COLOUR)), COLOUR)

    def test_a_png_with_none_has_none_and_what_is_not_a_png_has_none(self) -> None:
        self.assertEqual(pictures.colour_chunks(png()), [])
        self.assertEqual(pictures.colour_chunks(gif((0, 10))), [])
        self.assertEqual(pictures.colour_chunks(b""), [])

    def test_written_again_the_chunks_come_after_the_header_and_before_the_pixels_and_the_picture_is_the_same(self) -> None:
        picture = solid(GREEN, 5, 4)
        data = pictures.write_png(picture, COLOUR)
        self.assertEqual(names_of(data), [b"IHDR", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"cICP", b"IDAT", b"IEND"])
        self.assertEqual(pictures.read(data), picture)
        self.assertEqual(pictures.colour_chunks(data), COLOUR)
        self.assertEqual(pictures.write_png(picture), pictures.write_png(picture, []))

    def test_a_chunk_that_is_not_about_colour_is_not_kept(self) -> None:
        data = png_with([(b"tEXt", b"Comment\0hello"), (b"gAMA", struct.pack(">I", 1)), (b"pHYs", bytes(9))])
        self.assertEqual(pictures.colour_chunks(data), [(b"gAMA", struct.pack(">I", 1))])

    def test_a_chunk_of_the_wrong_size_is_dropped_with_a_warning(self) -> None:
        said: "list[str]" = []
        data = png_with([(b"gAMA", b"\0\0"), (b"sRGB", b"\x01")])
        self.assertEqual(pictures.colour_chunks(data, said.append), [(b"sRGB", b"\x01")])
        self.assertEqual(len(said), 1)
        self.assertIn("gAMA", said[0])

    def test_a_profile_above_four_megabytes_is_dropped_with_a_warning(self) -> None:
        said: "list[str]" = []
        big = b"p\0\0" + zlib.compress(bytes(4 * 1024 * 1024 + 1))  # small as it is stored, 4 MB and a byte once opened
        self.assertLess(len(big), 100_000)
        data = png_with([(b"iCCP", big), (b"sRGB", b"\0")])
        self.assertEqual(pictures.colour_chunks(data, said.append), [(b"sRGB", b"\0")])
        self.assertIn("iCCP", said[0])
        stored = b"p\0\0" + zlib.compress(bytes(100), 0) + bytes(4 * 1024 * 1024)
        self.assertEqual(pictures.colour_chunks(png_with([(b"iCCP", stored)]), said.append), [])
        self.assertEqual(len(said), 2)

    def test_a_profile_that_is_not_a_profile_is_dropped_and_one_of_exactly_the_limit_stays(self) -> None:
        said: "list[str]" = []
        for body in (b"no name end", b"p\0\1" + zlib.compress(b"x"), b"p\0\0not zlib at all", b"\0\0" + zlib.compress(b"x")):
            self.assertEqual(pictures.colour_chunks(png_with([(b"iCCP", body)]), said.append), [], body)
        self.assertEqual(len(said), 4)
        limit = b"p\0\0" + zlib.compress(bytes(4 * 1024 * 1024))
        self.assertEqual(pictures.colour_chunks(png_with([(b"iCCP", limit)])), [(b"iCCP", limit)])

    def test_the_first_of_a_kind_counts_and_what_comes_after_the_pixels_is_not_colour(self) -> None:
        one, two = struct.pack(">I", 1), struct.pack(">I", 2)
        data = png_with([(b"gAMA", one), (b"gAMA", two)])
        self.assertEqual(pictures.colour_chunks(data), [(b"gAMA", one)])
        late = data[: -12] + struct.pack(">I", 4) + b"gAMA" + two + struct.pack(">I", zlib.crc32(b"gAMA" + two)) + data[-12:]
        self.assertEqual(pictures.colour_chunks(late), [(b"gAMA", one)])

    def test_a_png_that_is_cut_short_gives_what_came_before_the_cut(self) -> None:
        data = png_with(COLOUR)
        cut = data[: data.index(b"iCCP") + 6]
        self.assertEqual(pictures.colour_chunks(cut), COLOUR[:3])
