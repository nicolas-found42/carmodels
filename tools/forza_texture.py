"""Xbox 360 XDS texture data and Forza Motorsport 4 static diffuse bindings."""

import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from struct import unpack_from
from xml.etree import ElementTree

from mcla_texture import tiled_offset

# Fetch format numbers include aliases with the same stored blocks and different
# sampler precision hints. Values describe texels per block side and bytes per block.
_FORMATS = {
    2: (1, 1, 0),
    6: (1, 4, 0),
    50: (1, 4, 0),
    18: (4, 8, 1),
    51: (4, 8, 1),
    19: (4, 16, 2),
    52: (4, 16, 2),
    20: (4, 16, 3),
    53: (4, 16, 3),
    59: (4, 8, 4),
    49: (4, 16, 5),
}
_HEADER_BYTES = 52
_PAGE_BYTES = 4096
_ENDIAN_XOR = (0, 1, 3, 2)


class TextureError(ValueError):
    """A texture or its material references exceed the supported format."""


@dataclass(frozen=True)
class TextureHeader:
    width: int
    height: int
    pitch: int
    format: int
    tiled: bool
    endian: int
    packed: bool
    base_page: int
    mip_page: int
    max_level: int


def header(data: bytes) -> TextureHeader:
    """Extract a 2D texture's Xenos fetch constant from its D3D resource."""
    if len(data) < _HEADER_BYTES:
        raise TextureError("truncated XDS header")
    if unpack_from(">2I", data) != (3, 1):
        raise TextureError("invalid XDS resource header")
    control, address, size, _, lod, storage = unpack_from(">6I", data, 28)
    if storage >> 9 & 3 != 1 or address & 0x400 or size >> 26:
        raise TextureError("XDS surface is not a single 2D texture")
    fmt = address & 63
    if fmt not in _FORMATS:
        raise TextureError(f"unsupported XDS format {fmt}")
    width, height = (size & 8191) + 1, (size >> 13 & 8191) + 1
    pitch = (control >> 22 & 511) * 32
    if pitch < width:
        raise TextureError("XDS pitch is narrower than the surface")
    return TextureHeader(
        width,
        height,
        pitch,
        fmt,
        bool(control >> 31),
        address >> 6 & 3,
        bool(storage & 0x800),
        address >> 12,
        storage >> 12,
        lod >> 6 & 15,
    )


def _ceil_div(value, divisor):
    return (value + divisor - 1) // divisor


def _align(value, multiple):
    return multiple * _ceil_div(value, multiple)


def _layout(tex, level):
    block, size, _ = _FORMATS[tex.format]
    width, height = max(1, tex.width >> level), max(1, tex.height >> level)
    log_width, log_height = (tex.width - 1).bit_length(), (tex.height - 1).bit_length()
    tail = max(0, min(log_width, log_height) - 4) if tex.packed else None
    if level < 0 or level > min(
        tex.max_level, max(tex.width, tex.height).bit_length() - 1
    ):
        raise TextureError("XDS mip level outside declared range")
    if level and not tex.mip_page and tail != 0:
        raise TextureError("XDS has no separate mip region")

    def storage_pitch(n):
        texels = tex.pitch if n == 0 else max(1, (1 << log_width) >> n)
        return _align(_ceil_div(texels, block), 32)

    def stride(n):
        texels = max(1, (1 << log_height) >> n)
        rows = _align(_ceil_div(texels, block), 32)
        row_bytes = storage_pitch(n) * size
        if not tex.tiled:
            row_bytes = _align(row_bytes, 256)
        return _align(rows * row_bytes, _PAGE_BYTES)

    offset = _PAGE_BYTES * tex.base_page
    region = 0
    if level and (tail != 0 or tex.mip_page):
        offset = _PAGE_BYTES * tex.mip_page
        region = level if tail is None else min(level, tail)
        offset += sum(stride(n) for n in range(1, region))
    dx = dy = 0
    if tail is not None and level >= tail:
        position = level - tail
        if position < 3:
            if log_width > log_height:
                dy = 16 >> position
            else:
                dx = 16 >> position
        elif log_width > log_height:
            dx = (1 << (log_width - tail)) >> (position - 2)
        else:
            dy = (1 << (log_height - tail)) >> (position - 2)
    return width, height, storage_pitch(region), offset, dx // block, dy // block


@lru_cache(maxsize=32)
def _addresses(columns, rows, pitch, dx, dy, size, tiled):
    # The same Xenos mapping used by our MCLA decoder broadcasts over the
    # two broadcast axes here. Bound the cache to retain common texture sizes.
    import numpy as np

    x = (np.arange(columns, dtype=np.int32) + dx)[None, :]
    y = (np.arange(rows, dtype=np.int32) + dy)[:, None]
    if tiled:
        return tiled_offset(x, y, pitch, size.bit_length() - 1)
    return y * _align(pitch * size, 256) + x * size


def decode(data: bytes, *, level: int = 0):
    """Return the requested XDS mip as a top-down RGBA Pillow image."""
    import numpy as np
    from PIL import Image

    tex = header(data)
    if not isinstance(level, int) or level < 0:
        raise TextureError("invalid XDS mip level")
    width, height, pitch, offset, dx, dy = _layout(tex, level)
    block, size, bcn = _FORMATS[tex.format]
    columns, rows = _ceil_div(width, block), _ceil_div(height, block)
    if columns + dx > pitch:
        raise TextureError("XDS blocks exceed the storage pitch")
    # Bound allocation by actual block data before building address arrays.
    if offset + columns * rows * size > len(data) - _HEADER_BYTES:
        raise TextureError("XDS mip data is truncated")
    addresses = _addresses(columns, rows, pitch, dx, dy, size, tex.tiled)
    endian = _ENDIAN_XOR[tex.endian]
    indices = (addresses[..., None] + np.arange(size, dtype=np.int32)) ^ endian
    if offset + int(indices.max()) >= len(data) - _HEADER_BYTES:
        raise TextureError("XDS tiled block exceeds the payload")
    payload = np.frombuffer(data, dtype=np.uint8, offset=_HEADER_BYTES + offset)
    linear = payload[indices]
    if size == 1:
        return Image.frombytes("L", (width, height), linear.tobytes()).convert("RGBA")
    if bcn == 0:
        # D3DFMT_A8R8G8B8, represented as BGRA after the fetch endian operation.
        return Image.frombytes(
            "RGBA", (width, height), linear[..., [2, 1, 0, 3]].tobytes()
        )
    mode = {4: "L", 5: "RGB"}.get(bcn, "RGBA")
    image = Image.frombytes(
        mode, (width, height), linear.tobytes(), "bcn", bcn, f"BC{bcn}"
    )
    return image.convert("RGBA") if mode != "RGBA" else image


# FM4's effects use the big-endian D3DX9 layout documented by ForzaStudio
# EVO's ShaderTextures. The material name names a technique, whose passes point
# to shaders. Register-set 3 in a pixel shader's constant table denotes samplers.
_EFFECT = b"\xa3\xd7\x01\x41"
_SHADER = re.compile(rb"\x10\x2a\x11[\x00\x01]")
_IDENTIFIER = re.compile(rb"[!\x23-\x7e]{1,64}\x00")
_PASS_END = b"\xff\xff\xff\xff"


def effect_samplers(data: bytes) -> dict[str, frozenset[str]]:
    """Map effect technique names to sampler names from its linked pixel shaders."""
    effect = data.find(_EFFECT, 16, 0x4000)
    if effect < 0 or effect % 4:
        return {}
    name_base, pass_base = effect + 12, effect + 28

    def word(at):
        return unpack_from(">I", data, at)[0]

    def name(at):
        match = (
            _IDENTIFIER.match(data, at)
            if 0 < at < len(data) and not data[at - 1]
            else None
        )
        return match[0][:-1].decode("ascii").casefold() if match else None

    shader_names = {}
    vertex_start = len(data)
    for match in _SHADER.finditer(data):
        at = match.start()
        if at % 4 or at + 20 > len(data):
            continue
        table = at + 4 + word(at + 16)
        if table + 20 > len(data) or word(table + 8) >> 16 < 0xFFFE:
            continue
        if match[0][-1] == 1:
            vertex_start = min(vertex_start, at)
            shader_names[at] = None
            continue
        count, table_offset = unpack_from(">II", data, table + 12)
        first = table + table_offset
        if first + count * 20 <= len(data):
            shader_names[at] = frozenset(
                sampler
                for entry in range(first, first + count * 20, 20)
                if unpack_from(">H", data, entry + 4)[0] == 3
                and (sampler := name(table + word(entry))) is not None
            )

    shader_starts = tuple(shader_names)

    def shader_at(point):
        index = bisect_right(shader_starts, point) - 1
        if index >= 0 and point < shader_starts[index] + 16:
            return shader_starts[index]
        return None

    @lru_cache(maxsize=None)
    def pass_samplers(offset):
        block = pass_base + offset
        if not offset or block + 12 > len(data):
            return None
        end = min(len(data) - 8, block + 256)
        for addr in range(block, end, 4):
            if data[addr : addr + 4] != _PASS_END:
                continue
            vertex = shader_at(pass_base + word(addr + 4))
            pixel = shader_at(pass_base + word(addr + 8))
            if pixel is not None and shader_names[pixel] is not None:
                return shader_names[pixel]
            if vertex is not None:
                return frozenset()
        return None

    techniques = {}
    for at in range(effect, vertex_start - 19, 4):
        technique = name(name_base + word(at))
        if technique is None:
            continue
        count, start = word(at + 4), name_base + word(at + 16)
        if not 1 <= count <= 8 or not effect <= start <= vertex_start - count * 20:
            continue
        samplers = set()
        for entry in range(start, start + count * 20, 20):
            if name(name_base + word(entry)) is None or word(entry + 4):
                break
            linked = pass_samplers(word(entry + 8))
            if linked is None:
                break
            samplers.update(linked)
        else:
            techniques.setdefault(technique, frozenset(samplers))
    return techniques


@dataclass(frozen=True)
class TextureBinding:
    scope: str
    path: str
    sampler: str
    data: bytes


@dataclass(frozen=True)
class _Definition:
    scope: str
    path: str
    flags: tuple[str, ...] = ()

    def applies(self, active):
        return all(
            (flag[1:] not in active) if flag.startswith("!") else (flag in active)
            for flag in self.flags
        )


# The game composites several shader layers. A glTF base color has one image,
# so prioritize dedicated color/coverage samplers over generic atlas texels.
_DIFFUSE_SAMPLERS = """
    undercarriagesampler bumperframesampler grille1sampler grille2sampler
    grille1diffusesampler grille2diffusesampler grille3diffusesampler
    custompaintbasesampler carbonfiberdiffusesampler cockpitwoodsampler
    enginediffusesampler brakediffusesampler wheeldiffusesampler badge2sampler
    exteriormetalsampler gaugesplasticsupersampler clothsupersampler
    cloth2supersampler cloth3supersampler headlinersupersampler headliner2supersampler
    mottledsampler mottled2sampler mottled3sampler cockpitinteriorhisampler
    customtreadsampler lightssampler basesampler numplatesampler
""".split()
_XML_SCOPES = {
    "%carfolder%": "car",
    "%sharedcarfolder%": "shared",
    "%wheelfolder%": "wheel",
}
_WHEEL_ATLAS_MATERIALS = {
    "rim",
    "inner_rim",
    "outer_rim",
    "blur_lip",
    "rim_bump_metal",
    "rim_bump_metal2",
}


def _texture_files(archive):
    return {path.casefold(): (path, data) for path, data in archive.items()}


def _texture_definitions(data):
    # This shipped file uses literal ampersands in the loadFlags attributes.
    fixed = re.sub(
        rb"&(?!amp;|quot;|apos;|lt;|gt;|#)",
        b"&amp;",
        data.lstrip(b"\xef\xbb\xbf \r\n\t"),
    )
    if b"<!DOCTYPE" in fixed or b"<!ENTITY" in fixed:
        raise TextureError("texture definition XML contains a DOCTYPE or entity")
    try:
        root = ElementTree.fromstring(fixed)
    except ElementTree.ParseError as error:
        raise TextureError("invalid shared texture definitions XML") from error
    if root.tag != "TextureDefinitions":
        raise TextureError("missing TextureDefinitions root")
    definitions = {}
    for sampler in root:
        key = sampler.tag.casefold()
        if key in definitions:
            raise TextureError(f"duplicate XDS sampler {sampler.tag}")
        rows = []
        for texture in sampler.findall("Texture"):
            scope = _XML_SCOPES.get(texture.get("searchPath", "").casefold())
            path = texture.get("value", "").replace("\\", "/")
            if scope is None or not path:
                raise TextureError(f"invalid texture definition for {sampler.tag}")
            flags = tuple(
                term.strip().casefold()
                for term in texture.get("loadFlags", "").split("&")
                if term.strip()
            )
            if any(
                flag.lstrip("!")
                not in {
                    "lod0",
                    "lod15",
                    "superlod",
                    "cockpit",
                    "carcommon",
                    "ingametextures",
                }
                for flag in flags
            ):
                raise TextureError(f"unknown load condition for {sampler.tag}")
            rows.append(_Definition(scope, path, flags))
        definitions[key] = tuple(rows)
    return definitions


class ShaderLibrary:
    """The shared FM4 shader metadata and texture byte sources, parsed once."""

    def __init__(self, shaders, shared):
        self.shared = _texture_files(shared)
        if "textures.xml" not in self.shared:
            raise TextureError("Shared.zip lacks textures.xml")
        self.definitions = _texture_definitions(self.shared["textures.xml"][1])
        self.techniques = {}
        self.superlod_techniques = {}

        def load_order(path):
            name = PurePosixPath(path).name.casefold()
            return not name.startswith("shaders_"), name

        for path in sorted(shaders, key=load_order):
            name = PurePosixPath(path).name.casefold()
            if not name.endswith(".fxobj") or any(
                suffix in name
                for suffix in ("_debug", "_16car", "_splitscreen", "_ui_")
            ):
                continue
            techniques = effect_samplers(shaders[path])
            target = (
                self.superlod_techniques
                if name.startswith("shaders_slod_")
                else self.techniques
            )
            for material, samplers in techniques.items():
                target.setdefault(material, samplers)
        if not self.techniques:
            raise TextureError("no valid Forza car shader techniques")

    def resolver(self, car, *, superlod=False, wheel=None, tire=None, base="nodamage"):
        return TextureResolver(self, car, superlod, wheel, tire, base)


class TextureResolver:
    def __init__(self, library, car, superlod, wheel, tire, base):
        self.base = base
        self.library = library
        self.superlod = superlod
        self.archives = {
            "car": _texture_files(car),
            "shared": library.shared,
            "wheel": _texture_files(wheel or {}),
            "tire": _texture_files(tire or {}),
        }

    def _bind(self, sampler, definition):
        if not definition.path.casefold().endswith(".xds"):
            return None
        item = self.archives[definition.scope].get(definition.path.casefold())
        if item is None:
            return None
        path, data = item
        return TextureBinding(definition.scope, path, sampler, data)

    def _lookup(self, sampler, active):
        for definition in self.library.definitions.get(sampler, ()):
            if definition.applies(active) and (
                binding := self._bind(sampler, definition)
            ):
                return binding
        return None

    def samplers(self, material, *, cockpit=False):
        """Native declared pixel-sampler names before static preview selection."""
        material = material.casefold()
        candidates = [f"cockpit_{material}", material] if cockpit else [material]
        for technique in candidates:
            if self.superlod and technique in self.library.superlod_techniques:
                return self.library.superlod_techniques[technique]
            if technique in self.library.techniques:
                return self.library.techniques[technique]
        return frozenset()

    def body_atlas(self, base, lod=0):
        suffix = "_s_lod0" if self.superlod else "" if lod else "_lod0"
        return self._bind("basesampler", _Definition("car", f"{base}{suffix}.xds"))

    def lookup(self, material, *, lod=0, cockpit=False):
        """Resolve a single texture for static base color, when one is available."""
        material = material.casefold()
        active = {"ingametextures", "carcommon"}
        active.add("superlod" if self.superlod else "lod15" if lod else "lod0")
        if cockpit:
            active.add("cockpit")

        samplers = self.samplers(material, cockpit=cockpit)
        if material in {"tread", "sidewall"}:
            sampler = f"{material}sampler"
            matches = [
                path
                for path in self.archives["tire"]
                if re.fullmatch(f"{material}[abc]_clr[.]xds", path)
            ]
            if len(matches) > 1:
                raise TextureError(f"ambiguous {material} maps in one tire archive")
            if matches and sampler in samplers:
                return self._bind(sampler, _Definition("tire", matches[0]))
        if material == "tire" and "blurtiresampler" in samplers and not self.superlod:
            return self._bind("blurtiresampler", _Definition("shared", "tireA0.xds"))
        if material in _WHEEL_ATLAS_MATERIALS | {"blur_rim"}:
            if self.superlod:
                sources = ("wheel_s_lod0.xds",)
            elif material == "blur_rim":
                sources = ("wheel0.xds", "wheel.xds")
            else:
                sources = ("wheel.xds",) if lod else ("wheel_lod0.xds", "wheel.xds")
            return next(
                (
                    binding
                    for path in sources
                    if (
                        binding := self._bind("basesampler", _Definition("wheel", path))
                    )
                ),
                None,
            )
        atlas = self._lookup("cockpitinteriorhisampler", active) if cockpit else None
        if atlas and material.startswith("interior"):
            return atlas
        for sampler in _DIFFUSE_SAMPLERS:
            if sampler not in samplers:
                continue
            if sampler == "basesampler":
                if atlas:
                    return atlas
                binding = self.body_atlas(self.base, lod)
            else:
                binding = self._lookup(sampler, active)
            if binding:
                return binding
        return atlas if atlas and samplers.intersection(_DIFFUSE_SAMPLERS) else None
