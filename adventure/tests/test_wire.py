"""Codec tests for the zero-dependency MessagePack wire subset."""

from __future__ import annotations

import math
import struct
import unittest

from adventure.wire import (
    MAX_WIRE_DEPTH,
    MAX_WIRE_INT,
    MIN_WIRE_INT,
    WIRE_CONTENT_TYPE,
    WireDecodeError,
    WireEncodeError,
    pack_wire,
    unpack_wire,
)


class WireVectorTests(unittest.TestCase):
    def test_basic_standard_vectors(self) -> None:
        self.assertEqual(WIRE_CONTENT_TYPE, "application/x-msgpack")
        vectors = (
            (None, b"\xc0"),
            (False, b"\xc2"),
            (True, b"\xc3"),
            (0, b"\x00"),
            (127, b"\x7f"),
            (128, b"\xcc\x80"),
            (255, b"\xcc\xff"),
            (256, b"\xcd\x01\x00"),
            (65535, b"\xcd\xff\xff"),
            (65536, b"\xce\x00\x01\x00\x00"),
            (2**32 - 1, b"\xce\xff\xff\xff\xff"),
            (2**32, b"\xcf\x00\x00\x00\x01\x00\x00\x00\x00"),
            (MAX_WIRE_INT, b"\xcf" + b"\xff" * 8),
            (-1, b"\xff"),
            (-32, b"\xe0"),
            (-33, b"\xd0\xdf"),
            (-128, b"\xd0\x80"),
            (-129, b"\xd1\xff\x7f"),
            (-32768, b"\xd1\x80\x00"),
            (-32769, b"\xd2\xff\xff\x7f\xff"),
            (-(2**31), b"\xd2\x80\x00\x00\x00"),
            (-(2**31) - 1, b"\xd3\xff\xff\xff\xff\x7f\xff\xff\xff"),
            (MIN_WIRE_INT, b"\xd3\x80\x00\x00\x00\x00\x00\x00\x00"),
            (1.5, b"\xcb" + struct.pack(">d", 1.5)),
            ("hello", b"\xa5hello"),
            ("好", b"\xa3\xe5\xa5\xbd"),
            ([1, 2, 3], b"\x93\x01\x02\x03"),
            ({"a": 1}, b"\x81\xa1a\x01"),
        )
        for value, encoded in vectors:
            with self.subTest(value=value):
                self.assertEqual(pack_wire(value), encoded)
                self.assertEqual(unpack_wire(encoded), value)

    def test_cross_language_standard_map_vector(self) -> None:
        # The MessagePack specification's canonical sample map.
        payload = {"compact": True, "schema": 0}
        expected = bytes.fromhex("82 a7 636f6d70616374 c3 a6 736368656d61 00")
        self.assertEqual(pack_wire(payload), expected)
        self.assertEqual(unpack_wire(expected), payload)

    def test_round_trip_unicode_and_nested_values(self) -> None:
        value = {
            "message": "你好，世界 🌍",
            "list": [None, True, False, -12345, 2**40, 1.25],
            "nested": {"空": [], "小": {"键": "值"}},
        }
        encoded = pack_wire(value)
        self.assertEqual(unpack_wire(encoded), value)
        self.assertEqual(pack_wire(unpack_wire(encoded)), encoded)

    def test_string_width_boundaries(self) -> None:
        for length in (0, 1, 31, 32, 255, 256, 65535, 65536):
            with self.subTest(length=length):
                value = "a" * length
                encoded = pack_wire(value)
                self.assertEqual(unpack_wire(encoded), value)
                if length <= 31:
                    self.assertEqual(encoded[0], 0xA0 | length)
                elif length <= 255:
                    self.assertEqual(encoded[:2], bytes((0xD9, length)))
                elif length <= 65535:
                    self.assertEqual(encoded[:3], b"\xda" + struct.pack(">H", length))
                else:
                    self.assertEqual(encoded[:5], b"\xdb" + struct.pack(">I", length))
        # UTF-8 byte length, not character count, selects str8.
        multibyte = "é" * 20
        self.assertEqual(pack_wire(multibyte)[0], 0xD9)
        self.assertEqual(unpack_wire(pack_wire(multibyte)), multibyte)

    def test_array_and_map_width_boundaries(self) -> None:
        for length in (0, 15, 16, 65535, 65536):
            with self.subTest(array_length=length):
                value = [0] * length
                encoded = pack_wire(value)
                self.assertEqual(unpack_wire(encoded), value)
                if length <= 15:
                    self.assertEqual(encoded[0], 0x90 | length)
                elif length <= 65535:
                    self.assertEqual(encoded[:3], b"\xdc" + struct.pack(">H", length))
                else:
                    self.assertEqual(encoded[:5], b"\xdd" + struct.pack(">I", length))
        for length in (0, 15, 16, 65535):
            with self.subTest(map_length=length):
                value = {str(index): index for index in range(length)}
                encoded = pack_wire(value)
                self.assertEqual(unpack_wire(encoded), value)
                if length <= 15:
                    self.assertEqual(encoded[0], 0x80 | length)
                elif length <= 65535:
                    self.assertEqual(encoded[:3], b"\xde" + struct.pack(">H", length))
                else:
                    self.assertEqual(encoded[:5], b"\xdf" + struct.pack(">I", length))

    def test_non_minimal_standard_widths_decode(self) -> None:
        cases = (
            (b"\xcc\x01", 1),
            (b"\xcd\x00\x01", 1),
            (b"\xce\x00\x00\x00\x01", 1),
            (b"\xcf\x00\x00\x00\x00\x00\x00\x00\x01", 1),
            (b"\xd0\x01", 1),
            (b"\xd1\x00\x01", 1),
            (b"\xd2\x00\x00\x00\x01", 1),
            (b"\xd3\x00\x00\x00\x00\x00\x00\x00\x01", 1),
            (b"\xca" + struct.pack(">f", 1.5), 1.5),
            (b"\xd9\x01a", "a"),
            (b"\xda\x00\x01a", "a"),
            (b"\xdb\x00\x00\x00\x01a", "a"),
            (b"\xdc\x00\x01\xc0", [None]),
            (b"\xdd\x00\x00\x00\x01\x01", [1]),
            (b"\xde\x00\x01\xa1a\x01", {"a": 1}),
            (b"\xdf\x00\x00\x00\x01\xa1a\x02", {"a": 2}),
        )
        for encoded, expected_value in cases:
            with self.subTest(encoded=encoded):
                self.assertEqual(unpack_wire(encoded), expected_value)

    def test_bytes_like_inputs(self) -> None:
        self.assertEqual(unpack_wire(bytearray(b"\x01")), 1)
        self.assertEqual(unpack_wire(memoryview(b"\xa1a")), "a")
        with self.assertRaises(TypeError):
            unpack_wire("not bytes")  # type: ignore[arg-type]


class WireErrorTests(unittest.TestCase):
    def test_unsupported_python_types_fail(self) -> None:
        for value in (
            (1, 2),
            b"bytes",
            bytearray(b"x"),
            {1, 2},
            frozenset((1,)),
            complex(1, 2),
            object(),
        ):
            with self.subTest(value=value):
                with self.assertRaises(WireEncodeError):
                    pack_wire(value)
        for key in (1, None, (1, 2)):
            with self.subTest(map_key=key):
                with self.assertRaises(WireEncodeError):
                    pack_wire({key: 1})
        with self.assertRaises(WireEncodeError):
            pack_wire("\ud800")

    def test_integer_range_and_nonfinite_float_encoding_fail(self) -> None:
        for value in (MIN_WIRE_INT - 1, MAX_WIRE_INT + 1, 1 << 100, -(1 << 100)):
            with self.subTest(value=value):
                with self.assertRaises(WireEncodeError):
                    pack_wire(value)
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                with self.assertRaises(WireEncodeError):
                    pack_wire(value)

    def test_depth_limit_is_enforced_both_ways(self) -> None:
        nested: object = None
        for _ in range(MAX_WIRE_DEPTH):
            nested = [nested]
        encoded = pack_wire(nested)
        self.assertEqual(unpack_wire(encoded), nested)
        with self.assertRaises(WireEncodeError):
            pack_wire([nested])
        with self.assertRaises(WireDecodeError):
            unpack_wire(encoded + b"\x00")  # trailing bytes are also rejected
        with self.assertRaises(WireDecodeError):
            unpack_wire(b"\x91" * (MAX_WIRE_DEPTH + 1) + b"\x00")
        recursive: list[object] = []
        recursive.append(recursive)
        with self.assertRaises(WireEncodeError):
            pack_wire(recursive)

    def test_truncated_trailing_and_reserved_inputs_fail(self) -> None:
        for encoded in (
            b"",
            b"\xcc",
            b"\xcd\x01",
            b"\xa5abc",
            b"\x91",
            b"\x81\xa1a",
            b"\x01\x02",
            b"\xdc\x00\x02\x01",
            b"\xde\x00\x01\xa1a",
        ):
            with self.subTest(encoded=encoded):
                with self.assertRaises(WireDecodeError):
                    unpack_wire(encoded)
        for code in (0xC1, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xD4, 0xD8):
            with self.subTest(code=hex(code)):
                with self.assertRaises(WireDecodeError):
                    unpack_wire(bytes((code,)))

    def test_invalid_maps_floats_and_utf8_fail(self) -> None:
        invalid = (
            b"\x81\x01\x02",  # non-string map key
            b"\x82\xa1a\x01\xa1a\x02",  # duplicate string key
            b"\xcb" + struct.pack(">d", math.nan),
            b"\xcb" + struct.pack(">d", math.inf),
            b"\xca" + struct.pack(">f", math.inf),
            b"\xa1\xff",  # invalid UTF-8
        )
        for encoded in invalid:
            with self.subTest(encoded=encoded):
                with self.assertRaises(WireDecodeError):
                    unpack_wire(encoded)


if __name__ == "__main__":
    unittest.main()
