#!/usr/bin/env python3
"""Exercise Forza source catalog reconciliation and preserving dealership imports."""

import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from bake_models import bake_car, read_glb
from build_dealership import load_all
from build_model_catalog import model_catalog
from dealership_models import prepare_edit, resolve_model, shared_models
from import_forza import GAME, PROFILE, bake_pinned_preview, import_cars
from test_build_dealership import write_glb
from test_model_png import png

SOURCE_CODE = "TES_Model_11"
DEALERSHIP_CODE = "FM4_TES_MODEL_11"


def fixture(root):
    destination = root / "dealership"
    destination.mkdir()
    (destination / "catalog.json").write_text("[]")
    (destination / "origins.json").write_text('{"schema": 1, "cars": []}')
    source = root / "public" / GAME
    (source / "previews").mkdir(parents=True)
    return destination, source


def published_preview(source, code=SOURCE_CODE, *, identity=None, width=1.0):
    binary = struct.pack(
        "<18f3H2x",
        0,
        0,
        0,
        width,
        0,
        0,
        0,
        0,
        1,
        0,
        -1,
        0,
        0,
        -1,
        0,
        0,
        -1,
        0,
        0,
        1,
        2,
    )
    uv = struct.pack("<6f", 0, 0, 1, 0, 0, 1)
    image = png([b"\x01\x01\x02\x03\xff\x04\x05\x06\x00"])
    binary += uv + image + bytes(-len(image) % 4)
    doc = {
        "asset": {"version": "2.0", "generator": PROFILE},
        "extras": {"source_profile": PROFILE, "source_code": identity or code},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 3},
                        "indices": 2,
                        "material": 0,
                    }
                ]
            }
        ],
        "materials": [
            {
                "name": "Body",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [1, 1, 1, 1],
                    "metallicFactor": 0.3,
                    "roughnessFactor": 0.5,
                    "baseColorTexture": {"index": 0},
                },
            }
        ],
        "textures": [{"source": 0}],
        "images": [{"bufferView": 4, "mimeType": "image/png"}],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": offset, "byteLength": count}
            for offset, count in (
                (0, 36),
                (36, 36),
                (72, 6),
                (80, 24),
                (104, len(image)),
            )
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0, 0, 0],
                "max": [width, 0, 1],
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0, -1, 0],
                "max": [0, -1, 0],
            },
            {"bufferView": 2, "componentType": 5123, "count": 3, "type": "SCALAR"},
            {"bufferView": 3, "componentType": 5126, "count": 3, "type": "VEC2"},
        ],
    }
    file = f"previews/{code}.glb"
    path = source / file
    write_glb(path, doc, binary)
    data = path.read_bytes()
    return {
        "code": code,
        "display_name": "Model Test",
        "year": 2011,
        "file": file,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "records": [],
        "asset_kind": "glb",
        "source_profile": PROFILE,
        "source_variant": "stock",
    }


def index(source, *rows):
    (source / "index.json").write_text(json.dumps({"schema": 1, "cars": rows}))


class ImportForzaTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.destination, self.source = fixture(Path(directory.name).resolve())
        self.row = published_preview(self.source)
        self.source_model = self.source / self.row["file"]
        index(self.source, self.row)

    def test_source_and_dealership_share_exact_preview_and_identity(self):
        original = self.source_model.read_bytes()
        (source_row,) = model_catalog(self.source.parent)["cars"]
        self.assertEqual(source_row["id"], f"{GAME}/{SOURCE_CODE}")
        self.assertEqual(source_row["year"], 2011)
        self.assertEqual(source_row["display_name"], "Model Test")

        self.assertEqual(import_cars(self.destination), 1)
        (dealer_row,) = load_all(self.destination)
        self.assertEqual(dealer_row["code"], DEALERSHIP_CODE)
        self.assertEqual(dealer_row["sourceCode"], source_row["code"])
        self.assertEqual(dealer_row["model"]["triangleCount"], 1)
        self.assertEqual(
            dealer_row["model"]["source"]["glb"], "public/" + source_row["file"]
        )
        self.assertEqual(dealer_row["model"]["source"]["sha256"], self.row["sha256"])
        self.assertIsNone(dealer_row["bhp"])
        self.assertFalse((self.destination / "models").exists())

        override = prepare_edit(self.destination, DEALERSHIP_CODE)
        override.write_bytes(b"edited model")
        self.assertEqual(import_cars(self.destination), 0)
        self.assertEqual(override.read_bytes(), b"edited model")
        self.assertEqual(self.source_model.read_bytes(), original)

    def test_pinned_bake_metadata_matches_regular_bake_and_edits_keep_regular_profile(
        self,
    ):
        data = self.source_model.read_bytes()
        full = bake_car(DEALERSHIP_CODE, data, source_mode=False)
        full["source"].pop("originalModelSha256")
        full["source"].update(
            preset="dealership", glb=f"public/{GAME}/{self.row['file']}"
        )
        self.assertEqual(
            bake_pinned_preview(SOURCE_CODE, data, self.row["sha256"]),
            {k: full[k] for k in ("triangleCount", "source")},
        )
        self.assertEqual(import_cars(self.destination), 1)
        override = prepare_edit(self.destination, DEALERSHIP_CODE)
        doc, binary = read_glb(data)
        doc["asset"].pop("generator")
        doc["nodes"][0]["translation"] = [1, 2, 3]
        write_glb(override, doc, binary)
        with patch("build_dealership.bake_pinned_preview", side_effect=AssertionError):
            (dealer,) = load_all(self.destination)
        self.assertEqual(
            dealer["model"]["source"]["glb"], f"dealership/models/{DEALERSHIP_CODE}.glb"
        )
        self.assertEqual(dealer["model"]["triangleCount"], 1)

    def test_pinned_bake_rejects_corrupt_geometry_and_texture_with_fresh_hashes(self):
        original = self.source_model.read_bytes()

        def broken_normals(doc, binary):
            binary[36:72] = bytes(36)
            doc["accessors"][1]["min"] = doc["accessors"][1]["max"] = [0, 0, 0]

        cases = [
            ("identity differs", lambda d, b: d["extras"].update(source_code="OTHER")),
            ("buffer bounds", lambda d, b: d["bufferViews"][1].update(byteOffset=40)),
            ("bounds differ", lambda d, b: d["accessors"][0].update(max=[0, 0, 0])),
            ("Non-finite", lambda d, b: struct.pack_into("<f", b, 0, float("nan"))),
            ("normal is zero", broken_normals),
            ("index mismatch", lambda d, b: struct.pack_into("<H", b, 72, 3)),
            ("CRC mismatch", lambda d, b: b.__setitem__(104 + 30, b[104 + 30] ^ 1)),
        ]
        for expected, mutate in cases:
            with self.subTest(expected=expected):
                doc, binary = read_glb(original)
                binary = bytearray(binary)
                mutate(doc, binary)
                write_glb(self.source_model, doc, binary)
                changed = self.source_model.read_bytes()
                pin = hashlib.sha256(changed).hexdigest()
                with self.assertRaisesRegex(ValueError, expected):
                    bake_pinned_preview(SOURCE_CODE, changed, pin)
                index(self.source, dict(self.row, bytes=len(changed), sha256=pin))
                documents = [
                    self.destination / name for name in ("catalog.json", "origins.json")
                ]
                before = [p.read_bytes() for p in documents]
                with self.assertRaisesRegex(ValueError, expected):
                    import_cars(self.destination)
                with self.assertRaisesRegex(ValueError, expected):
                    model_catalog(self.source.parent)
                self.assertEqual([p.read_bytes() for p in documents], before)

    def test_upgrade_refreshes_shared_pin_and_preserves_an_independent_edit(self):
        self.assertEqual(import_cars(self.destination), 1)
        override = prepare_edit(self.destination, DEALERSHIP_CODE)
        override.write_bytes(b"edited model")
        new = published_preview(self.source, width=2.0)
        index(self.source, new)
        with self.assertRaisesRegex(ValueError, "source edition changed"):
            import_cars(self.destination)
        self.assertEqual(import_cars(self.destination, upgrade_unedited=True), 1)

        shared = shared_models(self.destination)
        self.assertEqual(shared[DEALERSHIP_CODE]["sha256"], new["sha256"])
        self.assertEqual(
            resolve_model(self.destination, DEALERSHIP_CODE, shared)[0], override
        )
        self.assertEqual(override.read_bytes(), b"edited model")
        (origin,) = json.loads((self.destination / "origins.json").read_text())["cars"]
        self.assertEqual(origin["initialSource"]["sha256"], self.row["sha256"])

    def test_upgrade_refreshes_an_unedited_prepared_copy(self):
        self.assertEqual(import_cars(self.destination), 1)
        override = prepare_edit(self.destination, DEALERSHIP_CODE)
        new = published_preview(self.source, width=2.0)
        index(self.source, new)
        self.assertEqual(import_cars(self.destination, upgrade_unedited=True), 1)
        self.assertEqual(override.read_bytes(), self.source_model.read_bytes())
        self.assertEqual(override.stat().st_nlink, 1)

    def test_bad_batch_is_rejected_before_registering_any_models(self):
        before = (self.destination / "catalog.json").read_bytes()
        rows = [
            ({**self.row, "file": "../escape.glb"}, "source path differs"),
            ({**self.row, "bytes": self.row["bytes"] + 1}, "size differs"),
            ({**self.row, "sha256": "0" * 64}, "hash differs"),
            (
                published_preview(self.source, "OTHER", identity=SOURCE_CODE),
                "identity differs",
            ),
        ]
        for invalid, reason in rows:
            with self.subTest(reason=reason):
                index(self.source, invalid)
                for operation in (
                    lambda: model_catalog(self.source.parent),
                    lambda: import_cars(self.destination),
                ):
                    with self.assertRaisesRegex(ValueError, reason):
                        operation()
        index(self.source, self.row, rows[-1][0])
        with self.assertRaisesRegex(ValueError, "identity differs"):
            import_cars(self.destination)
        self.assertEqual((self.destination / "catalog.json").read_bytes(), before)
        self.assertEqual(shared_models(self.destination), {})

    def test_edit_during_model_validation_is_preserved(self):
        from import_forza import validate_preview

        catalog = self.destination / "catalog.json"
        origins = self.destination / "origins.json"
        before = origins.read_bytes()
        edit = b'[{"code":"concurrent"}]'

        def validate_and_edit(row, data):
            validate_preview(row, data)
            catalog.write_bytes(edit)

        with patch("import_forza.validate_preview", side_effect=validate_and_edit):
            with self.assertRaisesRegex(ValueError, "changed during import"):
                import_cars(self.destination)
        self.assertEqual(catalog.read_bytes(), edit)
        self.assertEqual(origins.read_bytes(), before)

    def test_registration_rolls_back_if_catalog_install_fails(self):
        real_replace = Path.replace

        def replace(path, target):
            if path.name == "catalog.json":
                raise OSError("synthetic install failure")
            return real_replace(path, target)

        catalog = self.destination / "catalog.json"
        origins = self.destination / "origins.json"
        before = (catalog.read_bytes(), origins.read_bytes())
        with patch.object(Path, "replace", replace):
            with self.assertRaisesRegex(OSError, "synthetic install failure"):
                import_cars(self.destination)
        self.assertEqual((catalog.read_bytes(), origins.read_bytes()), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
