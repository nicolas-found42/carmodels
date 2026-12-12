"""Synthetic STFS hash-chain and Forza extraction roundtrip controls."""

import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from forza_discs import BLOCK, INSTALL_IDS, PirsPackage, extract
from test_xdvdfs import SECTOR, directory_table


BASE = 0xB000
END = 0xFFFFFF
ZIP = b"PK\x03\x04 synthetic ZIP test bytes"
DRIVER = b"car metadata"


def directory_record(name, parent, *, start=0, size=0, directory=False):
    row = bytearray(64)
    row[: len(name)] = name
    row[0x28] = len(name) | (0x80 if directory else 0)
    count = ((size + 4095) // 4096).to_bytes(3, "little")
    row[0x29:0x2F] = count * 2
    row[0x2F:0x32] = start.to_bytes(3, "little")
    struct.pack_into(">HI", row, 0x32, parent, size)
    return row


def add_hash(page, slot, payload, link):
    off = slot * 24
    page[off : off + 24] = (
        hashlib.sha1(payload).digest() + b"\x80" + link.to_bytes(3, "big")
    )


def pirs_fixture(
    *,
    archive=b"0001_pri_65.zip",
    payload=ZIP,
    high_levels=False,
    bad_link=None,
    bad_parent=False,
    unsafe_name=False,
):
    """Build a fixture with explicit physical addresses, including both boundary levels."""
    if high_levels:
        # Logical data blocks 0, 1, 170, 28,900 sit at these physical
        # slots relative to BASE. The file chain visits them out of order.
        last = 28900
        blocks = {0: 1, 1: 2, 170: 173, 28900: 29074}
        body = [170, 1, 28900]
        payload = bytes(range(256)) * 33
        leaves = {0: 0, 170: 172, 28900: 29073}
    else:
        last = 1
        blocks = {0: 1, 1: 2}
        body = [1]
        leaves = {0: 0}
    pages = {}
    table = bytearray(BLOCK)
    rows = [
        directory_record(b"Media", 0xFFFF, directory=True),
        directory_record(b"DLCZips", 0 if not bad_parent else 44, directory=True),
        directory_record(
            b"../bad.zip" if unsafe_name else archive,
            1,
            start=body[0],
            size=len(payload),
        ),
    ]
    table[: len(rows) * 64] = b"".join(rows)
    pages[1] = bytes(table)
    links = {0: END}
    for i, block in enumerate(body):
        pages[blocks[block]] = payload[i * BLOCK : (i + 1) * BLOCK].ljust(
            BLOCK, b"\x00"
        )
        links[block] = body[i + 1] if i + 1 < len(body) else END
    if bad_link is not None:
        links[body[0]] = bad_link
    for start, physical in leaves.items():
        leaf = bytearray(BLOCK)
        for block in blocks.keys() & range(start, start + 170):
            add_hash(leaf, block - start, pages[blocks[block]], links[block])
        pages[physical] = bytes(leaf)

    head = bytearray(BLOCK)
    head[:4] = b"PIRS"
    struct.pack_into(">I", head, 0x340, BASE)
    head[0x379:0x37C] = b"\x24\x00\x01"
    struct.pack_into("<H", head, 0x37C, 1)
    struct.pack_into(">I", head, 0x395, last + 1)
    if high_levels:
        first_branch, second_branch, root = (bytearray(BLOCK) for _ in range(3))
        add_hash(first_branch, 0, pages[0], 0)
        add_hash(first_branch, 1, pages[172], 0)
        add_hash(second_branch, 0, pages[29073], 0)
        add_hash(root, 0, first_branch, 0)
        add_hash(root, 1, second_branch, 0)
        pages.update(
            {171: bytes(first_branch), 29072: bytes(second_branch), 29071: bytes(root)}
        )
        head[0x381:0x395] = hashlib.sha1(root).digest()
    else:
        head[0x381:0x395] = hashlib.sha1(pages[0]).digest()
    return bytes(head), pages, payload


def sparse_pirs(fixture, corruption=None):
    header, pages, _ = fixture
    size = BASE + (max(pages) + 1) * BLOCK

    def read(offset, length):
        if offset == 0:
            return header[:length]
        if length != BLOCK or offset < BASE or offset + length > size:
            raise ValueError("test read outside PIRS blocks")
        block = (offset - BASE) // BLOCK
        data = pages[block]
        if block == corruption:
            data = bytes([data[0] ^ 1]) + data[1:]
        return data

    return PirsPackage(read, size)


def build_iso(tree):
    """Create a nested XDVDFS test fixture without the commercial inputs."""
    image = bytearray(34 * SECTOR)

    def place(contents):
        sector = len(image) // SECTOR
        image.extend(contents)
        image.extend(b"\x00" * ((-len(contents)) % SECTOR))
        return sector, len(contents)

    def add_folder(children):
        records = []
        for name, item in children.items():
            directory = isinstance(item, dict)
            sector, length = add_folder(item) if directory else place(item)
            records.append((name, sector, length, 0x10 if directory else 0x20))
        return place(directory_table(records))

    sector, size = add_folder(tree)
    descriptor = b"MICROSOFT*XBOX*MEDIA"
    image[32 * SECTOR : 32 * SECTOR + 20] = descriptor
    struct.pack_into("<II", image, 32 * SECTOR + 20, sector, size)
    image[33 * SECTOR - 20 : 33 * SECTOR] = descriptor
    return image


class ForzaDiscsTests(unittest.TestCase):
    def test_read_fragmented_file_across_both_table_boundaries(self):
        fixture = pirs_fixture(high_levels=True)
        package = sparse_pirs(fixture)
        path = package.entries[-1]
        self.assertEqual(path.path, "Media/DLCZips/0001_pri_65.zip")
        self.assertEqual(package.claimed, {0})
        self.assertEqual(b"".join(package.chunks(path)), fixture[2])
        self.assertEqual(package.claimed, {0, 1, 170, 28900})

    def test_corrupted_root_upper_leaf_and_data_blocks(self):
        fixture = pirs_fixture(high_levels=True)
        for block in (29071, 171, 0, 29072, 29073, 173):
            with self.subTest(physical_block=block):
                message = (
                    "data block digest mismatch"
                    if block == 173
                    else "hash table digest mismatch"
                )
                with self.assertRaisesRegex(ValueError, message):
                    archive = sparse_pirs(fixture, corruption=block)
                    list(archive.chunks(archive.entries[-1]))

    def test_rehashed_cycle_and_early_or_delayed_stop(self):
        for link, message in [
            (170, "overlapping or cyclic"),
            (END, "premature or invalid"),
            (28901, "premature or invalid"),
        ]:
            with self.subTest(link=link):
                package = sparse_pirs(pirs_fixture(high_levels=True, bad_link=link))
                with self.assertRaisesRegex(ValueError, message):
                    list(package.chunks(package.entries[-1]))
        package = sparse_pirs(pirs_fixture(bad_link=1))
        with self.assertRaisesRegex(ValueError, "exceeds declared block count"):
            list(package.chunks(package.entries[-1]))

    def test_rehashed_bad_parent_and_path_traversal(self):
        with self.assertRaisesRegex(ValueError, "directory parent is missing"):
            sparse_pirs(pirs_fixture(bad_parent=True))
        with self.assertRaisesRegex(ValueError, "unsafe XDVDFS name"):
            sparse_pirs(pirs_fixture(unsafe_name=True))

    def test_extract_and_compare_with_output_tamper_controls(self):
        with tempfile.TemporaryDirectory() as temp:
            raw, out = Path(temp) / "raw", Path(temp) / "cars"
            raw.mkdir()
            raw.joinpath("fm4-disc-1.iso").write_bytes(
                build_iso(
                    {
                        "Media": {
                            "cars": {"car.zip": DRIVER},
                            "tracks": {"unrelated.zip": ZIP},
                        }
                    }
                )
            )
            packages = {}
            for i, install in enumerate(INSTALL_IDS, start=1):
                name = f"000{i}_pri_65.zip".encode()
                header, pages, _ = pirs_fixture(archive=name)
                packages[install] = header.ljust(BASE, b"\x00") + b"".join(
                    pages[i] for i in range(3)
                )
            container = {
                "content": {"0000000000000000": {"4d530910": {"00000002": packages}}}
            }
            raw.joinpath("fm4-disc-2.iso").write_bytes(build_iso(container))
            manifest = extract(raw, out)
            self.assertEqual(extract(raw, out, check=True), manifest)
            self.assertEqual(len(manifest["files"]), 5)
            self.assertEqual(len(manifest["install_packages"]), 4)
            self.assertEqual(
                out.joinpath("disc1/Media/cars/car.zip").read_bytes(), DRIVER
            )
            path = out.joinpath("disc2/Media/DLCZips/0004_pri_65.zip")
            self.assertEqual(path.read_bytes(), ZIP)
            path.write_bytes(b"T" + ZIP[1:])
            with self.assertRaisesRegex(
                ValueError, "missing or changed extraction file"
            ):
                extract(raw, out, check=True)
            path.write_bytes(ZIP)
            out.joinpath("unexpected").touch()
            with self.assertRaisesRegex(ValueError, "unexpected or missing file"):
                extract(raw, out, check=True)
            out.joinpath("unexpected").unlink()
            out.joinpath("index.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "extraction manifest differs"):
                extract(raw, out, check=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
