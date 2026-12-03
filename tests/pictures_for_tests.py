"""Small pictures and sounds made on the spot, for the tests."""

import io
import math
import struct
import wave

from keepcool import pictures
from keepcool.pictures import Picture

RED, GREEN, BLUE, CLEAR = b"\xff\0\0\xff", b"\0\xff\0\xff", b"\0\0\xff\xff", b"\0\0\0\0"


def solid(colour: bytes = RED, width: int = 4, height: int = 4) -> Picture:
    return Picture(width, height, colour * (width * height))


def png(colour: bytes = RED, width: int = 4, height: int = 4) -> bytes:
    return pictures.write_png(solid(colour, width, height))


def side_by_side(*colours: bytes, width: int = 4, height: int = 4) -> bytes:
    """A PNG with one square per colour, from left to right."""
    row = b"".join(colour * width for colour in colours)
    return pictures.write_png(Picture(width * len(colours), height, row * height))


def gif(*frames: "tuple[int, int]", width: int = 2, height: int = 2) -> bytes:
    """A GIF of plain frames: the colour (0 red, 1 green, 2 blue, 3 black) and the hundredths of a second of each."""
    out = b"GIF89a" + struct.pack("<HHBBB", width, height, 0x81, 0, 0) + b"\xff\0\0\0\xff\0\0\0\xff\0\0\0"
    for colour, wait in frames:
        out += b"\x21\xf9\x04\x00" + struct.pack("<HBB", wait, 0, 0)
        out += b"\x2c" + struct.pack("<HHHHB", 0, 0, width, height, 0) + b"\x02"
        # One clear code before every pixel keeps every code three bits wide, so no table is needed here.
        held, bits, packed = 0, 0, bytearray()
        for code in [code for _ in range(width * height) for code in (4, colour)] + [5]:
            held |= code << bits
            bits += 3
            while bits >= 8:
                packed.append(held & 255)
                held >>= 8
                bits -= 8
        packed.append(held & 255)
        out += bytes([len(packed)]) + bytes(packed) + b"\0"
    return out + b"\x3b"


def tone(seconds: float, rate: int = 22050) -> bytes:
    """A sound that can be heard, and that gets softer."""
    count = round(seconds * rate)
    samples = (round(12000 * (1 - i / count) * math.sin(2 * math.pi * 330 * i / rate)) for i in range(count))
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        sound.writeframes(b"".join(struct.pack("<h", sample) for sample in samples))
    return out.getvalue()


def wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(1)
        sound.setframerate(8000)
        sound.writeframes(b"\x80" * 80)
    return out.getvalue()
