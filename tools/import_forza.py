#!/usr/bin/env python3
"""Register Forza Motorsport 4 static GLBs in the editable dealership."""

import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys
import tempfile

from bake_models import ROOT, read_glb
from dealership_models import model_override, previous_shared_model, shared_record
from model_png import validate_png

GAME = "forza-4"
LABEL = "Forza Motorsport 4"
PROFILE = "fm4-xbox360-static-car-v1"
VARIANTS = ("stock", "autovista", "traffic")
DEALERSHIP = ROOT / "dealership/dealership"
LIMITS = [
    "Static showroom assembly. Original runtime shading and animation are unverified."
]


def source_path(row, source):
    code = row.get("code")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]+", code):
        raise ValueError("Invalid Forza model code")
    name = row.get("display_name", code)
    year = row.get("year")
    limits = row.get("claim_limits", LIMITS)
    if (
        not isinstance(name, str)
        or not name.strip()
        or (year is not None and (type(year) is not int or not 1000 <= year <= 9999))
        or row.get("asset_kind", "glb") != "glb"
        or row.get("source_profile", PROFILE) != PROFILE
        or row.get("source_variant", "stock") not in VARIANTS
        or row.get("records") != []
        or not isinstance(limits, list)
        or not all(isinstance(limit, str) and limit.strip() for limit in limits)
    ):
        raise ValueError(f"{code}: invalid Forza catalog metadata")
    if row.get("file") != f"previews/{code}.glb":
        raise ValueError(f"{code}: Forza source path differs from its identity")
    path = source / row["file"]
    if path.resolve() != path.absolute() or not path.is_file():
        raise ValueError(f"{code}: Forza source is missing or linked")
    return path


def validate_preview(row, data):
    code = row["code"]
    if type(row.get("bytes")) is not int or len(data) != row["bytes"]:
        raise ValueError(f"{code}: Forza GLB size differs from the index")
    if hashlib.sha256(data).hexdigest() != row.get("sha256"):
        raise ValueError(f"{code}: Forza GLB hash differs from the index")
    _validated_metadata(code, data, row["sha256"])


def _preview_document(code, data):
    doc, binary = read_glb(data)
    extras = doc.get("extras", {})
    if extras.get("source_code") != code or extras.get("source_profile") != PROFILE:
        raise ValueError(f"{code}: Forza GLB identity differs from the index")
    scene = doc.get("scene")
    if type(scene) is not int or not 0 <= scene < len(doc.get("scenes", [])):
        raise ValueError(f"{code}: Forza GLB must have a default scene")
    return doc, binary


def _indexed(table, index, label):
    if type(index) is not int or not 0 <= index < len(table):
        raise ValueError(f"Invalid Forza {label} index")
    return table[index]


def _view_bytes(doc, binary):
    """Check the exporter’s contiguous, four-byte-aligned buffer layout."""
    binary = memoryview(binary)
    end = 0
    views = []
    for view in doc["bufferViews"]:
        offset, length = view.get("byteOffset"), view.get("byteLength")
        if (
            view.get("buffer") != 0
            or "byteStride" in view
            or type(offset) is not int
            or type(length) is not int
            or offset != ((end + 3) & ~3)
            or length <= 0
            or offset + length > len(binary)
        ):
            raise ValueError("Invalid Forza GLB buffer bounds or alignment")
        end = offset + length
        views.append(binary[offset:end])
    if ((end + 3) & ~3) != len(binary):
        raise ValueError("Forza GLB buffer layout does not cover BIN")
    return views


def _accessor(doc, views, index, kind):
    accessor = _indexed(doc["accessors"], index, "accessor")
    component = accessor.get("componentType")
    code = (
        {5121: "B", 5123: "H", 5125: "I"}.get(component)
        if kind == "SCALAR"
        else ("f" if component == 5126 else None)
    )
    count = accessor.get("count")
    view = _indexed(views, accessor.get("bufferView"), "buffer view")
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3}[kind]
    if (
        not code
        or accessor.get("type") != kind
        or type(count) is not int
        or not 0 < count <= 1_000_000
        or any(key in accessor for key in ("sparse", "normalized", "byteOffset"))
        or len(view) != count * width * struct.calcsize("<" + code)
    ):
        raise ValueError("Invalid Forza GLB accessor")
    values = array(code)
    values.frombytes(view)
    if sys.byteorder != "little":
        values.byteswap()
    if code == "f" and not all(map(math.isfinite, values)):
        raise ValueError("Non-finite Forza GLB attribute")
    if kind == "VEC3":
        axes = [values[axis::3] for axis in range(3)]
        if accessor.get("min") != [min(axis) for axis in axes] or accessor.get(
            "max"
        ) != [max(axis) for axis in axes]:
            raise ValueError("Forza GLB accessor bounds differ from coordinates")
    return count, values


_VARIANTS = "KHR_materials_variants"


def _materials(doc, views):
    images = doc.get("images", [])
    for image in images:
        if "uri" in image or image.get("mimeType") != "image/png":
            raise ValueError("Forza GLB requires embedded PNG images")
        validate_png(_indexed(views, image.get("bufferView"), "image buffer view"))
    textures = doc.get("textures", [])
    for texture in textures:
        _indexed(images, texture.get("source"), "image")
    materials = doc["materials"]
    for material in materials:
        pbr = material["pbrMetallicRoughness"]
        color = pbr.get("baseColorFactor")
        if (
            not isinstance(color, list)
            or len(color) != 4
            or any(
                type(v) not in (int, float) or not 0 <= v <= 1
                for v in (*color, pbr.get("metallicFactor"), pbr.get("roughnessFactor"))
            )
            or material.get("alphaMode", "OPAQUE") not in ("OPAQUE", "MASK", "BLEND")
        ):
            raise ValueError("Invalid Forza GLB material")
        if "baseColorTexture" in pbr:
            texture = pbr["baseColorTexture"]
            if set(texture) != {"index"}:
                raise ValueError("Unsupported Forza GLB texture binding")
            _indexed(textures, texture["index"], "texture")

    extensions = doc.get("extensions", {})
    used = doc.get("extensionsUsed", [])
    if not extensions and not used:
        return materials, []
    if set(extensions) != {_VARIANTS} or used != [_VARIANTS]:
        raise ValueError("Unsupported Forza GLB extension")
    variants = extensions[_VARIANTS].get("variants")
    if not variants or any(
        not isinstance(v.get("name"), str) or not v["name"].strip() for v in variants
    ):
        raise ValueError("Invalid Forza GLB variants")
    return materials, variants


def _triangles(primitive, doc, views, materials, variants):
    if primitive.get("mode", 4) != 4 or "targets" in primitive:
        raise ValueError("Forza GLB requires static triangles")
    attrs = primitive["attributes"]
    if set(attrs) not in ({"POSITION", "NORMAL", "TEXCOORD_0"}, {"POSITION", "NORMAL"}):
        raise ValueError("Invalid Forza GLB vertex attributes")
    vertices, _ = _accessor(doc, views, attrs["POSITION"], "VEC3")
    normal_count, normals = _accessor(doc, views, attrs["NORMAL"], "VEC3")
    index_count, indices = _accessor(doc, views, primitive.get("indices"), "SCALAR")
    if normal_count != vertices or index_count % 3 or max(indices) >= vertices:
        raise ValueError("Forza GLB mesh attribute/index mismatch")
    if any(
        x == y == z == 0
        for x, y, z in zip(normals[::3], normals[1::3], normals[2::3], strict=True)
    ):
        raise ValueError("Forza GLB normal is zero")
    uv = "TEXCOORD_0" in attrs
    if uv and _accessor(doc, views, attrs["TEXCOORD_0"], "VEC2")[0] != vertices:
        raise ValueError("Forza GLB UV count differs")
    indexes = [primitive.get("material")]
    if extensions := primitive.get("extensions"):
        if set(extensions) != {_VARIANTS} or not variants:
            raise ValueError("Invalid Forza GLB variant extension")
        mappings = extensions[_VARIANTS].get("mappings")
        if not isinstance(mappings, list) or not mappings:
            raise ValueError("Missing Forza GLB variant mappings")
        seen = set()
        for mapping in mappings:
            indexes.append(mapping["material"])
            mapped = mapping.get("variants")
            if not isinstance(mapped, list) or not mapped:
                raise ValueError("Empty Forza GLB variant mapping")
            for variant in mapped:
                _indexed(variants, variant, "variant")
                if variant in seen:
                    raise ValueError("Duplicate Forza GLB variant mapping")
                seen.add(variant)
    for index in indexes:
        material = _indexed(materials, index, "material")
        if not uv and "baseColorTexture" in material["pbrMetallicRoughness"]:
            raise ValueError("Forza GLB textured material requires UVs")
    return index_count // 3


def bake_pinned_preview(code, data, digest):
    """Validate the static exporter profile and emit metadata for direct GLB display."""
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{code}: model GLB differs from manifest pin")
    return _validated_metadata(code, data, digest)


def _validated_metadata(code, data, digest):
    doc, binary = _preview_document(code, data)
    if (
        doc.get("asset") != {"version": "2.0", "generator": PROFILE}
        or doc.get("buffers") != [{"byteLength": len(binary)}]
        or any(doc.get(key) for key in ("skins", "animations", "extensionsRequired"))
        or doc["scene"] != 0
        or len(doc["scenes"]) != 1
        or not doc["nodes"]
        or len(doc["nodes"]) > 10_000
        or doc["scenes"][0].get("nodes") != list(range(len(doc["nodes"])))
        or len(doc["meshes"]) != len(doc["nodes"])
        or struct.unpack_from("<I", data, 12)[0] % 4
    ):
        raise ValueError("Unsupported Forza static GLB scene layout")
    views = _view_bytes(doc, binary)
    materials, variants = _materials(doc, views)
    count = 0
    for index, node in enumerate(doc["nodes"]):
        if set(node) - {"name", "mesh", "extras"} or node.get("mesh") != index:
            raise ValueError("Unsupported Forza static GLB node layout")
        if {"sourceNames", "geometryRecord"} & node.get("extras", {}).keys():
            raise ValueError("Forza GLB contains unrelated source geometry records")
        primitives = doc["meshes"][index]["primitives"]
        if not primitives:
            raise ValueError("Forza GLB mesh is empty")
        count += sum(_triangles(p, doc, views, materials, variants) for p in primitives)
    return {
        "triangleCount": count,
        "source": {
            "glb": f"public/{GAME}/previews/{code}.glb",
            "sha256": digest,
            "scene": 0,
            "preset": "dealership",
            "nodes": [
                {"node": index, "record": None, "names": []}
                for index in range(len(doc["nodes"]))
            ],
        },
    }


def entry_for(row):
    code = row["code"]
    variant = row.get("source_variant", "stock")
    return dict(
        code="FM4_" + code.upper(),
        name=row.get("display_name", code),
        year=row.get("year"),
        game=GAME,
        gameLabel=LABEL,
        sourceCode=code,
        sourceCollection=variant,
        sourceVariant=variant,
        displayMode="textured-glb",
        bodyStyle="unknown",
        group=variant.upper(),
        topSpeed=None,
        bhp=None,
        kg=None,
        agility=None,
        accel=None,
        speed=None,
        weight=None,
        liveries=[],
        paint=None,
        sound=None,
        claimLimits=row.get("claim_limits", LIMITS),
    )


def _read_metadata(path):
    if path.resolve() != path.absolute() or not path.is_file():
        raise ValueError(f"Missing or linked catalog file: {path}")
    data = path.read_bytes()
    return json.loads(data), hashlib.sha256(data).hexdigest()


def import_cars(dealership=DEALERSHIP, *, upgrade_unedited=False):
    """Preflight all published models, then register shared pins and keep independent edits."""
    dealership = Path(dealership).absolute()
    source = dealership.parent / "public" / GAME
    index_path = source / "index.json"
    catalog_path = dealership / "catalog.json"
    origins_path = dealership / "origins.json"
    index, _ = _read_metadata(index_path)
    catalog, catalog_hash = _read_metadata(catalog_path)
    origins, origins_hash = _read_metadata(origins_path)
    rows = index.get("cars")
    if index.get("schema") != 1 or not isinstance(rows, list) or not rows:
        raise ValueError("Forza source index must use schema 1 and contain cars")
    if (
        not isinstance(catalog, list)
        or origins.get("schema") != 1
        or not isinstance(origins.get("cars"), list)
    ):
        raise ValueError("Invalid dealership catalog or origins")
    existing = {row["code"]: row for row in catalog}
    by_origin = {row["code"]: row for row in origins["cars"]}
    if len(existing) != len(catalog) or len(by_origin) != len(origins["cars"]):
        raise ValueError("Duplicate dealership catalog or origin code")

    seen, count = set(), 0
    with tempfile.TemporaryDirectory(
        prefix=".fm4-import-", dir=dealership.parent
    ) as temporary:
        stage = Path(temporary)
        refresh = []
        for row in rows:
            path = source_path(row, source)
            data = path.read_bytes()
            validate_preview(row, data)
            entry = entry_for(row)
            code = entry["code"]
            if code in seen:
                raise ValueError(f"{code}: duplicate Forza dealership code")
            seen.add(code)
            target = dealership / "models" / f"{code}.glb"
            has_override = model_override(target)
            pin = shared_record(dealership, GAME, source, path, row["sha256"])
            record = {"game": GAME, "code": row["code"], **pin}
            if code not in existing:
                if code in by_origin or has_override:
                    raise ValueError(
                        f"{code}: uncatalogued dealership entry or model exists"
                    )
                catalog.append(entry)
                origins["cars"].append(
                    {"code": code, "initialSource": record, "sharedModel": pin}
                )
            else:
                old = existing[code]
                origin = by_origin.get(code, {})
                previous = origin.get("latestSource", origin.get("initialSource", {}))
                if (
                    old.get("game") != GAME
                    or old.get("sourceCode") != row["code"]
                    or previous.get("game") != GAME
                    or previous.get("code") != row["code"]
                ):
                    raise ValueError(f"{code}: existing dealership identity conflicts")
                previous_hash = previous_shared_model(origin, previous["sha256"])
                if pin == origin["sharedModel"]:
                    continue
                if not upgrade_unedited:
                    raise ValueError(
                        f"{code}: source edition changed; use --upgrade-unedited"
                    )
                if has_override:
                    with target.open("rb") as stream:
                        working_hash = hashlib.file_digest(stream, "sha256").hexdigest()
                    if working_hash == previous_hash:
                        staged = stage / target.name
                        staged.write_bytes(data)
                        refresh.append((target, staged, working_hash))
                origin["sharedModel"] = pin
                origin["latestSource"] = record
                origin.setdefault("sourceUpgrades", []).append(
                    {"fromSha256": previous_hash, "toSha256": pin["sha256"]}
                )
            count += 1
        if count:
            documents = [
                (origins_path, origins, origins_hash),
                (catalog_path, catalog, catalog_hash),
            ]
            commit_import(stage, documents, refresh)
    return count


def commit_import(stage, documents, refresh):
    updates = list(refresh)
    for target, document, original_hash in documents:
        staged = stage / target.name
        staged.write_text(json.dumps(document, indent=1) + "\n")
        updates.append((target, staged, original_hash))

    installed = []
    try:
        for target, staged, expected_hash in updates:
            backup = stage / (target.name + ".previous")
            data = target.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected_hash:
                raise ValueError(
                    f"Dealership file changed during import: {target.name}"
                )
            backup.write_bytes(data)
            staged.replace(target)
            installed.append((target, backup))
    except BaseException:
        for target, backup in reversed(installed):
            backup.replace(target)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=DEALERSHIP)
    parser.add_argument("--upgrade-unedited", action="store_true")
    args = parser.parse_args()
    try:
        count = import_cars(args.destination, upgrade_unedited=args.upgrade_unedited)
    except (ValueError, OSError, TypeError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Registered {count} Forza Motorsport 4 dealership editions")
