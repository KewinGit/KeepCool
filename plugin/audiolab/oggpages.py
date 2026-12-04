"""Ogg pages: giving a file written by libsndfile a stream serial number that comes from its content, so that the same sound is the same bytes.

An Ogg file is a run of pages. Every page carries the serial number of the logical stream it belongs to, and a CRC of the whole page. libsndfile
picks the serial number of the streams it writes at random, so two encodings of the same samples differ in those four bytes of each page (and so in
every CRC) and nowhere else. rewrite_serials() puts a serial number of the caller's choosing in every page and works the CRC of each page out again,
so the sound is untouched and the bytes are a function of the caller's choice.

What it guarantees:

- Only the serial number and the CRC of a page are changed: the granule positions, the sequence numbers, the segment tables and the packets are
  copied as they are, and a page that is not whole, or does not start with "OggS", is refused (ValueError) and not guessed at.
- The CRC is the one of the Ogg specification: CRC-32 with the polynomial 0x04C11DB7, no reflection of bits, a start value of 0, nothing XORed at the
  end, worked out over the whole page with its CRC field set to zero. A reader that checks it (libogg does) reads the result back.
- A file of more than one logical stream (chained) keeps its streams apart: the n-th serial number met gets the n-th number after the one given.
"""

from __future__ import annotations

import hashlib
import struct

_POLYNOMIAL = 0x04C11DB7
_HEADER = 27  # the fixed part of a page: up to and including the number of segments


def _table() -> "list[int]":
    table = []
    for byte in range(256):
        value = byte << 24
        for _ in range(8):
            value = ((value << 1) ^ _POLYNOMIAL) & 0xFFFFFFFF if value & 0x80000000 else (value << 1) & 0xFFFFFFFF
        table.append(value)
    return table


_TABLE = _table()


def crc(data: "bytes | bytearray") -> int:
    """The Ogg CRC of the bytes (the CRC field of a page must be zero in them)."""
    value = 0
    table = _TABLE
    for byte in data:
        value = ((value << 8) & 0xFFFFFFFF) ^ table[(value >> 24) ^ byte]
    return value


def serial_from(*parts: bytes) -> int:
    """A serial number worked out from the bytes given: the first four bytes of their SHA-256, each part with its length in front so that the
    boundaries between the parts count."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(struct.pack("<Q", len(part)))
        digest.update(part)
    return struct.unpack("<I", digest.digest()[:4])[0]


def rewrite_serials(data: bytes, serial: int) -> bytes:
    """The Ogg file with the serial number of its pages changed to serial (and, for the later streams of a chained file, serial + 1, + 2 ...) and the CRC of every page worked out again."""
    out = bytearray(data)
    streams: "dict[int, int]" = {}
    at = 0
    while at < len(out):
        if len(out) - at < _HEADER or out[at : at + 4] != b"OggS" or out[at + 4] != 0:
            raise ValueError(f"not an Ogg page at byte {at}")
        segments = out[at + 26]
        end = at + _HEADER + segments + sum(out[at + _HEADER : at + _HEADER + segments])
        if end > len(out):
            raise ValueError(f"the Ogg page at byte {at} is cut short")
        old = struct.unpack_from("<I", out, at + 14)[0]
        new = (serial + streams.setdefault(old, len(streams))) & 0xFFFFFFFF
        struct.pack_into("<I", out, at + 14, new)
        struct.pack_into("<I", out, at + 22, 0)
        struct.pack_into("<I", out, at + 22, crc(out[at:end]))
        at = end
    if not out:
        raise ValueError("there is no Ogg page in it")
    return bytes(out)
