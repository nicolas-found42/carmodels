#!/usr/bin/env python3
"""Compile the dealership catalog from pinned original GLBs and independent edits."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import traceback

from bake_models import ROOT, bake_car
from dealership_models import prepare_edit, resolve_model, shared_models, valid_code
from import_forza import GAME as FM4_GAME, bake_pinned_preview
from import_mc3_catalogs import native_model

DEALERSHIP = ROOT / "dealership/dealership"
OUTPUT = ROOT / "dealership/public/dealership/cars.json"
# Spawned workers cost a few hundred milliseconds; small catalogs bake faster in-process.
PARALLEL_MIN = 16


def _bake(job):
    """Bake a resolved model while retaining errors in catalog order."""
    code, dealership, shared, textured = job
    try:
        path, relative, digest = resolve_model(dealership, code, shared)
        data = path.read_bytes()
        if textured and digest is not None and code.startswith("FM4_"):
            if (
                relative != f"public/{FM4_GAME}/previews/{path.name}"
                or code != "FM4_" + path.stem.upper()
            ):
                raise ValueError(
                    f"{code}: shared Forza model path differs from its identity"
                )
            baked = bake_pinned_preview(path.stem, data, digest)
        else:
            baked = bake_car(code, data, digest, source_mode=False)
        baked["source"]["glb"] = relative
        # Validation is complete before reducing the worker result. Textured rows use
        # their GLB directly; sending unused compact geometry through the pool wastes memory.
        return (
            {key: baked[key] for key in ("source", "triangleCount")}
            if textured
            else baked
        ), None
    except Exception as error:  # Re-raised at this entry's place in the catalog order.
        error.add_note("In the bake worker:\n" + traceback.format_exc().rstrip())
        return None, error


def _valid_prefix(catalog):
    """Entries before the first one `load_all` rejects without baking (code, duplicate, generated geometry)."""
    seen = set()
    for index, entry in enumerate(catalog):
        code = entry.get("code") if isinstance(entry, dict) else None
        if (
            not valid_code(code)
            or code in seen
            or "model" in entry
            or "silhouette" in entry
        ):
            return catalog[:index]
        seen.add(code)
    return catalog


def bake_all(dealership, catalog):
    """Baked models of the catalog's GLB entries, keyed by code; each bake reads only its own file."""
    shared = shared_models(dealership)
    jobs = [
        (
            entry["code"],
            dealership,
            {entry["code"]: shared[entry["code"]]} if entry["code"] in shared else {},
            entry.get("displayMode") == "textured-glb",
        )
        for entry in catalog
        if entry.get("displayMode") != "native-package"
    ]
    if len(jobs) < PARALLEL_MIN:
        return {job[0]: _bake(job) for job in jobs}
    with ProcessPoolExecutor(os.cpu_count() or 1) as pool:
        return {
            job[0]: result
            for job, result in zip(jobs, pool.map(_bake, jobs, chunksize=16))
        }


def load_all(dealership=DEALERSHIP):
    dealership = Path(dealership)
    catalog = json.loads((dealership / "catalog.json").read_text())
    if not isinstance(catalog, list) or not catalog:
        raise ValueError("Dealership catalog is empty or not an array")
    bakes = bake_all(dealership, _valid_prefix(catalog))
    cars, seen = [], set()
    for entry in catalog:
        code = entry.get("code") if isinstance(entry, dict) else None
        if not valid_code(code) or code in seen:
            raise ValueError("Dealership vehicle code is invalid or duplicated")
        if "model" in entry or "silhouette" in entry:
            raise ValueError(
                "Dealership catalog contains generated geometry; edit the model GLB instead"
            )
        seen.add(code)
        if entry.get("displayMode") == "native-package":
            cars.append({**entry, "model": native_model(entry, dealership)})
            continue
        baked, error = bakes[code]
        if error is not None:
            raise error
        baked["source"]["preset"] = "dealership"
        baked["source"].pop("originalModelSha256", None)
        baked["claimLimits"] = [
            "Editable dealership model. Original-game fidelity is documented in the source showcase.",
            "Surface tones and icon tint are illustrative; static geometry only.",
        ]
        if entry.get("displayMode") == "textured-glb":
            # Validate the edited static GLB with the same strict baker, but load its
            # actual texture maps in the viewer rather than the compact tone mesh.
            baked = {key: baked[key] for key in ("source", "triangleCount")}
            baked.update(
                schema=2,
                claimLimits=[
                    "Editable static model with its embedded textures; not original-game rendering fidelity.",
                    "Default GLB scene only; source identities and names retain their conversion limits.",
                ],
            )
            if entry.get("game") == "midnight-club-3-remix":
                native_model({**entry, "displayMode": "native-package"}, dealership)
                baked["claimLimits"] = entry.get("claimLimits", [])
        cars.append({**entry, "model": baked})
    return cars


def compiled_text(cars):
    return json.dumps(cars, indent=1) + "\n"


def check(dealership=DEALERSHIP, output=OUTPUT):
    """Check freshness without writing inputs, output or temporary files."""
    expected = compiled_text(load_all(dealership))
    output = Path(output)
    if not output.is_file() or output.read_text() != expected:
        raise ValueError(
            "Dealership display data is stale; run python3 tools/build_dealership.py"
        )


def build(dealership=DEALERSHIP, output=OUTPUT):
    output = Path(output)
    public = ROOT / "dealership/public"
    sites = {public, Path(dealership).resolve().parent / "public"}
    protected_paths = [ROOT / "games", public / "models.json", Path(dealership)]
    for site in sites:
        protected_paths.append(site / "models.json")
        if site.is_dir():
            protected_paths.extend(
                path
                for path in site.iterdir()
                if path.is_dir() and path.name != "dealership"
            )
    for protected in protected_paths:
        if (
            output.resolve() == protected.resolve()
            or protected.resolve() in output.resolve().parents
        ):
            raise ValueError(
                "Dealership build output must not replace source or editable model files"
            )
    cars = load_all(dealership)
    text = compiled_text(cars)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".json.tmp")
    try:
        temporary.write_text(text)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return cars


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dealership", type=Path, default=DEALERSHIP)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--check",
        action="store_true",
        help="Fail on stale compiled data; write nothing",
    )
    action.add_argument(
        "--prepare-edit",
        metavar="CODE",
        help="Create an independent copy for editing, preserving any existing edit",
    )
    args = parser.parse_args()
    if args.prepare_edit is not None:
        try:
            print(prepare_edit(args.dealership, args.prepare_edit))
        except (ValueError, OSError) as error:
            parser.exit(1, f"{error}\n")
    elif args.check:
        try:
            check(args.dealership, args.output)
        except (ValueError, OSError) as error:
            parser.exit(1, f"{error}\n")
        print(
            "PASS dealership freshness: compiled data matches current models and catalog"
        )
    else:
        cars = build(args.dealership, args.output)
        print(
            f"{len(cars)} dealership entries -> {args.output}; existing assets preserved"
        )
