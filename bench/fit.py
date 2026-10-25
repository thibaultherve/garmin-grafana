"""Rewrite a FIT file in place, field by field, so a real outing can enter a public repository.

The file is walked at the byte level and every value keeps its size and position: only the values
change. That keeps everything the fetcher reads, undocumented fields included, and only what is
asked moves:

- every date (`date_time` and `local_date_time` fields) shifts by a whole number of days, which
  also keeps compressed timestamp headers consistent (a day is a multiple of 32 s);
- every position (`semicircles` fields) moves: latitudes are mirrored to the other hemisphere and
  longitudes shift by a fixed offset, the two moves that keep every distance along the trace
  exactly, so the map-matching and the grade come out the same;
- every heart rate (`bpm` fields, and a heart-rate workout target) shifts by a few beats;
- serial numbers, strings, the user profile and every field the profile does not know are
  blanked, except the ones listed in `KEEP_UNKNOWN`.

The file CRC is recomputed. A header CRC is left alone, because the header does not change.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Callable

from fitparse import profile

#: Undocumented fields the fetcher reads, kept as they are: `record.unknown_140` is the
#: grade-adjusted speed.
KEEP_UNKNOWN = {(20, 140)}

#: Messages whose content is personal and that the fetcher never reads.
BLANK_MESSAGES = {3}  # user_profile

#: `workout_step` custom target bounds, in bpm + 100 when the target is a heart rate.
WKT_TARGET_TYPE = (27, 3)
WKT_TARGET_BOUNDS = {(27, 5), (27, 6)}
WKT_TARGET_HEART_RATE = 1

FMT = {
    0x00: "B", 0x01: "b", 0x02: "B", 0x83: "h", 0x84: "H", 0x85: "i", 0x86: "I",
    0x88: "f", 0x89: "d", 0x0A: "B", 0x8B: "H", 0x8C: "I", 0x8E: "q", 0x8F: "Q", 0x90: "Q",
}
INVALID = {
    0x00: 0xFF, 0x01: 0x7F, 0x02: 0xFF, 0x83: 0x7FFF, 0x84: 0xFFFF, 0x85: 0x7FFFFFFF,
    0x86: 0xFFFFFFFF, 0x0A: 0x00, 0x8B: 0x0000, 0x8C: 0x00000000, 0x8E: 0x7FFFFFFFFFFFFFFF,
    0x8F: 0xFFFFFFFFFFFFFFFF, 0x90: 0,
}

CRC_TABLE = (
    0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
    0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
)


def crc16(data: bytes, crc: int = 0) -> int:
    for byte in data:
        tmp = CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ CRC_TABLE[byte & 0xF]
        tmp = CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ CRC_TABLE[(byte >> 4) & 0xF]
    return crc


@dataclass(frozen=True)
class Shift:
    """⚠️ **Secret.** Anyone who knows it can undo the anonymisation, so it lives with the private
    recording, never in this repository."""

    days: int
    lon_deg: float
    bpm: int

    @property
    def seconds(self) -> int:
        return self.days * 86400

    @property
    def lon_semi(self) -> int:
        return round(self.lon_deg * 2**31 / 180)


@dataclass
class _Definition:
    global_num: int
    endian: str
    fields: list[tuple[int, int, int]] = field(default_factory=list)  # (num, size, base type)
    dev_size: int = 0


def _kind(global_num: int, num: int) -> str | None:
    """What a field holds, as far as anonymisation cares."""
    if global_num in BLANK_MESSAGES:
        return "blank"
    if (global_num, num) in WKT_TARGET_BOUNDS:
        return "wkt_bound"
    message = profile.MESSAGE_TYPES.get(global_num)
    known = message.fields.get(num) if message else None
    if known is None:
        if num == 253:
            return "time"
        return None if (global_num, num) in KEEP_UNKNOWN else "blank"
    type_name = getattr(known.type, "name", "")
    if known.name == "serial_number":
        return "blank"
    if type_name in ("date_time", "local_date_time"):
        return "time"
    if type_name == "string":
        return "blank"
    if known.units == "semicircles":
        return "lat" if "lat" in known.name else "lon"
    if known.units == "bpm" or "heart_rate" in known.name:
        return "bpm"
    return None


Visitor = Callable[[bytearray, "_Definition", dict[int, tuple[int, int, int]]], None]


def anonymise_fit(data: bytes, shift: Shift) -> bytes:
    return _walk(data, lambda out, definition, spans: _anonymise(out, definition, spans, shift))


def blank_field(data: bytes, global_num: int, field_num: int) -> bytes:
    """The same file with one field emptied in every message of a type: a broken file, on purpose."""
    def visit(out: bytearray, definition: _Definition, spans: dict[int, tuple[int, int, int]]) -> None:
        if definition.global_num == global_num and field_num in spans:
            start, size, base = spans[field_num]
            _blank(out, start, size, base, definition.endian)
    return _walk(data, visit)


def _walk(data: bytes, visit: Visitor) -> bytes:
    """Hand every data message to `visit`, with where each of its fields sits, then fix the CRC."""
    out = bytearray(data)
    header_size = out[0]
    data_size = struct.unpack_from("<I", out, 4)[0]
    end = header_size + data_size
    definitions: dict[int, _Definition] = {}
    pos = header_size
    while pos < end:
        header = out[pos]
        pos += 1
        if header & 0x80:  # compressed timestamp header: a data message, local type in bits 5-6
            pos = _data_message(out, pos, definitions[(header >> 5) & 0x3], visit)
            continue
        local = header & 0x0F
        if header & 0x40:  # definition message
            endian = ">" if out[pos + 1] else "<"
            definition = _Definition(struct.unpack_from(endian + "H", out, pos + 2)[0], endian)
            count = out[pos + 4]
            pos += 5
            for _ in range(count):
                definition.fields.append((out[pos], out[pos + 1], out[pos + 2]))
                pos += 3
            if header & 0x20:
                dev_count = out[pos]
                pos += 1
                for _ in range(dev_count):
                    definition.dev_size += out[pos + 1]
                    pos += 3
            definitions[local] = definition
        else:
            pos = _data_message(out, pos, definitions[local], visit)
    struct.pack_into("<H", out, end, crc16(bytes(out[:end])))
    return bytes(out)


def _data_message(out: bytearray, pos: int, definition: _Definition, visit: Visitor) -> int:
    spans: dict[int, tuple[int, int, int]] = {}
    cursor = pos
    for num, size, base in definition.fields:
        spans[num] = (cursor, size, base)
        cursor += size
    visit(out, definition, spans)
    return cursor + definition.dev_size


def _anonymise(out: bytearray, definition: _Definition, spans: dict[int, tuple[int, int, int]], shift: Shift) -> None:
    endian = definition.endian
    target_type = None
    if definition.global_num == WKT_TARGET_TYPE[0] and WKT_TARGET_TYPE[1] in spans:
        target_type = out[spans[WKT_TARGET_TYPE[1]][0]]
    for num, (start, size, base) in spans.items():
        kind = _kind(definition.global_num, num)
        if kind is None:
            continue
        if kind == "blank":
            _blank(out, start, size, base, endian)
            continue
        fmt = FMT.get(base)
        if fmt is None or struct.calcsize(fmt) != size:
            continue  # an array or an unexpected size: leave it
        value = struct.unpack_from(endian + fmt, out, start)[0]
        if value == INVALID.get(base):
            continue
        if kind == "time":
            # Below 0x10000000 a FIT date is relative (seconds since device power-on): leave it.
            value = value + shift.seconds if value >= 0x10000000 else value
        elif kind == "lat":
            value = -value
        elif kind == "lon":
            value = _clamp(value + shift.lon_semi, base)
        elif kind == "bpm":
            value = _clamp(value + shift.bpm, base)
        elif kind == "wkt_bound":
            if target_type != WKT_TARGET_HEART_RATE or value <= 100:
                continue
            value = value + shift.bpm
        struct.pack_into(endian + fmt, out, start, value)


def _blank(out: bytearray, start: int, size: int, base: int, endian: str) -> None:
    """Write the base type's invalid value, which every FIT reader takes as "no value"."""
    fmt = FMT.get(base)
    if base == 0x07:  # string
        out[start:start + size] = b"\x00" * size
    elif fmt and fmt not in ("f", "d") and size % struct.calcsize(fmt) == 0:
        for offset in range(start, start + size, struct.calcsize(fmt)):
            struct.pack_into(endian + fmt, out, offset, INVALID[base])
    else:
        out[start:start + size] = b"\xff" * size


def _clamp(value: int, base: int) -> int:
    fmt = FMT[base]
    bits = struct.calcsize(fmt) * 8
    if fmt.islower():
        low, high = -(2 ** (bits - 1)) + 1, 2 ** (bits - 1) - 2
    else:
        low, high = 0, 2**bits - 2
    return max(low, min(high, value))
