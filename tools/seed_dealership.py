#!/usr/bin/env python3
"""Seed dealership metadata and its model sources without overwriting an existing dealership."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from bake_models import ROOT, load_source_model
from dealership_models import shared_record
from showcase_metadata import load_source_metadata

DEALERSHIP = ROOT / "dealership/dealership"


def seed(destination=DEALERSHIP):
    destination = Path(destination)
    if destination.exists():
        return False  # Check before reading source files or touching existing files.
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".dealership-fork-", dir=destination.parent
    ) as temp:
        staged = Path(temp) / "dealership"
        models = staged / "models"
        models.mkdir(parents=True)
        cars = load_source_metadata()
        origins = []
        for car in cars:
            code = car["code"]
            initial = load_source_model(
                code
            )  # Verify source identity and manifest pin first.
            original = ROOT / f"dealership/public/ford-racing-2/{code}.glb"
            origin = {"code": code, "initialSource": initial["source"]}
            digest = initial["source"]["sha256"]
            if shared := shared_record(
                destination, "ford-racing-2", original.parent, original, digest
            ):
                origin["sharedModel"] = shared
            else:
                copy = models / f"{code}.glb"
                shutil.copyfile(original, copy)
                if hashlib.sha256(copy.read_bytes()).hexdigest() != digest:
                    raise ValueError(f"{code}: dealership fork differs from source")
            origins.append(origin)
        (staged / "catalog.json").write_text(json.dumps(cars, indent=1) + "\n")
        (staged / "origins.json").write_text(
            json.dumps({"schema": 1, "cars": origins}, indent=1) + "\n"
        )
        staged.rename(destination)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=DEALERSHIP)
    args = parser.parse_args()
    created = seed(args.destination)
    print(
        f"{'Created independent dealership' if created else 'Preserved existing dealership; no files changed'}: {args.destination}"
    )
