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


def flac(seconds: int = 1, rate: int = 44100) -> bytes:
    """The start of a FLAC file as the encoder writes it: the marker and the STREAMINFO block. The frames that follow are not real audio,
    which no code of KeepCool decodes (it looks at the first bytes only); the header is there so that a reader of it would believe it."""
    info = struct.pack(">HH", 4096, 4096) + b"\0\0\0" + b"\0\0\0"  # block sizes, and frame sizes unknown
    packed = (rate << 44) | (1 << 41) | (15 << 36) | (seconds * rate)  # rate (20 bits), channels - 1 (3), bits per sample - 1 (5), samples (36)
    return b"fLaC" + b"\x80\x00\x00\x22" + info + packed.to_bytes(8, "big") + bytes(16) + b"\xff\xf8" + bytes(32)


def opus() -> bytes:
    """The start of an Opus file: an Ogg page that holds the OpusHead packet."""
    head = b"OpusHead" + bytes([1, 2]) + struct.pack("<HIhB", 312, 48000, 0, 0)
    page = b"OggS" + bytes([0, 2]) + bytes(8) + struct.pack("<III", 1, 0, 0) + bytes([1, len(head)])
    return page + head
