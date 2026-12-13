"""Static FM4 showroom profile. Geometry and UVs are native, PBR is a translation."""

import hashlib
import io
import json
import re
import struct
from pathlib import Path

import numpy as np
from forza_texture import decode

PROFILE = "fm4-xbox360-static-car-v1"
VARIANTS = "KHR_materials_variants"
LIMITS = [
    "Static LOD0 exterior and cockpit with stock-named panels. Alternate kits, lower LODs, damage and animation remain in native archives.",
    "Template sizing, base color, tire choice, shader response, glass and finishes are static interpretations. Stripe and secondary paint rules are not simulated.",
]


def stock(name):
    key = name.lower()
    if key in ("wheel", "damageglassrr") or key.endswith(
        ("race", "_max", "_mid", "up")
    ):
        return False
    return not re.fullmatch(
        r"(?:bumper[fr]|skirt[lr]|wing|hood|exhaust[lr]?)[b-z]", key
    ) or key in ("exhaustl", "exhaustr")


def finish(name, textured):
    """Return linear tint, alpha, metallic and roughness for the static viewer."""
    if name == "window":
        return [0.16, 0.24, 0.29], 0.39, 0.24, 0.13
    if name == "black_glass":
        return [0.012, 0.018, 0.025], 1, 0.28, 0.18
    if name in ("glass", "lights_glass") or name.startswith("detail_glass"):
        tint = {
            "detail_glass_red": [0.7, 0.01, 0.005],
            "detail_glass_amber": [1, 0.3, 0.01],
        }
        return tint.get(name, [0.8, 0.9, 1]), 0.34 if name in tint else 0.14, 0.16, 0.11
    if name.startswith("body"):
        return [1, 1, 1], 1, 0.26, 0.25
    if "chrome" in name or "mirror" in name:
        return [0.72, 0.74, 0.78], 1, 0.85, 0.18
    if "black" in name or "rubber" in name:
        return [0.016, 0.019, 0.021], 1, 0.05, 0.57
    if name in ("tread", "sidewall", "tire"):
        return [0.55] * 3 if textured else [0.025] * 3, 1, 0, 0.75
    metal = any(
        x in name for x in ("rim", "rotor", "caliper", "metal", "reflector", "wheel")
    )
    return (
        ([1, 1, 1] if textured else [0.45] * 3 if metal else [0.052] * 3),
        1,
        0.55 if metal else 0.05,
        0.32 if metal else 0.54,
    )


class Scene:
    def __init__(self, code, meta):
        self.meta = meta
        self.camouflage = code == "bun_warthog_10_slod"
        self.limits = LIMITS.copy()
        if self.camouflage:
            self.limits.append(
                "Embedded rims with H1 Alpha off-road tires fitted to measured centers. Original tread unverified."
            )
        self.bin = bytearray()
        self.maps = {}
        self.surfaces = {}
        self.doc = {
            "asset": {"version": "2.0", "generator": PROFILE},
            "scene": 0,
            "scenes": [{"name": code, "nodes": []}],
            "nodes": [],
            "meshes": [],
            "materials": [],
            "images": [],
            "textures": [],
            "bufferViews": [],
            "accessors": [],
            "extras": {
                "source_code": code,
                "source_profile": PROFILE,
                "claim_limits": self.limits,
                "native": meta,
            },
        }
        self.triangles = 0

    def append(self, table, value):
        items = self.doc[table]
        items.append(value)
        return len(items) - 1

    def view(self, data):
        start = len(self.bin)
        self.bin.extend(data)
        self.bin.extend(bytes(-len(self.bin) % 4))
        return self.append(
            "bufferViews", dict(buffer=0, byteOffset=start, byteLength=len(data))
        )

    def accessor(self, values, kind):
        dtype, component = "<f4", 5126
        if kind == "SCALAR":
            dtype, component = ("<u2", 5123) if values.max() < 65536 else ("<u4", 5125)
            values = values.ravel()
        acc = dict(
            type=kind,
            componentType=component,
            count=len(values),
            bufferView=self.view(values.astype(dtype, copy=False).tobytes()),
        )
        if kind == "VEC3":
            acc.update(min=values.min(0).tolist(), max=values.max(0).tolist())
        return self.append("accessors", acc)

    def texture(self, binding):
        key = (binding.scope, binding.path)
        if key not in self.maps:
            img = decode(binding.data)
            buf = io.BytesIO()
            img.save(buf, format="PNG", compress_level=4)
            image = self.append(
                "images",
                dict(
                    name=binding.path,
                    mimeType="image/png",
                    bufferView=self.view(buf.getvalue()),
                    extras=dict(
                        scope=binding.scope,
                        sha256=hashlib.sha256(binding.data).hexdigest(),
                    ),
                ),
            )
            self.maps[key] = self.append("textures", dict(source=image))
        return self.maps[key]

    def material(self, mesh, resolver, cockpit):
        name = mesh.material.lower()
        # Hoods, mirrors and A pillars in the cockpit file still use exterior paint.
        inside = cockpit and mesh.section.lower() in (
            "interior",
            "steering_wheel",
            "seatl",
            "seatr",
            "interior_cluster",
        )
        binding = resolver.lookup(name, cockpit=inside)
        if name in (
            "black",
            "glass",
            "window",
            "lights_glass",
            "black_glass",
            "defrost_lines",
        ) or name.startswith("detail_glass"):
            binding = None
        if name in ("body", "body_2") and not binding:
            binding = resolver.lookup("body")
        # The RF caliper of the 1957 Testa Rossa is labelled as lens glass.
        # Retain the authored slot, but keep the part opaque like the other corners.
        if mesh.section.lower().startswith("caliper") and name == "detail_glass_clear":
            name = "caliper"
        key = (
            name,
            binding.scope if binding else None,
            binding.path if binding else None,
        )
        if key in self.surfaces:
            return self.surfaces[key]
        rgb, alpha, metal, rough = finish(name, binding is not None)
        pbr = dict(
            baseColorFactor=rgb + [alpha], metallicFactor=metal, roughnessFactor=rough
        )
        mat = dict(name=mesh.material, pbrMetallicRoughness=pbr)
        if binding:
            pbr["baseColorTexture"] = dict(index=self.texture(binding))
            mat["extras"] = dict(sampler=binding.sampler, source=binding.path)
        if alpha < 1:
            mat.update(alphaMode="BLEND", doubleSided=True)
        elif binding and (name.endswith("_alpha") or name in ("badge", "liverybadge")):
            mat.update(alphaMode="MASK", alphaCutoff=0.5)
        mappings = []
        # Two Autovista techniques carry color directly, without a base map.
        if (
            name
            in ("body", "body_2", "body_3", "body_sh", "sagaris_paint", "bentley_paint")
            and "paint" in self.meta
        ):
            colors = [
                c
                for c in self.meta["factory_colors"]
                if not c["extras"]
                and (self.camouflage or c["base_texture"].lower() == "nodamage.tga")
            ]
            self.doc["extensionsUsed"] = [VARIANTS]
            self.doc["extensions"] = {
                VARIANTS: {
                    "variants": [
                        {
                            "name": f"Factory {c['sequence']} · #"
                            + bytes(c["srgb8"]).hex().upper()
                        }
                        for c in colors
                    ]
                }
            }
            for i, c in enumerate(colors):
                surface = dict(
                    pbr,
                    baseColorFactor=c["linear"] + [1],
                    metallicFactor=0.39 if c["metallic"] else 0.18,
                )
                variant = dict(mat, pbrMetallicRoughness=surface)
                if self.camouflage:
                    # The three Warthog atlases already contain the color and
                    # pattern. Multiplication by the swatch makes them black.
                    atlas = resolver.body_atlas(Path(c["base_texture"]).stem.lower())
                    if atlas is None:
                        raise ValueError("missing Warthog camouflage atlas")
                    surface["baseColorFactor"] = [1, 1, 1, 1]
                    surface["baseColorTexture"] = dict(index=self.texture(atlas))
                    variant["extras"] = dict(sampler=atlas.sampler, source=atlas.path)
                idx = self.append("materials", variant)
                mappings.append(dict(material=idx, variants=[i]))
            index = mappings[0]["material"]
        else:
            index = self.append("materials", mat)
        self.surfaces[key] = (index, mappings)
        return index, mappings

    def add(self, role, member, meshes, resolver, archive):
        groups = {}
        for mesh in meshes:
            material, mappings = self.material(mesh, resolver, role == "cockpit")
            attributes = dict(
                POSITION=self.accessor(mesh.positions, "VEC3"),
                NORMAL=self.accessor(mesh.normals, "VEC3"),
            )
            # Two untextured cockpit slots contain NaN UV transforms. Unused
            # texture coordinates are optional in glTF. Never drop a sampled UV.
            if np.isfinite(mesh.uv).all():
                attributes["TEXCOORD_0"] = self.accessor(mesh.uv, "VEC2")
            elif "baseColorTexture" in self.doc["materials"][material][
                "pbrMetallicRoughness"
            ] or mesh.material.lower() not in ("black", "glass"):
                raise ValueError(
                    f"non-finite texture coordinates for {member}/{mesh.section}"
                )
            primitive = dict(
                attributes=attributes,
                indices=self.accessor(mesh.indices, "SCALAR"),
                material=material,
                mode=4,
            )
            if mappings:
                primitive["extensions"] = {VARIANTS: {"mappings": mappings}}
            groups.setdefault(mesh.section, []).append(primitive)
            self.triangles += len(mesh.indices)
        for section, primitives in groups.items():
            name = f"{role}/{section}"
            idx = self.append("meshes", dict(name=name, primitives=primitives))
            node = self.append(
                "nodes",
                dict(
                    name=name,
                    mesh=idx,
                    extras=dict(archive=archive, member=member, section=section),
                ),
            )
            self.doc["scenes"][0]["nodes"].append(node)

    def encode(self):
        self.doc["buffers"] = [dict(byteLength=len(self.bin))]
        doc = json.dumps(self.doc, separators=(",", ":"), allow_nan=False).encode()
        doc += b" " * (-len(doc) % 4)
        return (
            struct.pack(
                "<4sIII4s", b"glTF", 2, 28 + len(doc) + len(self.bin), len(doc), b"JSON"
            )
            + doc
            + struct.pack("<I4s", len(self.bin), b"BIN\0")
            + self.bin
        )
