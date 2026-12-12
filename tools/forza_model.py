"""Big-endian FM4 carbin reader. Return compact draw calls in native axes."""

import struct
from dataclasses import dataclass

import numpy as np


@dataclass
class Mesh:
    section: str
    material: str
    positions: np.ndarray
    normals: np.ndarray
    uv: np.ndarray
    indices: np.ndarray


class Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.pos = 0

    def take(self, n):
        start = self.pos
        self.pos += n
        if n < 0 or self.pos > len(self.data):
            raise ValueError(f"carbin span outside file at {start:#x} ({n} bytes)")
        return self.data[start : self.pos]

    def word(self):
        return int.from_bytes(self.take(4), "big")

    def name(self, width):
        length = int.from_bytes(self.take(width), "big")
        if length > 512:
            raise ValueError(f"invalid carbin name at {self.pos:#x}")
        return bytes(self.take(length)).decode("ascii").rstrip("\0")

    def pool(self):
        count, stride = self.word(), self.word()
        if count and stride not in (28, 32):
            raise ValueError(f"unexpected vertex stride {stride} at {self.pos:#x}")
        return self.take(count * stride), stride

    def header(self):
        kind = self.word()
        if kind == 1:
            self.take(0x358)
            self.take(self.word() * 4)
            self.take(self.word() * 4 + 4)
        elif kind in (2, 3):
            if kind == 2:
                self.take(0x15C)
                self.take(self.word() * 140 + 4 + 0x340)
            else:
                self.take(0x398)
            for _ in range(2 * self.word()):
                self.take(4 * self.word())
            self.take(4)
        else:
            raise ValueError(f"unsupported carbin type {kind}")
        count = self.word()
        if count > 4096:
            raise ValueError("invalid carbin section count")
        return count

    def section(self, lod):
        if self.word() not in (2, 5):
            self.pos -= 4
        transform = np.frombuffer(self.take(36), ">f4").reshape(3, 3).astype("f4")
        self.take(28)
        self.take(16 * self.word() + 4)
        self.take(2 * self.word() + 12)
        section = self.name(1)
        self.take(4)
        low = self.pool()
        self.take(4)
        draws = []
        for _ in range(self.word()):
            self.take(5)
            uv = struct.unpack(">4f", self.take(16))
            self.take(52)
            material = self.name(4)
            level, mode = self.word(), self.word()
            self.take(60)
            count, width = self.word(), self.word()
            if width not in (2, 4):
                raise ValueError("invalid index width")
            data = self.take(count * width)
            self.take(4)
            if level == lod and count:
                draws.append((material, uv, mode, np.frombuffer(data, f">u{width}")))
        self.take(4)
        high = self.pool()
        self.take(9)
        self.take(self.word() * self.word() + 4)
        self.take(self.word() * self.word())
        if not draws:
            return
        pool, stride = low if lod else high
        if not pool:
            raise ValueError(f"missing pool for {section}")
        positions, normals, coords = vertices(pool, stride, transform)
        for material, uv, mode, raw in draws:
            tri = triangles(raw, mode)
            if not len(tri):
                continue
            if tri.max() >= len(positions):
                raise ValueError(f"index outside vertex pool for {section}/{material}")
            used, mapped = np.unique(tri, return_inverse=True)
            tex = coords[used] * np.array(uv[1::2], "f4") + np.array(uv[::2], "f4")
            yield Mesh(
                section,
                material,
                positions[used],
                normals[used],
                tex,
                mapped.reshape(-1, 3),
            )


def triangles(raw, mode):
    if mode == 6:
        # Restart resets parity. Degenerates consume parity but draw no face.
        cut = (
            (raw == 0xFFFFFF) | (raw == 0xFFFFFFFF)
            if raw.itemsize == 4
            else raw == 65535
        )
        start = np.maximum.accumulate(np.where(cut, np.arange(len(raw)) + 1, 0))
        ends = np.arange(2, len(raw))
        ends = ends[ends - start[2:] >= 2]
        reverse = (ends - start[ends]) % 2
        tris = np.column_stack(
            (raw[ends - 2 + reverse], raw[ends - 1 - reverse], raw[ends])
        )
    elif mode == 4:
        tris = raw.reshape(-1, 3)
    else:
        raise ValueError(f"unsupported topology {mode}")
    a, b, c = tris.T
    return tris[(a != b) & (b != c) & (a != c)]


def vertices(pool, stride, transform):
    words = np.frombuffer(pool, ">i2").reshape(-1, stride // 2)
    signed = np.maximum(words.astype("f4") / 32767, -1)
    xyz = signed[:, :3] * signed[:, 3:4]
    offset, lo, hi = transform
    # Bounds are shared by both pools. A rim alone may not reach tire bounds.
    pos = offset + (lo + hi) * 0.5 + xyz * (np.linalg.norm(hi - lo) * 0.5)
    uvs = words[:, 4:6].view(">u2").astype("f4") / 65535
    x, y, z, w = signed[:, 8:12].T
    normals = np.column_stack(
        (1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w))
    )
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    if not np.isfinite(pos).all() or (length < 1e-6).any():
        raise ValueError("invalid vertex attributes")
    return pos, normals / length, uvs


def decode(data, lod=0):
    reader = Reader(data)
    result = [mesh for _ in range(reader.header()) for mesh in reader.section(lod)]
    if reader.data[reader.pos :] != struct.pack(">II", 1, 0) * 3:
        raise ValueError("invalid carbin footer or unconsumed sections")
    return result
