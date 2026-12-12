"""Forza ZIP framing, native LZX and corrupt input controls."""

import io
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
import zlib

from forza_zip import FRAME_SIZE, XMEM_LZX, iter_zip, read_zip, xmem_frames
from test_mcla_lzx import Encoder


def stored_zip(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return bytearray(output.getvalue())


def method_21_zip(encoded, decoded, crc=None):
    """Produce the ZIP envelope with independent encoded and decoded payloads."""
    output = stored_zip([("test.carbin", encoded)])
    central = output.rindex(b"PK\x01\x02")
    if crc is None:
        crc = zlib.crc32(decoded)
    struct.pack_into("<H", output, 8, XMEM_LZX)
    struct.pack_into("<III", output, 14, crc, len(encoded), len(decoded))
    struct.pack_into("<H", output, central + 10, XMEM_LZX)
    struct.pack_into("<III", output, central + 16, crc, len(encoded), len(decoded))
    return output


def partial_frame(encoded, size=1):
    return b"\xff" + struct.pack(">HH", size, len(encoded)) + encoded


class ForzaZipTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "cars.zip"

    def read(self, blob):
        self.path.write_bytes(blob)
        return read_zip(self.path)

    def test_order_and_separator_normalization(self):
        encoded = stored_zip(
            [("models\\body.carbin", b"body"), ("models/", b""), ("other", b"")]
        )
        self.path.write_bytes(encoded)
        self.assertEqual(
            list(iter_zip(self.path)), [("models/body.carbin", b"body"), ("other", b"")]
        )

    def test_empty_archive(self):
        self.assertEqual(self.read(stored_zip([])), {})

    def test_empty_directory_must_not_carry_data(self):
        with self.assertRaisesRegex(ValueError, "directory entry carries file data"):
            self.read(stored_zip([("models/", b"data")]))

    def test_unsafe_member_names(self):
        for name in (
            "../escape",
            "data/../escape",
            "data//escaped",
            "/abs",
            "C:\\escape",
        ):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValueError, "unsafe ZIP member name"),
            ):
                self.read(stored_zip([(name, b"body")]))

    def test_repeated_names_and_file_directory_conflicts(self):
        for members, reason in [
            ([("Cars\\body", b""), ("cars/body", b"")], "duplicate ZIP member"),
            ([("Cars", b""), ("cars/body", b"")], "descends from a file"),
        ]:
            with (
                self.subTest(members=members),
                self.assertRaisesRegex(ValueError, reason),
            ):
                self.read(stored_zip(members))

    def test_symbolic_links_rejected(self):
        info = zipfile.ZipInfo("example")
        info.create_system = 3
        info.external_attr = 0xA1FF << 16
        with self.assertRaisesRegex(ValueError, "symbolic link ZIP member"):
            self.read(stored_zip([(info, b"target")]))

    def test_metadata_tamper(self):
        encoded = stored_zip([("body.carbin", b"test")])
        encoded[8] = XMEM_LZX
        with self.assertRaisesRegex(ValueError, "directory metadata differ"):
            self.read(encoded)

    def test_local_name_tamper(self):
        encoded = stored_zip([("body.carbin", b"test")])
        encoded[30] = ord("p")
        with self.assertRaisesRegex(ValueError, "directory names differ"):
            self.read(encoded)

    def test_payload_tamper(self):
        encoded = stored_zip([("body", b"some payload")])
        encoded[34] ^= 1
        with self.assertRaisesRegex(ValueError, "CRC differs"):
            self.read(encoded)

    def test_overlapping_payload(self):
        encoded = stored_zip([("body", b"test")])
        central = encoded.rindex(b"PK\x01\x02")
        struct.pack_into("<I", encoded, 18, 6)
        struct.pack_into("<I", encoded, central + 20, 6)
        with self.assertRaisesRegex(ValueError, "overlaps the next archive record"):
            self.read(encoded)

    def test_local_header_cannot_begin_in_central_directory(self):
        encoded = stored_zip([("body", b"test")])
        central = encoded.rindex(b"PK\x01\x02")
        struct.pack_into("<I", encoded, central + 42, central + 1)
        with self.assertRaisesRegex(ValueError, "overlapping ZIP local headers"):
            self.read(encoded)

    def test_method_and_flags(self):
        original = stored_zip([("body", b"test")])
        central = original.rindex(b"PK\x01\x02")
        unacceptable = [(8, 10, 8, "compression method"), (6, 8, 1, "member flags")]
        for local_offset, central_offset, value, reason in unacceptable:
            changed = bytearray(original)
            struct.pack_into("<H", changed, local_offset, value)
            struct.pack_into("<H", changed, central + central_offset, value)
            with (
                self.subTest(reason=reason),
                self.assertRaisesRegex(ValueError, reason),
            ):
                self.read(changed)

    def test_xmem_requires_native_decoder(self):
        with (
            patch("forza_zip.shutil.which", return_value=None),
            self.assertRaisesRegex(ValueError, "cabextract on PATH is required"),
        ):
            self.read(method_21_zip(partial_frame(b"x") + bytes(5), b"x"))

    def test_xmem_framing_and_tamper_controls(self):
        first = b"\x00\x02AB"
        final = partial_frame(b"CD")
        trailer = bytes(5)
        frames = xmem_frames(first + final + trailer, FRAME_SIZE + 1)
        self.assertEqual(
            [(size, bytes(data)) for size, data in frames],
            [(FRAME_SIZE, b"AB"), (1, b"CD")],
        )
        for data, size, reason in [
            (final, 1, "zero terminator"),
            (final + b"\x00\x00\x00\x00\x01", 1, "zero terminator"),
            (final[:-3] + trailer, 1, "header is truncated"),
            (final[:-1] + trailer, 1, "payload is outside member"),
            (partial_frame(b"") + trailer, 1, "payload is outside member"),
            (partial_frame(b"CD", 0) + trailer, 1, "output exceeds"),
            (final + trailer, 0, "output exceeds"),
            (final + trailer, 2, "do not cover"),
            (final + first + trailer, FRAME_SIZE + 1, "out of order"),
            (first + trailer, FRAME_SIZE, "out of order"),
        ]:
            with (
                self.subTest(reason=reason),
                self.assertRaisesRegex(ValueError, reason),
            ):
                xmem_frames(data, size)

    @unittest.skipUnless(shutil.which("cabextract"), "native cabextract unavailable")
    def test_native_single_and_multi_frame_decode(self):
        single = Encoder()
        single.block([ord("Z"), ("r", 0, 257)])
        single_body = single.body() + bytes(5)
        self.assertEqual(
            self.read(method_21_zip(single_body, b"Z" * 258)),
            {"test.carbin": b"Z" * 258},
        )
        large = Encoder()
        first = bytes(range(256)) * 128
        last = b"last frame"
        large.stored(first)
        large.stored(last)
        multi_body = large.body() + bytes(5)
        self.assertEqual(
            self.read(method_21_zip(multi_body, first + last)),
            {"test.carbin": first + last},
        )

    @unittest.skipUnless(shutil.which("cabextract"), "native cabextract unavailable")
    def test_native_output_crc_tamper(self):
        fixture = Encoder()
        fixture.stored(b"correct")
        with self.assertRaisesRegex(ValueError, "CRC differs"):
            self.read(method_21_zip(fixture.body() + bytes(5), b"invalid"))

    @unittest.skipUnless(shutil.which("cabextract"), "native cabextract unavailable")
    def test_native_backend_failure(self):
        bad_stream = partial_frame(bytes(4), size=1) + bytes(5)
        with self.assertRaisesRegex(ValueError, "cabextract failed"):
            self.read(method_21_zip(bad_stream, b"B"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
