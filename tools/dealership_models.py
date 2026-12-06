"""Resolve dealership GLBs from an independent override or a pinned shared source."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def valid_code(code):
    return isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]+", code) is not None


def shared_models(dealership):
    origins = Path(dealership) / "origins.json"
    if not origins.exists():
        return {}
    shared = {}
    for row in json.loads(origins.read_text())["cars"]:
        code = row["code"]
        if "sharedModel" in row:
            if not valid_code(code) or code in shared:
                raise ValueError(f"{code}: invalid or repeated shared model origin")
            shared[code] = row["sharedModel"]
    return shared


def shared_record(dealership, game, source, path, sha256):
    """Create a shared pin only for the game's canonical published source folder."""
    site = Path(dealership).resolve().parent
    canonical = site / "public" / game
    path = Path(path).resolve()
    if Path(source).resolve() != canonical or not path.is_relative_to(canonical):
        return None
    name = path.relative_to(site).as_posix()
    record = {"glb": name, "sha256": sha256}
    shared_model_pin(path.stem, record)
    return record


def model_override(target):
    """Return whether a local model exists after rejecting linked or non-file paths."""
    if target.parent.is_symlink():
        raise ValueError(
            f"{target.stem}: dealership model directory must be independent"
        )
    try:
        entry = target.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise ValueError(f"{target.stem}: dealership model must be an independent file")
    return True


def shared_model_pin(code, record):
    """Read the shape of a shared pin without requiring the previous source bytes."""
    name = record.get("glb") if isinstance(record, dict) else None
    digest = record.get("sha256") if isinstance(record, dict) else None
    if (
        not isinstance(name, str)
        or not name.startswith("public/")
        or name.startswith("public/dealership/")
        or name.count("/") < 2
        or not name.lower().endswith(".glb")
        or any(part in ("", ".", "..") for part in name.split("/"))
        or "\\" in name
        or any(ord(char) < 32 for char in name)
        or not isinstance(digest, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
    ):
        raise ValueError(f"{code}: invalid shared model pin")
    return name, digest


def previous_shared_model(origin, previous_hash):
    """Validate the missing-override case against its recorded source edition."""
    code = origin["code"]
    _, digest = shared_model_pin(code, origin.get("sharedModel"))
    if digest != previous_hash:
        raise ValueError(f"{code}: shared model pin differs from its source provenance")
    return digest


def update_shared_model(origin, replacement, has_override):
    """Refresh a shared pin only when its new source is published."""
    if "sharedModel" not in origin:
        return
    if replacement is not None:
        origin["sharedModel"] = replacement
    elif has_override:
        del origin["sharedModel"]
    else:
        raise ValueError(
            "Publish the replacement source before refreshing a shared model"
        )


def resolve_model(dealership, code, shared):
    """Return the local path, URL relative to the site, and the optional source hash pin."""
    if not valid_code(code):
        raise ValueError("Dealership vehicle code is invalid")
    dealership = Path(dealership).resolve()
    override = dealership / "models" / f"{code}.glb"
    has_override = model_override(override)
    if has_override and code not in shared:
        return override, f"dealership/models/{code}.glb", None
    if code not in shared:
        raise ValueError(f"{code}: missing dealership model and shared source pin")
    name, digest = shared_model_pin(code, shared[code])
    if has_override:
        with override.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return override, f"dealership/models/{code}.glb", None
    path = dealership.parent / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"{code}: missing or linked shared GLB: {name}")
    return path, name, digest


def prepare_edit(dealership, code):
    """Materialize the shared model safely, leaving any existing edit in place."""
    dealership = Path(dealership).resolve()
    catalog = json.loads((dealership / "catalog.json").read_text())
    if not any(
        row["code"] == code and row.get("displayMode") != "native-package"
        for row in catalog
    ):
        raise ValueError(f"{code}: unknown dealership GLB")
    target = dealership / "models" / f"{code}.glb"
    if model_override(target):
        return target
    path, _, digest = resolve_model(dealership, code, shared_models(dealership))
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{code}: shared GLB hash differs from its pin")
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        staged = Path(temp) / target.name
        staged.write_bytes(data)
        try:
            os.link(staged, target)
        except FileExistsError:
            pass
    return resolve_model(dealership, code, {})[0]
