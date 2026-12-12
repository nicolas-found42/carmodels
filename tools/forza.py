"""Reproduce the Forza Motorsport 4 model library from both discs."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from forza_glb import PROFILE, Scene, stock
from forza_model import decode
from forza_names import read_names
from forza_texture import ShaderLibrary
from forza_wheels import assemble_wheels, read_stock
from forza_zip import iter_zip

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "games/forza-4/cars"
MEDIA = SOURCE / "disc1/Media"
CACHE = ROOT / ".scratch/fm4/unpacked"
PUBLIC = ROOT / "dealership/public/forza-4"


def set_cache(path):
    global CACHE
    CACHE = path
    wheel.cache_clear()
    library.cache_clear()


def archives():
    packs = sorted((SOURCE / "disc2/Media/DLCZips").glob("000*_pri_65.zip"))
    single = [
        p
        for folder in ["cars", "wheels"]
        for p in sorted((MEDIA / folder).iterdir())
        if p.suffix.lower() == ".zip" and p.name.lower() != "driver.zip"
    ]
    return packs + single


def relative(path, name):
    if path.parent.name == "DLCZips":
        prefix, kind, code, file = name.split("/", 3)
        if prefix.lower() != "media" or kind.lower() not in ("cars", "wheels"):
            raise ValueError("unexpected DLC member")
    else:
        kind, code, file = path.parent.name, path.stem, name
    return Path(kind.lower(), code.lower(), file.lower())


def unpack(path):
    result = {}
    for name, data in iter_zip(path):
        key = relative(path, name)
        dest = CACHE / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Some identical wheel packages ship on both discs. Exclusive creation
        # prevents one copy overwriting the other, including under parallelism.
        try:
            with dest.open("xb") as stream:
                stream.write(data)
        except FileExistsError:
            pass
        result[str(key)] = hashlib.sha256(data).hexdigest()
    return result


def extract():
    inventory = {}
    expected = {}
    with ThreadPoolExecutor(10) as pool:
        paths = archives()
        for path, entries in zip(paths, pool.map(unpack, paths), strict=True):
            inventory[str(path.relative_to(SOURCE))] = entries
            for name, digest in entries.items():
                if expected.setdefault(name, digest) != digest:
                    raise ValueError(f"conflicting Forza member {name}")
    for name, digest in expected.items():
        if hashlib.sha256((CACHE / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"unpacked file differs: {name}")
    (CACHE / "manifest.json").write_text(json.dumps(inventory, indent=2) + "\n")
    print(
        "Verified",
        len(inventory),
        "vehicle and wheel archives,",
        sum(map(len, inventory.values())),
        "members,",
        len(expected),
        "distinct paths",
        flush=True,
    )


def files(path):
    return {
        p.relative_to(path).as_posix().lower(): p.read_bytes()
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


@lru_cache(maxsize=4)
def wheel(code):
    if not re.fullmatch("[a-z0-9_]+", code):
        raise ValueError("invalid wheel code")
    return files(CACHE / "wheels" / code)


@lru_cache(maxsize=1)
def library():
    return ShaderLibrary(files(MEDIA / "Shaders/Cars"), files(CACHE / "cars/shared"))


def build(code, meta, spec):
    base = code.removesuffix("_slod")
    slod = code != base
    car = files(CACHE / "cars" / code)
    body = base + ("_s" if slod else "") + "_lod0.carbin"
    cockpit = base + "_cockpit" + ("_s" if slod else "") + ".carbin"
    parts = assemble_wheels(code, car, wheel, spec)
    rims = next((p.assets for p in parts if p.role.startswith("rim_")), {})
    tires = next((p.assets for p in parts if p.role.startswith("tire_")), {})
    atlas = Path(meta["factory_colors"][0]["base_texture"]).stem.lower()
    if slod:
        atlas = "nodamage"
    if atlas + ("_s" if slod else "") + "_lod0.xds" not in car:
        raise ValueError(f"missing factory atlas for {code}")
    resolver = library().resolver(
        car, superlod=slod, wheel=rims, tire=tires, base=atlas
    )
    scene = Scene(code, meta)
    for role, key in (("exterior", body), ("cockpit", cockpit)):
        meshes = [m for m in decode(car[key]) if stock(m.section)]
        if not meshes or (
            role == "exterior" and not any(m.section.lower() == "body" for m in meshes)
        ):
            raise ValueError(f"missing {role} geometry in {key}")
        scene.add(role, key, meshes, resolver, code)
    for part in parts:
        scene.add(part.role, part.member, part.meshes, resolver, part.archive)
    data = scene.encode()
    info = dict(
        code=code,
        display_name=meta["display_name"] + (" (Autovista)" if slod else ""),
        year=meta["year"],
        file=f"previews/{code}.glb",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        records=[],
        asset_kind="glb",
        source_profile=PROFILE,
        source_variant="autovista" if slod else "stock",
        claim_limits=scene.limits,
        triangles=scene.triangles,
        images=len(scene.maps),
        body_sha256=hashlib.sha256(car[body]).hexdigest(),
        cockpit_sha256=hashlib.sha256(car[cockpit]).hexdigest(),
    )
    return data, info


def convert(args):
    code, meta, spec, dest, check = args
    try:
        data, row = build(code, meta, spec)
        path = dest / row["file"]
        if check:
            if path.read_bytes() != data:
                raise ValueError("GLB differs from rederivation")
        else:
            path.write_bytes(data)
        return row
    except Exception as error:
        raise ValueError(f"failed to convert {code}: {error}") from error


def jobs(dest, check):
    names = read_names(SOURCE)
    specs = read_stock(MEDIA / "db/gamedb.slt")
    codes = sorted(
        p.name for p in (CACHE / "cars").iterdir() if p.name not in ("driver", "shared")
    )
    if (
        len(codes) != 526
        or sum(c.endswith("_slod") for c in codes) != 25
        or {x.removesuffix("_slod") for x in codes} != names.keys()
        or len(names) != 503
    ):
        raise ValueError("incomplete Forza car inventory")
    for code in codes:
        base = code.removesuffix("_slod")
        yield code, names[base], specs.get(base), dest, check


def catalog(dest, check):
    if not check:
        (dest / "previews").mkdir(parents=True)
    with ProcessPoolExecutor(
        min(10, os.cpu_count() or 1), initializer=set_cache, initargs=(CACHE,)
    ) as pool:
        rows = list(pool.map(convert, jobs(dest, check)))
    verify_rows(rows, dest, check)


def verify_rows(rows, dest, check):
    if len({r["body_sha256"] for r in rows}) != len(rows):
        raise ValueError("duplicate exterior model")
    expected = {r["file"] for r in rows}
    if {
        p.relative_to(dest).as_posix() for p in (dest / "previews").iterdir()
    } != expected:
        raise ValueError("unexpected or missing Forza preview")
    manifest = (SOURCE / "index.json").read_bytes()
    index = (
        json.dumps(
            dict(
                schema=1,
                discs=json.loads(manifest)["discs"],
                resource_manifest_sha256=hashlib.sha256(manifest).hexdigest(),
                cars=rows,
            ),
            indent=1,
        )
        + "\n"
    )
    path = dest / "index.json"
    if check:
        if path.read_text() != index:
            raise ValueError("Forza catalog differs from rederivation")
    else:
        path.write_text(index)
    print(
        "Forza Motorsport 4:",
        len(rows),
        "models,",
        sum(r["triangles"] for r in rows),
        "triangles,",
        sum(r["images"] for r in rows),
        "embedded images",
    )


def install(staged, target, refresh):
    if target.is_symlink():
        raise ValueError("linked Forza source folder")
    if not target.exists():
        staged.rename(target)
        return
    if not refresh:
        raise ValueError("source exists, use --check or --refresh")
    from import_forza import source_path, validate_preview

    old = json.loads((target / "index.json").read_text())["cars"]
    expected = {"index.json", "previews"}
    for row in old:
        validate_preview(row, source_path(row, target).read_bytes())
        expected.add(row["file"])
    if {p.relative_to(target).as_posix() for p in target.rglob("*")} != expected:
        raise ValueError("unmanaged files in Forza source folder")
    previous = staged.parent / "previous"
    target.rename(previous)
    try:
        staged.rename(target)
    except BaseException:
        previous.rename(target)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    (ROOT / ".scratch").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".scratch", prefix="fm4-") as temp:
        set_cache(Path(temp))
        extract()
        if args.check:
            catalog(PUBLIC, True)
        else:
            staged = CACHE / "new"
            catalog(staged, False)
            install(staged, PUBLIC, args.refresh)


if __name__ == "__main__":
    main()
