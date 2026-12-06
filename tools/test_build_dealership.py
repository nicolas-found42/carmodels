#!/usr/bin/env python3
"""Prove dealership edits/rebuilds are independent of the recovered source corpus."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from bake_models import ROOT, VERTEX, bake_car, read_glb
import base64
import math
import build_dealership
from build_dealership import DEALERSHIP, build, check, load_all
from dealership_models import prepare_edit, resolve_model, shared_models
from seed_dealership import seed


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_model(code):
    return resolve_model(DEALERSHIP, code, shared_models(DEALERSHIP))[0]


def write_glb(path, doc, binary):
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    result = struct.pack("<3I", 0x46546C67, 2, 28 + len(text) + len(binary))
    result += struct.pack("<2I", len(text), 0x4E4F534A) + text
    result += struct.pack("<2I", len(binary), 0x004E4942) + binary
    path.write_bytes(result)


class DealershipBuildTests(unittest.TestCase):
    def test_textured_worker_retains_only_used_fields_after_full_validation(self):
        entry = json.loads((DEALERSHIP / "catalog.json").read_text())[0]
        code = entry["code"]
        path = current_model(code)
        pins = shared_models(DEALERSHIP)
        complete, error = build_dealership._bake((code, DEALERSHIP, pins, False))
        self.assertIsNone(error)
        compact, error = build_dealership._bake((code, DEALERSHIP, pins, True))
        self.assertIsNone(error)
        self.assertEqual(
            compact, {key: complete[key] for key in ("source", "triangleCount")}
        )
        self.assertGreater(len(json.dumps(complete)), len(json.dumps(compact)))
        # Retaining fewer output fields must still reject a corrupted referenced normal.
        doc, binary = read_glb(path.read_bytes())
        primitive = doc["meshes"][0]["primitives"][0]
        normal = doc["accessors"][primitive["attributes"]["NORMAL"]]
        view = doc["bufferViews"][normal["bufferView"]]
        changed = bytearray(binary)
        start = view.get("byteOffset", 0) + normal.get("byteOffset", 0)
        stride = view.get("byteStride", 12)
        for index in range(normal["count"]):
            changed[start + index * stride : start + index * stride + 12] = bytes(12)
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / "models").mkdir()
            model = work / "models" / f"{code}.glb"
            write_glb(model, doc, changed)
            for textured in (False, True):
                baked, error = build_dealership._bake((code, work, {}, textured))
                self.assertIsNone(baked)
                self.assertIsInstance(error, ValueError)
                self.assertIn("normal is zero", str(error))

    def test_static_edited_export_without_recovery_metadata(self):
        # A replacement static mesh need not retain source extras or material names.
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 1)]
        binary = b"".join(struct.pack("<3f", *p) for p in positions)
        binary += struct.pack("<9f", *([0, -(2**-0.5), 2**-0.5] * 3))
        binary += struct.pack("<3H", 0, 1, 2) + b"\0\0"
        doc = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [
                {"mesh": 0, "scale": [2, 3, -4], "rotation": [0, 0, 2**-0.5, 2**-0.5]}
            ],
            "meshes": [
                {
                    "primitives": [
                        {"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2}
                    ]
                }
            ],
            "buffers": [{"byteLength": len(binary)}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": offset, "byteLength": length}
                for offset, length in [(0, 36), (36, 36), (72, 6)]
            ],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 2, "componentType": 5123, "count": 3, "type": "SCALAR"},
            ],
        }
        with tempfile.TemporaryDirectory() as temp:
            model = Path(temp) / "edited.glb"
            write_glb(model, doc, binary)
            baked = bake_car("CUSTOM", model.read_bytes(), source_mode=False)
            self.assertEqual(baked["triangleCount"], 1)
            self.assertEqual(baked["parts"][0]["kind"], "body")
            self.assertEqual(baked["wheelHubs"], [])
            vertices = list(
                VERTEX.iter_unpack(base64.b64decode(baked["parts"][0]["vertices"]))
            )
            self.assertEqual(
                struct.unpack("<3I", base64.b64decode(baked["parts"][0]["indices"])),
                (0, 2, 1),
            )
            for vertex in vertices:
                self.assertAlmostEqual(
                    math.sqrt(sum(v * v for v in vertex[3:6])), 1, places=6
                )
            # Independent inverse-transpose result after rotation, scale and axis conversion.
            self.assertAlmostEqual(vertices[0][3], -0.6, places=6)
            self.assertAlmostEqual(vertices[0][4], 0, places=6)
            self.assertAlmostEqual(vertices[0][5], -0.8, places=6)
            # The equivalent column-major affine matrix must give identical geometry.
            doc["nodes"][0] = {
                "mesh": 0,
                "matrix": [0, 2, 0, 0, -3, 0, 0, 0, 0, 0, -4, 0, 0, 0, 0, 1],
            }
            write_glb(model, doc, binary)
            equivalent = bake_car("CUSTOM", model.read_bytes(), source_mode=False)
            for actual, expected in zip(equivalent["bounds"], baked["bounds"]):
                self.assertAlmostEqual(actual, expected, places=6)
            doc["nodes"][0]["matrix"][0:4] = [0, 0, 0, 0]
            write_glb(model, doc, binary)
            with self.assertRaisesRegex(ValueError, "singular transform"):
                bake_car("CUSTOM", model.read_bytes(), source_mode=False)

    def test_catalog_uses_pinned_originals_or_independent_overrides(self):
        catalog = json.loads((DEALERSHIP / "catalog.json").read_text())
        pins = shared_models(DEALERSHIP)
        originals = {
            row["id"]: row
            for row in json.loads(
                (DEALERSHIP.parent / "public/models.json").read_text()
            )["cars"]
        }
        self.assertTrue(pins)
        self.assertEqual(
            len(
                [
                    c
                    for c in catalog
                    if c.get("game", "ford-racing-2") == "ford-racing-2"
                ]
            ),
            35,
        )
        for entry in catalog:
            code = entry["code"]
            game = entry.get("game", "ford-racing-2")
            if game == "midnight-club-3-remix":
                native = DEALERSHIP / entry["nativePackage"]["file"]
                original = (
                    DEALERSHIP.parent
                    / f"public/{game}/native/{entry['sourceCode']}.dat"
                )
                self.assertEqual(sha(native), sha(original))
                self.assertFalse(os.path.samefile(native, original))
            if entry.get("displayMode") == "native-package":
                continue
            path, name, digest = resolve_model(DEALERSHIP, code, pins)
            if digest:
                identity = entry.get("id") or f"{game}/{entry.get('sourceCode', code)}"
                original = originals[identity]
                self.assertEqual(name, "public/" + original["file"])
                self.assertEqual(digest, original["sha256"])
                self.assertEqual(sha(path), digest)
            else:
                self.assertEqual(path.stat().st_nlink, 1)

    def test_shared_model_pin_and_prepare_edit(self):
        code = "GRAN_TORINO"
        original = current_model(code).read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        entry = next(
            row
            for row in json.loads((DEALERSHIP / "catalog.json").read_text())
            if row["code"] == code
        )
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp)
            dealer = site / "dealership"
            dealer.mkdir()
            name = "public/test/Gran Torino.glb"
            source = site / name
            source.parent.mkdir(parents=True)
            source.write_bytes(original)
            (dealer / "catalog.json").write_text(json.dumps([entry]))
            origins = dealer / "origins.json"

            def pin(file):
                origins.write_text(
                    json.dumps(
                        {
                            "cars": [
                                {
                                    "code": code,
                                    "sharedModel": {"glb": file, "sha256": digest},
                                }
                            ]
                        }
                    )
                )

            pin("public/../escape.glb")
            with self.assertRaisesRegex(ValueError, "invalid shared model pin"):
                load_all(dealer)
            pin(name)
            output = site / "public/dealership/cars.json"
            first = build(dealer, output)[0]["model"]["source"]
            self.assertEqual((first["glb"], first["sha256"]), (name, digest))
            self.assertFalse((dealer / "models").exists())
            source.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "manifest pin"):
                check(dealer, output)
            with self.assertRaisesRegex(ValueError, "hash differs"):
                prepare_edit(dealer, code)
            source.write_bytes(original)
            model = prepare_edit(dealer, code)
            self.assertFalse(os.path.samefile(model, source))
            self.assertEqual(build(dealer, output)[0]["model"]["source"], first)
            doc, binary = read_glb(model.read_bytes())
            root = doc["scenes"][doc["scene"]]["nodes"][0]
            doc["nodes"][root]["scale"] = [1, 1, 1.2]
            write_glb(model, doc, binary)
            self.assertEqual(prepare_edit(dealer, code), model)
            edited = build(dealer, output)[0]["model"]["source"]
            self.assertEqual(edited["glb"], f"dealership/models/{code}.glb")
            self.assertEqual(edited["sha256"], sha(model))
            self.assertNotEqual(edited["sha256"], digest)
            self.assertEqual(sha(source), digest)
            check(dealer, output)

    def test_edit_compile_and_repeat_preserve_working_models_and_sources(self):
        source_hashes = {
            p: sha(p) for p in (ROOT / "dealership/public/ford-racing-2").glob("*.glb")
        }
        code = "GRAN_TORINO"
        entry = next(
            c
            for c in json.loads((DEALERSHIP / "catalog.json").read_text())
            if c["code"] == code
        )
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            work, output = base / "editable", base / "compiled/cars.json"
            (work / "models").mkdir(parents=True)
            model = work / "models" / f"{code}.glb"
            shutil.copyfile(ROOT / f"dealership/public/ford-racing-2/{code}.glb", model)
            (work / "catalog.json").write_text(json.dumps([entry]))
            before = build(work, output)[0]
            before_bounds = bake_car(code, model.read_bytes(), source_mode=False)[
                "bounds"
            ]
            check(work, output)
            output_hash = sha(output)
            doc, binary = read_glb(model.read_bytes())
            root = doc["scenes"][doc["scene"]]["nodes"][0]
            doc["nodes"][root]["scale"] = [
                1,
                1,
                1.2,
            ]  # Change body length in the editable GLB.
            write_glb(model, doc, binary)
            with self.assertRaisesRegex(ValueError, "stale"):
                check(work, output)  # Geometry edit alone invalidates compiled data.
            entry["name"] = "Custom Gran Torino"
            (work / "catalog.json").write_text(json.dumps([entry]))
            edited_hash = sha(model)
            with self.assertRaisesRegex(ValueError, "stale"):
                check(work, output)
            self.assertEqual(sha(output), output_hash, "freshness check is read-only")
            # Normal builds must not use any source seeding/metadata function.
            with (
                patch(
                    "seed_dealership.load_source_metadata",
                    side_effect=AssertionError("source metadata accessed"),
                ),
                patch(
                    "bake_models.load_source_model",
                    side_effect=AssertionError("source GLB accessed"),
                ),
            ):
                after = build(work, output)[0]
                compiled_hash = sha(output)
                repeat = build(work, output)[0]
            # Textured previews load geometry from the working GLB; their compiled
            # rows retain its hash rather than duplicate its bounds and vertices.
            after_bounds = bake_car(code, model.read_bytes(), source_mode=False)[
                "bounds"
            ]
            length = lambda bounds: bounds[3] - bounds[0]
            self.assertAlmostEqual(
                length(after_bounds), length(before_bounds) * 1.2, places=5
            )
            self.assertNotEqual(
                after["model"]["source"]["sha256"], before["model"]["source"]["sha256"]
            )
            self.assertEqual(after["name"], "Custom Gran Torino")
            self.assertEqual(after, repeat)
            self.assertEqual(sha(output), compiled_hash)
            self.assertEqual(sha(model), edited_hash)
            self.assertEqual(after["model"]["source"]["sha256"], edited_hash)
            check(work, output)
            entry["name"] = "Another custom name"
            (work / "catalog.json").write_text(json.dumps([entry]))
            with self.assertRaisesRegex(ValueError, "stale"):
                check(work, output)
            entry["name"] = "Custom Gran Torino"
            (work / "catalog.json").write_text(json.dumps([entry]))
            with patch(
                "seed_dealership.load_source_metadata",
                side_effect=AssertionError("source metadata accessed"),
            ):
                self.assertFalse(seed(work))
            self.assertEqual(sha(model), edited_hash)
            self.assertEqual(
                json.loads((work / "catalog.json").read_text())[0]["name"],
                "Custom Gran Torino",
            )
            forbidden_outputs = [
                work / "models" / "GRAN_TORINO.glb",
                ROOT / "dealership/public/ford-racing-2/GRAN_TORINO.glb",
                ROOT / "games",
                ROOT / "games/ford-racing-2/unwanted.json",
                ROOT / "games/gran-turismo/unwanted.json",
                ROOT / "games/gran-turismo-4/unwanted.json",
                ROOT / "games/midnight-club-los-angeles/unwanted.json",
                ROOT / "games/midnight-club-3-remix/unwanted.json",
                ROOT / "games/future-game/unwanted.json",
                ROOT / "dealership/public/models.json",
            ]
            for forbidden in forbidden_outputs:
                with self.assertRaisesRegex(
                    ValueError, "must not replace source or editable"
                ):
                    build(work, forbidden)
        self.assertEqual({p: sha(p) for p in source_hashes}, source_hashes)

    def test_parallel_bakes_equal_in_process_bakes_and_keep_catalog_error_order(self):
        catalog = [
            e
            for e in json.loads((DEALERSHIP / "catalog.json").read_text())
            if e.get("displayMode") != "native-package"
        ][:3]
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / "models").mkdir()
            for entry in catalog:
                shutil.copyfile(
                    current_model(entry["code"]),
                    work / "models" / f"{entry['code']}.glb",
                )
            (work / "catalog.json").write_text(json.dumps(catalog))
            serial = load_all(work)
            with patch.object(build_dealership, "PARALLEL_MIN", 1):
                self.assertEqual(load_all(work), serial)
                # A broken later model and an earlier duplicate: the duplicate is still reported first.
                (work / "models" / f"{catalog[2]['code']}.glb").write_bytes(
                    b"not a glb"
                )
                (work / "catalog.json").write_text(
                    json.dumps([catalog[0], catalog[0], catalog[2]])
                )
                with self.assertRaisesRegex(ValueError, "invalid or duplicated"):
                    load_all(work)
                (work / "catalog.json").write_text(json.dumps(catalog))
                pool = MagicMock(wraps=build_dealership.ProcessPoolExecutor)
                with patch.object(build_dealership, "ProcessPoolExecutor", pool):
                    with self.assertRaises(
                        ValueError
                    ) as caught:  # The worker's own bake error, re-raised here.
                        load_all(work)
                pool.assert_called_once()
                self.assertIn(
                    "In the bake worker",
                    "\n".join(getattr(caught.exception, "__notes__", [])),
                )
            # An invalid entry fails before any model is baked.
            (work / "catalog.json").write_text(
                json.dumps([{**catalog[0], "code": "../BAD"}, catalog[1]])
            )
            spy = MagicMock(wraps=build_dealership.bake_car)
            with patch.object(build_dealership, "bake_car", spy):
                with self.assertRaisesRegex(ValueError, "invalid or duplicated"):
                    load_all(work)
            spy.assert_not_called()

    def test_link_and_invalid_catalog_controls(self):
        entry = json.loads((DEALERSHIP / "catalog.json").read_text())[0]
        code = entry["code"]
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / "models").mkdir()
            catalog = work / "catalog.json"
            catalog.write_text(json.dumps([entry]))
            model = work / "models" / f"{code}.glb"
            source = current_model(code)
            model.symlink_to(source)
            with self.assertRaisesRegex(ValueError, "independent file"):
                load_all(work)
            model.unlink()
            # A hard link is just as unsafe as a symlink for editing.
            os.link(source, model)
            try:
                with self.assertRaisesRegex(ValueError, "independent file"):
                    load_all(work)
            finally:
                model.unlink()
            shutil.copyfile(source, model)
            for bad in [
                [],
                {},
                [entry, entry],
                [{**entry, "code": "../OTHER"}],
                [{**entry, "model": {}}],
            ]:
                catalog.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    load_all(work)


if __name__ == "__main__":
    unittest.main(verbosity=2)
