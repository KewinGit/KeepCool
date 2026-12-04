"""Reading and shrinking pictures with the standard library alone.

KeepCool needs three things from a picture: the frames of a GIF or of a sprite sheet, so that the
page can show them one by one; a small copy of a rejected picture, to keep in git; and to know
that a file is what its name says. PNG and GIF are read in full, JPEG and WebP are only recognised:
the page shows them, but no small copy is made of them here.

It is slow next to an imaging library (about a second for a megapixel) and it is meant for a few
dozen pictures, after the person has already answered.
"""

from __future__ import annotations

import codecs
import re
import struct
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass

PNG = b"\x89PNG\r\n\x1a\n"

#: The chunks of a PNG that say what its colours mean, and the size each has (None: any size, see _profile_problem()). A picture that is written again keeps them.
COLOUR_CHUNKS = {b"gAMA": 4, b"cHRM": 32, b"sRGB": 1, b"iCCP": None, b"cICP": 4}

#: The most an ICC profile may be, stored and opened: more is dropped, because every program that shows the picture would open it.
MAX_PROFILE_BYTES = 4 * 1024 * 1024

#: A picture larger than this is refused instead of filling the memory.
MAX_PIXELS = 16 * 1024 * 1024

#: The most frames a GIF may have, and the most pixels all its frames may have together (each frame is kept whole).
MAX_FRAMES = 1000
MAX_GIF_PIXELS = 64 * 1024 * 1024

#: The most pieces a sprite sheet may be cut into.
MAX_PIECES = 1000

#: How far into a drawing its svg element may start: the part of the file that is looked at.
_SVG_LOOK = 2000
_BEFORE_SVG = re.compile(rb"\s*(?:<\?.*?\?>|<!--.*?-->|<!DOCTYPE\b[^\[>]*(?:\[.*?\])?\s*>)", re.DOTALL | re.IGNORECASE)

#: A GIF frame that asks for less than 20 ms is shown for 100 by every browser, and judged like that.
_FASTEST_MS = 20
_DEFAULT_MS = 100


class PictureError(ValueError):
    """A picture cannot be read."""


@dataclass(frozen=True)
class Picture:
    """Pixels as RGBA, four bytes each, row after row from the top."""

    width: int
    height: int
    pixels: bytes


def kind_of(start: bytes) -> "str | None":
    """What a file is, from its first bytes: png, gif, jpeg, webp, svg, wav, flac, ogg (Vorbis, Opus), mp3, or None.

    Sixteen bytes tell everything but a drawing, which needs a look at the first 2100 or so."""
    if start.startswith(PNG):
        return "png"
    if start[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if start.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if start[:4] == b"RIFF" and start[8:12] == b"WEBP":
        return "webp"
    if start[:4] == b"RIFF" and start[8:12] == b"WAVE":
        return "wav"
    if start.startswith(b"fLaC"):
        return "flac"
    if start.startswith(b"OggS"):
        return "ogg"
    if start.startswith(b"ID3") or _mp3_frame(start):
        return "mp3"
    if _is_svg(start):
        return "svg"
    return None


def _mp3_frame(start: bytes) -> bool:
    """Whether the bytes begin like the header of an MP3 frame: sync bits, and version, layer, bitrate and sample rate that exist."""
    if len(start) < 3 or start[0] != 0xFF or start[1] & 0xE0 != 0xE0:
        return False
    version, layer, bitrate, rate = start[1] >> 3 & 3, start[1] >> 1 & 3, start[2] >> 4, start[2] >> 2 & 3
    return version != 1 and layer != 0 and bitrate not in (0, 15) and rate != 3  # bitrate 0 is "free", which players do not take


def _is_svg(start: bytes) -> bool:
    """UTF-8 text whose svg element starts in the first 2000 bytes, after what an XML file may begin with."""
    body = start.removeprefix(b"\xef\xbb\xbf")[: _SVG_LOOK + 4]
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(body)  # a character cut at the end is not an error
    except UnicodeDecodeError:
        return False
    if "\0" in text:
        return False
    at = 0
    while True:
        found = _BEFORE_SVG.match(body, at)
        if not found:
            break
        at = found.end()
    at += len(body[at:]) - len(body[at:].lstrip())
    return at < _SVG_LOOK and body.startswith(b"<svg", at) and body[at + 4 : at + 5] in (b" ", b"\t", b"\r", b"\n", b"/", b">")


def read(data: bytes) -> Picture:
    """A PNG, or the first frame of a GIF."""
    kind = kind_of(data[:16])
    if kind == "png":
        return read_png(data)
    if kind == "gif":
        return read_gif(data)[0][0]
    raise PictureError("only PNG and GIF pictures can be read here")


# PNG


def read_png(data: bytes) -> Picture:
    """A PNG of any colour type and depth, interlaced or not, as RGBA."""
    if not data.startswith(PNG):
        raise PictureError("not a PNG file")
    header, palette, transparent, packed = b"", b"", b"", []
    at = len(PNG)
    while at + 8 <= len(data):
        length, name = struct.unpack(">I4s", data[at : at + 8])
        body = data[at + 8 : at + 8 + length]
        if len(body) < length:
            raise PictureError("the PNG file is cut short")
        at += 12 + length
        if name == b"IHDR":
            header = body
        elif name == b"PLTE":
            palette = body
        elif name == b"tRNS":
            transparent = body
        elif name == b"IDAT":
            packed.append(body)
        elif name == b"IEND":
            break
    if len(header) != 13:
        raise PictureError("the PNG file has no header")
    width, height, depth, colour, _, _, interlaced = struct.unpack(">IIBBBBB", header)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(colour)
    if channels is None or depth not in (1, 2, 4, 8, 16) or (depth < 8 and colour not in (0, 3)) or (depth == 16 and colour == 3):
        raise PictureError(f"the PNG file has colour type {colour} with depth {depth}, which does not exist")
    _check_size(width, height)
    bits = channels * depth
    passes = _ADAM7 if interlaced else ((0, 0, 1, 1),)
    sizes = []
    for x, y, dx, dy in passes:
        columns, rows = (width - x + dx - 1) // dx, (height - y + dy - 1) // dy
        if columns > 0 and rows > 0:
            sizes.append((x, y, dx, dy, columns, rows))
    expected = sum((1 + (columns * bits + 7) // 8) * rows for _, _, _, _, columns, rows in sizes)
    unpack = zlib.decompressobj()
    try:
        raw = unpack.decompress(b"".join(packed), expected)
    except zlib.error as error:
        raise PictureError(f"the PNG file is damaged ({error})") from None
    if len(raw) < expected:
        raise PictureError("the PNG file is cut short")
    to_rgba = _row_reader(colour, depth, palette, transparent)
    pixels = bytearray(width * height * 4)
    at = 0
    for x, y, dx, dy, columns, rows in sizes:
        stride, step = (columns * bits + 7) // 8, max(1, bits // 8)
        above = bytes(stride)
        for row in range(rows):
            line = _unfilter(raw[at], raw[at + 1 : at + 1 + stride], above, step)
            at += 1 + stride
            above = line
            rgba = to_rgba(line, columns)
            start = ((y + row * dy) * width + x) * 4
            if dx == 1:
                pixels[start : start + columns * 4] = rgba
            else:
                for column in range(columns):
                    place = start + column * dx * 4
                    pixels[place : place + 4] = rgba[column * 4 : column * 4 + 4]
    return Picture(width, height, bytes(pixels))


#: The seven passes of an interlaced PNG: first column, first row, columns apart, rows apart.
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _unfilter(method: int, line: bytes, above: bytes, step: int) -> bytes:
    """Undoes the difference a PNG row is stored with, against the pixel on the left, above, or both."""
    if method == 0:
        return line
    if method == 2:
        return bytes([(value + up) & 255 for value, up in zip(line, above)])
    out = bytearray(line)
    if method == 1:
        for i in range(step, len(out)):
            out[i] = (out[i] + out[i - step]) & 255
    elif method == 3:
        for i in range(len(out)):
            left = out[i - step] if i >= step else 0
            out[i] = (out[i] + (left + above[i]) // 2) & 255
    elif method == 4:
        for i in range(min(step, len(out))):
            out[i] = (out[i] + above[i]) & 255
        for i in range(step, len(out)):
            left, up, corner = out[i - step], above[i], above[i - step]
            guess = left + up - corner
            by_left, by_up, by_corner = abs(guess - left), abs(guess - up), abs(guess - corner)
            nearest = left if by_left <= by_up and by_left <= by_corner else up if by_up <= by_corner else corner
            out[i] = (out[i] + nearest) & 255
    else:
        raise PictureError(f"the PNG file uses row filter {method}, which does not exist")
    return bytes(out)


def _row_reader(colour: int, depth: int, palette: bytes, transparent: bytes):  # noqa: ANN202
    """The function that turns a row of this kind of PNG into RGBA."""

    def samples(line: bytes, count: int) -> "list[int] | bytes":
        if depth == 8:
            return line
        if depth == 16:
            return [int.from_bytes(line[i : i + 2], "big") for i in range(0, len(line), 2)]
        mask = (1 << depth) - 1
        return [(line[i * depth // 8] >> (8 - depth - i * depth % 8)) & mask for i in range(count)]

    top = (1 << depth) - 1
    if colour == 3:
        colours = [palette[i : i + 3] + bytes([transparent[i // 3] if i // 3 < len(transparent) else 255]) for i in range(0, len(palette) - 2, 3)]
        if not colours:
            raise PictureError("the PNG file has no palette")

        def indexed(line: bytes, count: int) -> bytes:
            try:
                return b"".join([colours[index] for index in samples(line, count)[:count]])
            except IndexError:
                raise PictureError("the PNG file uses a colour that is not in its palette") from None

        return indexed
    if colour == 6 and depth == 8:
        return lambda line, count: line
    clear: "tuple[int, ...] | None" = None
    if transparent and colour in (0, 2):
        needed = 2 if colour == 0 else 6
        if len(transparent) >= needed:
            clear = struct.unpack(f">{needed // 2}H", transparent[:needed])

    def eight(value: int) -> int:
        return value if depth == 8 else value >> 8 if depth == 16 else value * 255 // top

    def direct(line: bytes, count: int) -> bytes:
        values = samples(line, count)
        out = bytearray()
        if colour == 0:
            for grey in values[:count]:
                level = eight(grey)
                out += bytes((level, level, level, 0 if clear == (grey,) else 255))
        elif colour == 2:
            for i in range(0, count * 3, 3):
                red, green, blue = values[i], values[i + 1], values[i + 2]
                out += bytes((eight(red), eight(green), eight(blue), 0 if clear == (red, green, blue) else 255))
        elif colour == 4:
            for i in range(0, count * 2, 2):
                level = eight(values[i])
                out += bytes((level, level, level, eight(values[i + 1])))
        else:
            out += bytes([eight(value) for value in values[: count * 4]])
        return bytes(out)

    return direct


def write_png(picture: Picture, colour: "Iterable[tuple[bytes, bytes]]" = ()) -> bytes:
    """The picture as the bytes of a PNG file, with the colour chunks (what colour_chunks() gives) between its header and its pixels."""
    stride = picture.width * 4
    raw = b"".join(b"\0" + picture.pixels[row * stride : (row + 1) * stride] for row in range(picture.height))

    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    header = struct.pack(">IIBBBBB", picture.width, picture.height, 8, 6, 0, 0, 0)
    return PNG + chunk(b"IHDR", header) + b"".join(chunk(name, body) for name, body in colour if name in COLOUR_CHUNKS) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def colour_chunks(data: bytes, warn: "Callable[[str], None] | None" = None) -> "list[tuple[bytes, bytes]]":
    """The chunks of a PNG that say what its colours mean (gAMA, cHRM, sRGB, iCCP, cICP), as (name, body), in the order they have there.

    A file that is not a PNG has none. Only the chunks before the pixels count, the first of each kind. A chunk that cannot be right is left out
    and warn, if given, says so: one of a size that its kind does not have, and a profile (iCCP) that has no name, is not zlib, is more than
    MAX_PROFILE_BYTES stored or opened, or is cut short. The chunks are not trusted to be what they say beyond that; they are only carried over.
    """
    if not data.startswith(PNG):
        return []
    found: "list[tuple[bytes, bytes]]" = []
    at = len(PNG)
    while at + 8 <= len(data):
        length, name = struct.unpack(">I4s", data[at : at + 8])
        body = data[at + 8 : at + 8 + length]
        if len(body) < length or name in (b"IDAT", b"IEND"):
            break
        at += 12 + length
        if name not in COLOUR_CHUNKS or any(name == kept for kept, _ in found):
            continue
        problem = _profile_problem(body) if name == b"iCCP" else None if len(body) == COLOUR_CHUNKS[name] else f"it has {len(body)} bytes and a {name.decode()} chunk has {COLOUR_CHUNKS[name]}"
        if problem:
            if warn:
                warn(f"the {name.decode()} chunk of the picture, which says what its colours mean, was not kept: {problem}")
            continue
        found.append((name, body))
    return found


def _profile_problem(body: bytes) -> "str | None":
    """Why the body of an iCCP chunk is not kept, in words; None if it is."""
    if len(body) > MAX_PROFILE_BYTES:
        return f"the profile is more than {MAX_PROFILE_BYTES // (1024 * 1024)} MB"
    end = body.find(b"\0", 0, 80)
    if end < 1 or body[end + 1 : end + 2] != b"\0":
        return "it has no name for the profile, or a way of packing it that does not exist"
    unpack = zlib.decompressobj()
    try:
        opened = unpack.decompress(body[end + 2 :], MAX_PROFILE_BYTES + 1)
    except zlib.error:
        return "the profile is damaged"
    if len(opened) > MAX_PROFILE_BYTES or unpack.unconsumed_tail:
        return f"the profile is more than {MAX_PROFILE_BYTES // (1024 * 1024)} MB once opened"
    return None if unpack.eof else "the profile is cut short"


# GIF


def read_gif(data: bytes) -> "list[tuple[Picture, int]]":
    """The frames of a GIF, whole as they appear on screen, each with the milliseconds it stays."""
    try:
        return _read_gif(data)
    except (IndexError, struct.error):
        raise PictureError("the GIF file is cut short") from None


def _read_gif(data: bytes) -> "list[tuple[Picture, int]]":
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise PictureError("not a GIF file")
    width, height, flags = struct.unpack("<HHB", data[6:11])
    _check_size(width, height)
    at = 13
    shared: "list[bytes]" = []
    if flags & 0x80:
        count = 2 << (flags & 7)
        shared = _gif_colours(data, at, count)
        at += count * 3
    canvas = bytearray(width * height * 4)
    frames: "list[tuple[Picture, int]]" = []
    wait, clear, disposal, promised = 0, -1, 0, False
    while True:
        if at >= len(data) and frames and not promised:  # a file that lacks only its end byte
            break
        block = data[at]
        at += 1
        if block == 0x3B:  # the end
            break
        if block == 0:  # stray padding between blocks
            continue
        if block == 0x21:  # an extension: only the one about the next frame matters
            label = data[at]
            at += 1
            if label == 0xF9 and data[at] >= 4:
                packed, wait, index = struct.unpack("<BHB", data[at + 1 : at + 5])
                disposal, clear, promised = (packed >> 2) & 7, index if packed & 1 else -1, True
            while data[at]:
                at += 1 + data[at]
            at += 1
            continue
        if block != 0x2C:
            raise PictureError("the GIF file is damaged")
        left, top, columns, rows, local = struct.unpack("<HHHHB", data[at : at + 9])
        at += 9
        _check_size(columns, rows)
        if len(frames) >= MAX_FRAMES:
            raise PictureError("the GIF file has too many frames")
        if (len(frames) + 1) * width * height > MAX_GIF_PIXELS:
            raise PictureError("the frames of the GIF file together are too large")
        colours = shared
        if local & 0x80:
            count = 2 << (local & 7)
            colours = _gif_colours(data, at, count)
            at += count * 3
        smallest = data[at]
        at += 1
        pieces = []
        while data[at]:
            pieces.append(data[at + 1 : at + 1 + data[at]])
            at += 1 + data[at]
        at += 1
        indexes = _unlzw(b"".join(pieces), smallest, columns * rows)
        before = bytes(canvas) if disposal == 3 else b""
        order = range(rows)
        if local & 0x40:  # interlaced rows
            order = [*range(0, rows, 8), *range(4, rows, 8), *range(2, rows, 4), *range(1, rows, 2)]
        for position, row in enumerate(order):
            y = top + row
            if y >= height:
                continue
            for column in range(min(columns, width - left)):
                index = indexes[position * columns + column]
                if index == clear:
                    continue
                if index >= len(colours):
                    raise PictureError("the GIF file uses a colour that is not in its palette")
                place = (y * width + left + column) * 4
                canvas[place : place + 4] = colours[index]
        milliseconds = wait * 10
        frames.append((Picture(width, height, bytes(canvas)), milliseconds if milliseconds >= _FASTEST_MS else _DEFAULT_MS))
        if disposal == 2:
            for y in range(top, min(top + rows, height)):
                place, span = (y * width + left) * 4, max(0, min(columns, width - left)) * 4
                canvas[place : place + span] = bytes(span)
        elif disposal == 3:
            canvas = bytearray(before)
        wait, clear, disposal, promised = 0, -1, 0, False
    if not frames:
        raise PictureError("the GIF file has no frames")
    return frames


def _gif_colours(data: bytes, at: int, count: int) -> "list[bytes]":
    return [data[at + i * 3 : at + i * 3 + 3] + b"\xff" for i in range(count)]


def _unlzw(data: bytes, smallest: int, expected: int) -> bytes:
    """Undoes the compression of a GIF frame: exactly the expected number of colour indexes."""
    if not 2 <= smallest <= 8:
        raise PictureError("the GIF file is damaged")
    clear, stop = 1 << smallest, (1 << smallest) + 1
    start = [bytes([i]) for i in range(clear)] + [b"", b""]
    table, size, previous = list(start), smallest + 1, b""
    out = bytearray()
    held, bits, at = 0, 0, 0
    while len(out) < expected:
        while bits < size:
            if at >= len(data):
                raise PictureError("the GIF file is cut short")
            held |= data[at] << bits
            bits += 8
            at += 1
        code = held & ((1 << size) - 1)
        held >>= size
        bits -= size
        if code == clear:
            table, size, previous = list(start), smallest + 1, b""
            continue
        if code == stop:
            break
        if code < len(table):
            entry = table[code]
        elif code == len(table) and previous:
            entry = previous + previous[:1]
        else:
            raise PictureError("the GIF file is damaged")
        out += entry
        if previous and len(table) < 4096:
            table.append(previous + entry[:1])
            if len(table) == 1 << size and size < 12:
                size += 1
        previous = entry
    if len(out) < expected:
        raise PictureError("the GIF file is cut short")
    return bytes(out[:expected])


# What is done with a picture


def crop(picture: Picture, left: int, top: int, width: int, height: int) -> Picture:
    """A rectangle of the picture, which must lie inside it."""
    if left < 0 or top < 0 or width < 1 or height < 1 or left + width > picture.width or top + height > picture.height:
        raise PictureError("the rectangle to cut is not inside the picture")
    rows = []
    for row in range(top, top + height):
        start = (row * picture.width + left) * 4
        rows.append(picture.pixels[start : start + width * 4])
    return Picture(width, height, b"".join(rows))


def enlarge(picture: Picture, times: int) -> Picture:
    """The picture with every pixel made into a square of that many."""
    rows = []
    for row in range(picture.height):
        line = picture.pixels[row * picture.width * 4 : (row + 1) * picture.width * 4]
        rows.append(b"".join(line[i : i + 4] * times for i in range(0, len(line), 4)) * times)
    return Picture(picture.width * times, picture.height * times, b"".join(rows))


def draw_marks(picture: Picture, marks: "list[dict]", colour: bytes = b"\xff\xb2\x1f\xff", thickness: int = 3) -> Picture:
    """The picture with rectangles and lines over it. Their places go from 0 to 1 across the picture."""
    pixels = bytearray(picture.pixels)

    def dot(x: float, y: float) -> None:
        for row in range(round(y) - thickness // 2, round(y) - thickness // 2 + thickness):
            for column in range(round(x) - thickness // 2, round(x) - thickness // 2 + thickness):
                if 0 <= row < picture.height and 0 <= column < picture.width:
                    place = (row * picture.width + column) * 4
                    pixels[place : place + 4] = colour

    def line(x0: float, y0: float, x1: float, y1: float) -> None:
        steps = max(1, round(max(abs(x1 - x0), abs(y1 - y0))))
        for step in range(steps + 1):
            dot(x0 + (x1 - x0) * step / steps, y0 + (y1 - y0) * step / steps)

    for mark in marks:
        x0, x1 = mark["x0"] * (picture.width - 1), mark["x1"] * (picture.width - 1)
        y0, y1 = mark["y0"] * (picture.height - 1), mark["y1"] * (picture.height - 1)
        if mark["type"] == "rectangle":
            for side in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)):
                line(*side)
        else:
            line(x0, y0, x1, y1)
    return Picture(picture.width, picture.height, bytes(pixels))


def shrink(picture: Picture, side: int) -> Picture:
    """The picture made to fit a square of that side, never enlarged. Clear pixels do not tint their neighbours."""
    longest = max(picture.width, picture.height)
    if longest <= side:
        return picture
    width, height = max(1, picture.width * side // longest), max(1, picture.height * side // longest)
    across = [_spots(x, width, picture.width) for x in range(width)]
    down = [_spots(y, height, picture.height) for y in range(height)]
    pixels, out = picture.pixels, bytearray()
    for rows in down:
        starts = [row * picture.width * 4 for row in rows]
        for columns in across:
            red = green = blue = alpha = 0
            for start in starts:
                for column in columns:
                    place = start + column * 4
                    weight = pixels[place + 3]
                    if weight:
                        red += pixels[place] * weight
                        green += pixels[place + 1] * weight
                        blue += pixels[place + 2] * weight
                        alpha += weight
            if alpha:
                out += bytes((red // alpha, green // alpha, blue // alpha, alpha // (len(starts) * len(columns))))
            else:
                out += b"\0\0\0\0"
    return Picture(width, height, bytes(out))


def _spots(index: int, count: int, full: int) -> "list[int]":
    """The columns (or rows) of the full picture that one column of the small one is made from: four at most."""
    first, last = index * full // count, max(index * full // count + 1, (index + 1) * full // count)
    if last - first <= 4:
        return list(range(first, last))
    return [first + (2 * i + 1) * (last - first) // 8 for i in range(4)]


def _check_size(width: int, height: int) -> None:
    if not width or not height:
        raise PictureError("the picture has no pixels")
    if width * height > MAX_PIXELS:
        raise PictureError(f"the picture is too large ({width} by {height} pixels)")
