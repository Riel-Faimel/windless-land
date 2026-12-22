"""Zero-dependency MessagePack subset for the adventure HTTP wire.

The wire is standard MessagePack, not a custom framing:

* null, booleans, integers, finite floats, UTF-8 text strings, arrays and maps;
* map keys must be strings; Python tuples, bytes, sets and other objects are
  deliberately outside the subset;
* integers cover MessagePack int/uint 8/16/32/64: ``-2**63 .. 2**64 - 1``;
* floating point is encoded as float64 and may decode from float32 or float64;
* strings use fixstr/str8/str16/str32; arrays and maps use fix/16/32 widths.

``pack_wire`` emits the shortest standard encoding for each value.
``unpack_wire`` accepts every standard width in the subset (including
non-minimal widths), but rejects binary/extension/reserved tags, non-string or
duplicate map keys, non-finite floats, truncated input, trailing bytes and
nesting deeper than ``MAX_WIRE_DEPTH``.  Errors are ``WireEncodeError`` or
``WireDecodeError`` (both ``ValueError`` subclasses).
"""

from __future__ import annotations

import math
import struct
from typing import Any

#: Media type used for every non-empty HTTP request body and every response.
WIRE_CONTENT_TYPE = "application/x-msgpack"
#: Maximum container nesting depth accepted by both codec directions.
MAX_WIRE_DEPTH = 64
#: MessagePack's combined signed/unsigned 64-bit integer range.
MIN_WIRE_INT = -(1 << 63)
MAX_WIRE_INT = (1 << 64) - 1


class WireError(ValueError):
    """Base class for wire encoding and decoding failures."""


class WireEncodeError(WireError):
    """A Python value is outside the supported MessagePack subset."""


class WireDecodeError(WireError):
    """Input is not a valid supported MessagePack value."""


def _pack_int(value: int, out: bytearray) -> None:
    if value < MIN_WIRE_INT or value > MAX_WIRE_INT:
        raise WireEncodeError("integer is outside the 64-bit MessagePack range")
    if value >= 0:
        if value <= 0x7F:
            out.append(value)
        elif value <= 0xFF:
            out.append(0xCC)
            out.append(value)
        elif value <= 0xFFFF:
            out.append(0xCD)
            out.extend(struct.pack(">H", value))
        elif value <= 0xFFFFFFFF:
            out.append(0xCE)
            out.extend(struct.pack(">I", value))
        else:
            out.append(0xCF)
            out.extend(struct.pack(">Q", value))
        return
    if value >= -32:
        out.append(value & 0xFF)
    elif value >= -128:
        out.append(0xD0)
        out.extend(struct.pack(">b", value))
    elif value >= -32768:
        out.append(0xD1)
        out.extend(struct.pack(">h", value))
    elif value >= -2147483648:
        out.append(0xD2)
        out.extend(struct.pack(">i", value))
    else:
        out.append(0xD3)
        out.extend(struct.pack(">q", value))


def _pack_str(value: str, out: bytearray) -> None:
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise WireEncodeError("string is not valid UTF-8") from error
    length = len(encoded)
    if length <= 31:
        out.append(0xA0 | length)
    elif length <= 0xFF:
        out.append(0xD9)
        out.append(length)
    elif length <= 0xFFFF:
        out.append(0xDA)
        out.extend(struct.pack(">H", length))
    elif length <= 0xFFFFFFFF:
        out.append(0xDB)
        out.extend(struct.pack(">I", length))
    else:
        raise WireEncodeError("string is too long for MessagePack")
    out.extend(encoded)


def _pack_into(value: Any, out: bytearray, depth: int) -> None:
    if depth > MAX_WIRE_DEPTH:
        raise WireEncodeError(
            f"value is nested deeper than MAX_WIRE_DEPTH ({MAX_WIRE_DEPTH})"
        )
    if value is None:
        out.append(0xC0)
        return
    if value is True:
        out.append(0xC3)
        return
    if value is False:
        out.append(0xC2)
        return
    if isinstance(value, bool):
        raise WireEncodeError("unsupported boolean value")
    if isinstance(value, int):
        _pack_int(value, out)
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WireEncodeError("non-finite floats are outside the wire subset")
        out.append(0xCB)
        out.extend(struct.pack(">d", value))
        return
    if isinstance(value, str):
        _pack_str(value, out)
        return
    if isinstance(value, list):
        length = len(value)
        if length <= 15:
            out.append(0x90 | length)
        elif length <= 0xFFFF:
            out.append(0xDC)
            out.extend(struct.pack(">H", length))
        elif length <= 0xFFFFFFFF:
            out.append(0xDD)
            out.extend(struct.pack(">I", length))
        else:
            raise WireEncodeError("array is too long for MessagePack")
        for item in value:
            _pack_into(item, out, depth + 1)
        return
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise WireEncodeError("MessagePack map keys must be strings")
        length = len(value)
        if length <= 15:
            out.append(0x80 | length)
        elif length <= 0xFFFF:
            out.append(0xDE)
            out.extend(struct.pack(">H", length))
        elif length <= 0xFFFFFFFF:
            out.append(0xDF)
            out.extend(struct.pack(">I", length))
        else:
            raise WireEncodeError("map is too long for MessagePack")
        for key, item in value.items():
            _pack_str(key, out)
            _pack_into(item, out, depth + 1)
        return
    raise WireEncodeError(f"unsupported Python type for wire: {type(value).__name__}")


def pack_wire(value: Any) -> bytes:
    """Encode one supported Python value as standard MessagePack bytes."""
    out = bytearray()
    _pack_into(value, out, 0)
    return bytes(out)


class _Decoder:
    __slots__ = ("_data", "_position")

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._position = 0

    def _take(self, length: int) -> bytes:
        end = self._position + length
        if length < 0 or end > len(self._data):
            raise WireDecodeError(
                f"truncated MessagePack input at byte offset {self._position}"
            )
        chunk = self._data[self._position : end]
        self._position = end
        return chunk

    def _uint(self, length: int) -> int:
        return int.from_bytes(self._take(length), "big")

    def _int(self, length: int) -> int:
        return int.from_bytes(self._take(length), "big", signed=True)

    def _string(self, length: int) -> str:
        raw = self._take(length)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WireDecodeError("string is not valid UTF-8") from error

    def _array(self, count: int, depth: int) -> list[Any]:
        if count > len(self._data) - self._position:
            raise WireDecodeError("truncated MessagePack array")
        return [self._decode(depth + 1) for _ in range(count)]

    def _map(self, count: int, depth: int) -> dict[str, Any]:
        if count * 2 > len(self._data) - self._position:
            raise WireDecodeError("truncated MessagePack map")
        result: dict[str, Any] = {}
        for _ in range(count):
            key = self._decode(depth + 1)
            if not isinstance(key, str):
                raise WireDecodeError("MessagePack map keys must be strings")
            if key in result:
                raise WireDecodeError(f"duplicate MessagePack map key {key!r}")
            result[key] = self._decode(depth + 1)
        return result

    def _float(self, length: int) -> float:
        if length == 4:
            value = struct.unpack(">f", self._take(4))[0]
        else:
            value = struct.unpack(">d", self._take(8))[0]
        if not math.isfinite(value):
            raise WireDecodeError("non-finite floats are outside the wire subset")
        return value

    def _decode(self, depth: int) -> Any:
        if depth > MAX_WIRE_DEPTH:
            raise WireDecodeError(
                f"value is nested deeper than MAX_WIRE_DEPTH ({MAX_WIRE_DEPTH})"
            )
        code = self._take(1)[0]
        if code <= 0x7F:
            return code
        if code >= 0xE0:
            return code - 0x100
        if 0x80 <= code <= 0x8F:
            return self._map(code & 0x0F, depth)
        if 0x90 <= code <= 0x9F:
            return self._array(code & 0x0F, depth)
        if 0xA0 <= code <= 0xBF:
            return self._string(code & 0x1F)
        if code == 0xC0:
            return None
        if code == 0xC1:
            raise WireDecodeError("invalid MessagePack reserved code 0xc1")
        if code == 0xC2:
            return False
        if code == 0xC3:
            return True
        if code in (0xC4, 0xC5, 0xC6):
            raise WireDecodeError("binary values are outside the wire subset")
        if code in (0xC7, 0xC8, 0xC9):
            raise WireDecodeError("extension values are outside the wire subset")
        if code == 0xCA:
            return self._float(4)
        if code == 0xCB:
            return self._float(8)
        if code == 0xCC:
            return self._uint(1)
        if code == 0xCD:
            return self._uint(2)
        if code == 0xCE:
            return self._uint(4)
        if code == 0xCF:
            return self._uint(8)
        if code == 0xD0:
            return self._int(1)
        if code == 0xD1:
            return self._int(2)
        if code == 0xD2:
            return self._int(4)
        if code == 0xD3:
            return self._int(8)
        if 0xD4 <= code <= 0xD8:
            raise WireDecodeError("fixed extension values are outside the wire subset")
        if code == 0xD9:
            return self._string(self._uint(1))
        if code == 0xDA:
            return self._string(self._uint(2))
        if code == 0xDB:
            return self._string(self._uint(4))
        if code == 0xDC:
            return self._array(self._uint(2), depth)
        if code == 0xDD:
            return self._array(self._uint(4), depth)
        if code == 0xDE:
            return self._map(self._uint(2), depth)
        if code == 0xDF:
            return self._map(self._uint(4), depth)
        raise WireDecodeError(f"unsupported MessagePack code 0x{code:02x}")


def unpack_wire(data: bytes | bytearray | memoryview) -> Any:
    """Decode one complete standard MessagePack value in the wire subset."""
    if isinstance(data, memoryview):
        raw = data.tobytes()
    elif isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    else:
        raise TypeError("wire data must be bytes-like")
    decoder = _Decoder(raw)
    value = decoder._decode(0)
    if decoder._position != len(raw):
        raise WireDecodeError(
            f"trailing bytes after MessagePack value at byte offset {decoder._position}"
        )
    return value


__all__ = [
    "MAX_WIRE_DEPTH",
    "MAX_WIRE_INT",
    "MIN_WIRE_INT",
    "WIRE_CONTENT_TYPE",
    "WireDecodeError",
    "WireEncodeError",
    "WireError",
    "pack_wire",
    "unpack_wire",
]
