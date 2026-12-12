#!/usr/bin/env python3
"""Read the two Forza Motorsport 4 discs and retain verbatim vehicle resources.

The install disc uses read-only PIRS/STFS packages. Hash table layout and
directory fields follow Xenia's STFS reader at 95a5c3ee250f80c3b9d139658649d9ffb6db3eec.
Only the read-only profile present in these packages is supported.
"""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import tempfile

from xdvdfs import XdvdfsDisc, safe_component

ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "games/forza-4"
BLOCK = 4096
FANOUT = 170
LEVEL_SPANS = (FANOUT, FANOUT**2, FANOUT**3)
END_OF_CHAIN = 0xFFFFFF
CHUNK = 2**20
DISC1_PREFIXES = (
    "media/cars/",
    "media/wheels/",
    "media/brakes/",
    "media/db/",
    "media/physics/",
    "media/stringtables/",
    "media/shaders/cars/",
)
DISC2_PREFIX = "content/0000000000000000/4d530910/00000002/"
INSTALL_IDS = tuple(f"4d5309100000000{count}" for count in range(1, 5))


def little(data):
    return int.from_bytes(data, "little")


def big(data):
    return int.from_bytes(data, "big")


@dataclass(frozen=True)
class StfsEntry:
    path: str
    directory: bool
    start: int
    count: int
    size: int


class PirsPackage:
    """A bounded reader that verifies the active STFS hash tree and data blocks."""

    def __init__(self, read, size):
        self.read = read
        header = read(0, 0x400)
        flags = header[0x37B]
        if (
            header[:4] != b"PIRS"
            or header[0x379:0x37B] != b"\x24\x00"
            or flags != 1
            or big(header[0x3A9:0x3AD]) != 0
        ):
            raise ValueError("unsupported read-only PIRS descriptor")
        self.base = (big(header[0x340:0x344]) + BLOCK - 1) // BLOCK * BLOCK
        self.blocks = big(header[0x395:0x399])
        if not 0x400 <= self.base < size or not 0 < self.blocks <= LEVEL_SPANS[-1]:
            raise ValueError("PIRS layout outside supported limits")
        if self.data_offset(self.blocks - 1) + BLOCK > size:
            raise ValueError("PIRS declared data outside package")
        self.level = next(
            i for i, span in enumerate(LEVEL_SPANS) if self.blocks <= span
        )
        self.root_hash = header[0x381:0x395]
        self.tables = {}
        self.claimed = set()
        count = little(header[0x37C:0x37E])
        start = little(header[0x37E:0x381])
        if not 0 < count <= min(self.blocks, 1024):
            raise ValueError("PIRS directory block count out of range")
        self.entries = self.directory(start, count)

    def data_offset(self, block):
        physical = block
        for span in LEVEL_SPANS:
            physical += 1 + block // span
            if block < span:
                break
        return self.base + BLOCK * physical

    def table_offset(self, level, block):
        if level == 0:
            group = block // FANOUT * FANOUT
            return self.data_offset(group) - BLOCK
        if level == 1:
            group = block // LEVEL_SPANS[1] * LEVEL_SPANS[1]
            return (
                self.data_offset(group) - 2 * BLOCK
                if group
                else self.base + 171 * BLOCK
            )
        return self.base + (LEVEL_SPANS[1] + FANOUT + 1) * BLOCK

    def hash_record(self, level, block):
        offset = self.table_offset(level, block)
        if offset not in self.tables:
            table = self.read(offset, BLOCK)
            wanted = (
                self.root_hash
                if level == self.level
                else self.hash_record(level + 1, block)[:20]
            )
            if hashlib.sha1(table).digest() != wanted:
                raise ValueError(
                    f"PIRS hash table digest mismatch at offset {offset:#x}"
                )
            self.tables[offset] = table
        stride = 1 if level == 0 else LEVEL_SPANS[level - 1]
        offset_in_table = (block // stride % FANOUT) * 24
        return self.tables[offset][offset_in_table : offset_in_table + 24]

    def chain(self, start, count, owner):
        block = start
        for _ in range(count):
            if block >= self.blocks:
                raise ValueError(f"PIRS premature or invalid block chain for {owner}")
            if block in self.claimed:
                raise ValueError(f"PIRS overlapping or cyclic block chain for {owner}")
            self.claimed.add(block)
            record = self.hash_record(0, block)
            if record[20] not in (0x80, 0xC0):
                raise ValueError(f"PIRS unallocated block in chain for {owner}")
            data = self.read(self.data_offset(block), BLOCK)
            if hashlib.sha1(data).digest() != record[:20]:
                raise ValueError(
                    f"PIRS data block digest mismatch for {owner}, block {block}"
                )
            block = big(record[21:24])
            yield data
        if block != END_OF_CHAIN:
            raise ValueError(f"PIRS chain exceeds declared block count for {owner}")

    def directory(self, start, count):
        rows, seen = {}, set()
        for page, data in enumerate(self.chain(start, count, "file table")):
            for item in range(BLOCK // 64):
                row = data[item * 64 : (item + 1) * 64]
                flags = row[0x28]
                name_len = flags & 0x3F
                if not name_len:
                    continue
                if name_len > 40:
                    raise ValueError("PIRS filename too long")
                name = safe_component(row[:name_len].decode("ascii"))
                parent = big(row[0x32:0x34])
                if parent != 0xFFFF:
                    if parent not in rows or not rows[parent].directory:
                        raise ValueError(
                            "PIRS directory parent is missing or not a directory"
                        )
                    name = rows[parent].path + "/" + name
                if name.casefold() in seen:
                    raise ValueError("duplicate PIRS path")
                seen.add(name.casefold())
                directory = bool(flags & 0x80)
                size = big(row[0x34:0x38])
                blocks = little(row[0x29:0x2C])
                if (
                    blocks != little(row[0x2C:0x2F])
                    or blocks != (size + BLOCK - 1) // BLOCK
                    or blocks > self.blocks
                    or directory
                    and blocks
                ):
                    raise ValueError(
                        f"PIRS file allocation differs from length for {name}"
                    )
                first = little(row[0x2F:0x32])
                rows[page * (BLOCK // 64) + item] = StfsEntry(
                    name, directory, first, blocks, size
                )
        return list(rows.values())

    def chunks(self, entry):
        if entry.directory or not entry.count:
            if entry.directory:
                raise ValueError("cannot read a PIRS directory as a file")
            return
        remaining = entry.size
        pending = bytearray()
        for block in self.chain(entry.start, entry.count, entry.path):
            useful = min(remaining, BLOCK)
            pending.extend(block[:useful])
            remaining -= useful
            if len(pending) >= CHUNK:
                yield pending
                pending = bytearray()
        if pending:
            yield pending


def region_chunks(read, size):
    for start in range(0, size, CHUNK):
        yield read(start, min(CHUNK, size - start))


def digest_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def disc_paths(raw):
    return [raw / f"fm4-disc-{number}.iso" for number in (1, 2)]


def target_path(root, relative):
    parts = PurePosixPath(relative).parts
    if not parts or any(safe_component(part) != part for part in parts):
        raise ValueError("unsafe Forza output path")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink():
            raise ValueError(f"linked Forza output: {path}")
    return path


def record_file(root, relative, chunks, size, check, **source):
    path = target_path(root, relative)
    digest = hashlib.sha256()
    copied = 0
    stage = None
    try:
        if not check and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            stage = tempfile.NamedTemporaryFile(dir=path.parent)
        for chunk in chunks:
            digest.update(chunk)
            copied += len(chunk)
            if stage is not None:
                stage.write(chunk)
        if copied != size:
            raise ValueError(f"extracted length mismatch for {relative}")
        sha256 = digest.hexdigest()
        if stage is not None:
            stage.flush()
            # An atomic hard link also refuses to replace a concurrent output.
            path.hardlink_to(stage.name)
        elif (
            not path.is_file()
            or path.stat().st_size != size
            or digest_file(path) != sha256
        ):
            raise ValueError(f"missing or changed extraction file {relative}")
    finally:
        if stage is not None:
            stage.close()
    return {"path": relative, "size": size, "sha256": sha256, **source}


def extract(raw=GAME / "raw", output=GAME / "cars", check=False):
    if output.is_symlink():
        raise ValueError("linked Forza extraction root")
    paths = disc_paths(raw)
    rows, package_inventory = [], []
    with ExitStack() as stack:
        play, install = [
            stack.enter_context(closing(XdvdfsDisc(path))) for path in paths
        ]
        for entry in play.entries:
            path = entry["path"]
            if entry["kind"] != "file" or not (
                path.lower().startswith(DISC1_PREFIXES)
                or path.lower() == "media/livery.zip"
            ):
                continue
            size = entry["size"]
            rows.append(
                record_file(
                    output,
                    f"disc1/{path}",
                    region_chunks(play.region(entry), size),
                    size,
                    check,
                    disc=1,
                    disc_path=path,
                    disc_offset=play.offset(entry["sector"]),
                )
            )

        packages = [
            entry
            for entry in install.entries
            if entry["kind"] == "file"
            and entry["path"].lower().startswith(DISC2_PREFIX)
        ]
        if [entry["path"].rsplit("/", 1)[-1].lower() for entry in packages] != list(
            INSTALL_IDS
        ):
            raise ValueError(
                "Forza install packages do not match the four-package disc layout"
            )
        for container in packages:
            package = PirsPackage(install.region(container), container["size"])
            files = [entry for entry in package.entries if not entry.directory]
            selected = [
                entry
                for entry in files
                if entry.path.lower().startswith("media/dlczips/")
                and Path(entry.path).suffix.lower() in {".zip", ".xml"}
            ]
            package_inventory.append(
                {
                    "disc_path": container["path"],
                    "size": container["size"],
                    "disc_offset": install.offset(container["sector"]),
                    "stfs_root_sha1": package.root_hash.hex(),
                    "files": dict(
                        sorted(
                            Counter(
                                PurePosixPath(e.path).suffix.casefold() for e in files
                            ).items()
                        )
                    ),
                    "retained": [entry.path for entry in selected],
                }
            )
            for entry in selected:
                # ZIP names are globally distinct. Each package has its own zipmount.xml.
                scope = (
                    ""
                    if entry.path.lower().endswith(".zip")
                    else Path(container["path"]).name + "/"
                )
                rows.append(
                    record_file(
                        output,
                        f"disc2/{scope}{entry.path}",
                        package.chunks(entry),
                        entry.size,
                        check,
                        disc=2,
                        disc_path=container["path"],
                        stfs_path=entry.path,
                        stfs_first_block=entry.start,
                        stfs_block_count=entry.count,
                    )
                )

    manifest = {
        "profile": "forza-motorsport-4-vehicle-resources-v1",
        "discs": [
            {
                "name": path.name,
                "size": path.stat().st_size,
                "sha256": digest_file(path),
            }
            for path in paths
        ],
        "install_packages": package_inventory,
        "files": sorted(rows, key=lambda row: row["path"]),
        "claim_limits": [
            "Disc 1 body, wheel, brake and supporting data directories are copied byte for byte.",
            "Disc 2 DLC and localization ZIPs plus DLC metadata XML are copied byte for byte.",
            "The STFS tree authenticates selected file blocks against the header root digest. The PIRS signature is outside this check.",
            "This inventory verifies native containers. It does not count models contained within ZIPs or verify scene conversion.",
        ],
    }
    path = target_path(output, "index.json")
    encoded = json.dumps(manifest, indent=2) + "\n"
    expected = {row["path"] for row in rows}
    actual = {
        p.relative_to(output).as_posix()
        for p in output.rglob("*")
        if p.is_file() or p.is_symlink()
    }
    if actual - {"index.json"} != expected:
        raise ValueError("unexpected or missing file in Forza extraction root")
    if path.exists() or check:
        if not path.is_file() or path.read_text() != encoded:
            raise ValueError("Forza extraction manifest differs")
    else:
        with tempfile.NamedTemporaryFile(dir=output) as stage:
            stage.write(encoded.encode("utf-8"))
            stage.flush()
            path.hardlink_to(stage.name)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw", type=Path, default=GAME / "raw", help="folder containing both ISOs"
    )
    parser.add_argument(
        "--output", type=Path, default=GAME / "cars", help="native extraction root"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="rederive and compare the extraction without writing",
    )
    parser.add_argument(
        "--available",
        action="store_true",
        help="check whether both local disc inputs are present",
    )
    args = parser.parse_args()
    if args.available:
        paths = disc_paths(args.raw)
        present = [path.is_file() or path.is_symlink() for path in paths]
        if not any(present):
            print("Both Forza 4 disc inputs are absent.")
            return 1
        if not all(present) or any(path.is_symlink() for path in paths):
            print("Both unlinked Forza 4 disc images are required.")
            return 2
        return 0
    manifest = extract(args.raw, args.output, args.check)
    counts = Counter(row["disc"] for row in manifest["files"])
    print(
        f"Forza 4: {counts[1]} play-disc files and {counts[2]} install-disc files verified"
    )


if __name__ == "__main__":
    sys.exit(main())
