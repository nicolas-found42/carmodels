"""Read Forza Motorsport 4 ZIPs, including the game's XMem LZX method 21.

Each member has one continuous LZX stream with a 128 KiB window. The
Microsoft Cabinet envelope preserves that stream and lets cabextract use
its native libmspack decoder. The ZIP CRC checks the returned bytes.
"""

from pathlib import Path
import shutil
import stat
import struct
import subprocess
from tempfile import TemporaryDirectory
import zipfile
import zlib


XMEM_LZX = 21
FRAME_SIZE = 32768
LZX_WINDOW_BITS = 17
MAX_CAB_FILE = 0x7FFF8000
XMEM_TRAILER = bytes(5)
ZIP_LOCAL_HEADER = struct.Struct("<4s5H3I2H")
CAB_HEADER = struct.Struct("<4s5IBB5H")
CAB_FOLDER = struct.Struct("<IHH")
CAB_FILE = struct.Struct("<IIHHHH")
CAB_BLOCK = struct.Struct("<IHH")


def xmem_frames(data, expected_size):
    """Parse full frames, one final frame, and the zero terminator."""
    end = len(data) - len(XMEM_TRAILER)
    if end <= 0 or data[end:] != XMEM_TRAILER:
        raise ValueError("XMem zero terminator is missing")
    view = memoryview(data)
    frames = []
    offset = 0
    remaining = expected_size
    while offset < end:
        final = view[offset] == 0xFF
        header_size = 5 if final else 2
        if offset + header_size > end:
            raise ValueError("XMem frame header is truncated")
        if final:
            size, compressed = struct.unpack_from(">HH", view, offset + 1)
        else:
            size = FRAME_SIZE
            compressed = struct.unpack_from(">H", view, offset)[0]
        offset += header_size
        frame_end = offset + compressed
        if compressed == 0 or frame_end > end:
            raise ValueError("XMem frame payload is outside member")
        if not 0 < size <= min(remaining, FRAME_SIZE):
            raise ValueError("XMem frame output exceeds declared size")
        remaining -= size
        if final != (frame_end == end):
            raise ValueError("XMem final frame is out of order")
        frames.append((size, view[offset:frame_end]))
        offset = frame_end
    if remaining:
        raise ValueError("XMem frames do not cover declared output")
    return frames


def write_cabinet(path, frames, size):
    """Wrap a continuous LZX stream in a single-folder, single-file CAB."""
    member_name = b"data\0"
    file_offset = CAB_HEADER.size + CAB_FOLDER.size
    data_offset = file_offset + CAB_FILE.size + len(member_name)
    file_size = data_offset + sum(CAB_BLOCK.size + len(data) for _, data in frames)
    if len(frames) > 0xFFFF or file_size > 0x7FFFFFFF:
        raise ValueError("XMem stream exceeds Cabinet size limits")
    with path.open("wb") as cabinet:
        cabinet.write(
            CAB_HEADER.pack(
                b"MSCF", 0, file_size, 0, file_offset, 0, 3, 1, 1, 1, 0, 0, 0
            )
        )
        cabinet.write(
            CAB_FOLDER.pack(data_offset, len(frames), LZX_WINDOW_BITS << 8 | 3)
        )
        cabinet.write(CAB_FILE.pack(size, 0, 0, 0, 0, 0))
        cabinet.write(member_name)
        for frame_size, data in frames:
            # A zero CAB checksum means omitted. Verify the original ZIP CRC instead.
            cabinet.write(CAB_BLOCK.pack(0, len(data), frame_size))
            cabinet.write(data)


def decode_xmem(data, size, cabinet_path, decoder):
    frames = xmem_frames(data, size)
    write_cabinet(cabinet_path, frames, size)
    result = subprocess.run(
        [decoder, "-q", "-p", str(cabinet_path)],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        reason = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"cabextract failed with status {result.returncode}: {reason}")
    return result.stdout


def member_name(info):
    name = info.orig_filename.replace("\\", "/")
    components = name.removesuffix("/").split("/")
    if any(part in ("", ".", "..") for part in components) or any(
        ord(char) < 32 or ord(char) == 127 or char == ":" for char in name
    ):
        raise ValueError(f"unsafe ZIP member name: {name!r}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise ValueError(f"symbolic link ZIP member: {name!r}")
    return name


def read_local_payload(stream, info, limit):
    stream.seek(info.header_offset)
    raw_header = stream.read(ZIP_LOCAL_HEADER.size)
    if len(raw_header) != ZIP_LOCAL_HEADER.size:
        raise ValueError("truncated ZIP local header")
    (
        signature,
        _version,
        flags,
        method,
        _time,
        _date,
        crc,
        compressed,
        size,
        name_size,
        extra_size,
    ) = ZIP_LOCAL_HEADER.unpack(raw_header)
    if signature != b"PK\x03\x04":
        raise ValueError("invalid ZIP local header")
    if (flags, method, crc, compressed, size) != (
        info.flag_bits,
        info.compress_type,
        info.CRC,
        info.compress_size,
        info.file_size,
    ):
        raise ValueError("ZIP local and central directory metadata differ")
    data_offset = stream.tell() + name_size + extra_size
    if data_offset + compressed > limit:
        raise ValueError("ZIP member overlaps the next archive record")
    encoding = "utf-8" if flags & 0x800 else "cp437"
    if stream.read(name_size) != info.orig_filename.encode(encoding):
        raise ValueError("ZIP local and central directory names differ")
    stream.seek(data_offset)
    data = stream.read(compressed)
    if len(data) != compressed:
        raise ValueError("truncated ZIP member payload")
    return data


def iter_zip(path):
    """Yield (name, data) for each file in central directory order.

    Supports the stored and XMem LZX entries used on the FM4 discs. The
    latter require cabextract on PATH. Input memory is bounded per entry.
    """
    with Path(path).open("rb") as stream, zipfile.ZipFile(stream) as archive:
        entries = archive.infolist()
        # ZipFile already applies any prefix relocation when finding the central directory.
        offsets = sorted(info.header_offset for info in entries)
        if len(offsets) != len(set(offsets)) or (
            offsets and not 0 <= offsets[0] <= offsets[-1] < archive.start_dir
        ):
            raise ValueError("overlapping ZIP local headers")
        limits = dict(zip(offsets, offsets[1:] + [archive.start_dir], strict=False))

        paths = {}
        normalized = []
        for info in entries:
            name = member_name(info)
            identity = name.removesuffix("/").casefold()
            if identity in paths:
                raise ValueError(f"duplicate ZIP member name: {name!r}")
            if info.flag_bits & ~0x800:
                raise ValueError(f"unsupported ZIP member flags: {info.flag_bits:#x}")
            if info.compress_type not in (zipfile.ZIP_STORED, XMEM_LZX):
                raise ValueError(
                    f"unsupported ZIP compression method: {info.compress_type}"
                )
            if max(info.compress_size, info.file_size) > MAX_CAB_FILE:
                raise ValueError("ZIP member exceeds the supported size")
            paths[identity] = name.endswith("/")
            normalized.append((name, info))
        for name, _ in normalized:
            parts = name.removesuffix("/").casefold().split("/")
            if any(
                paths.get("/".join(parts[:i])) is False for i in range(1, len(parts))
            ):
                raise ValueError(f"ZIP member descends from a file: {name!r}")

        decoder = shutil.which("cabextract")
        if decoder is None and any(info.compress_type == XMEM_LZX for info in entries):
            raise ValueError("cabextract on PATH is required for Forza ZIP method 21")
        with TemporaryDirectory(prefix="forza-lzx-") as directory:
            cabinet_path = Path(directory) / "stream.cab"
            for name, info in normalized:
                try:
                    payload = read_local_payload(
                        stream, info, limits[info.header_offset]
                    )
                    if info.compress_type == XMEM_LZX:
                        payload = decode_xmem(
                            payload, info.file_size, cabinet_path, decoder
                        )
                    if len(payload) != info.file_size:
                        raise ValueError("ZIP member size differs from the declaration")
                    if zlib.crc32(payload) != info.CRC:
                        raise ValueError("ZIP member CRC differs from the declaration")
                    if name.endswith("/"):
                        if payload:
                            raise ValueError("ZIP directory entry carries file data")
                    else:
                        yield name, payload
                except ValueError as error:
                    raise ValueError(f"{path}: {name}: {error}") from error


def read_zip(path):
    """Read all members of a car archive into a name-to-bytes mapping."""
    return dict(iter_zip(path))
