"""Synthetic controls for the FM4 static preview conversion."""

import json
import struct
import tempfile
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import Mock, patch

import forza
import numpy as np
from forza_glb import Scene, stock
from forza_model import Mesh, decode, triangles, vertices


class GeometryTests(TestCase):
    def test_header_and_exact_footer(self):
        header = struct.pack(">I", 1) + bytes(0x358 + 16)
        data = header + struct.pack(">II", 1, 0) * 3
        self.assertEqual(decode(data), [])
        for invalid in (header[:10], data[:-1], data + b"x", bytes(4)):
            with self.assertRaises(ValueError):
                decode(invalid)

    def test_strip_degenerates_advance_parity_and_restart_resets_it(self):
        for width, cut in ((2, 65535), (4, 0xFFFFFF), (4, 0xFFFFFFFF)):
            raw = np.array([0, 1, 2, 3, 3, 4, 5, cut, 6, 7, 8, 9], dtype=f">u{width}")
            self.assertEqual(
                triangles(raw, 6).tolist(),
                [[0, 1, 2], [2, 1, 3], [3, 4, 5], [6, 7, 8], [8, 7, 9]],
            )
        self.assertEqual(
            triangles(np.array([1, 1, 2, 1, 2, 3]), 4).tolist(), [[1, 2, 3]]
        )
        with self.assertRaises(ValueError):
            triangles(raw, 99)

    def test_signed_scale_uses_shared_diagonal_and_unsigned_uv(self):
        transform = np.array([[1, 2, 3], [0, 0, 0], [3, 4, 0]], "f4")
        for stride in (28, 32):
            pool = struct.pack(">4h2H", 32767, 0, -32768, -32768, 65535, 0) + bytes(
                stride - 12
            )
            pos, norm, uv = vertices(pool, stride, transform)
            np.testing.assert_allclose(pos, [[0, 4, 5.5]])
            np.testing.assert_allclose(norm, [[1, 0, 0]])
            np.testing.assert_allclose(uv, [[1, 0]])

    def test_stock_panels(self):
        for part in ("Body", "BumperFA", "WingA", "HoodA", "ExhaustR", "ExhaustL"):
            self.assertTrue(stock(part))
        for part in (
            "BumperFB",
            "WingB",
            "HoodD",
            "wheel",
            "DamageGlassRR",
            "WingUp",
            "Body_Race",
        ):
            self.assertFalse(stock(part))

    def test_autovista_color_draws_and_precolored_camouflage(self):
        color = dict(
            sequence=1,
            srgb8=[255, 0, 0],
            linear=[1, 0, 0],
            metallic=True,
            extras=[],
            base_texture="nodamage.tga",
        )
        meta = dict(factory_colors=[color], paint=True)
        resolver = Mock()
        resolver.lookup.return_value = None
        for slot in ("body_SH", "body_3", "sagaris_paint", "Bentley_paint"):
            scene = Scene("test", meta)
            i, mappings = scene.material(
                Mock(material=slot, section="body"), resolver, False
            )
            self.assertEqual(
                scene.doc["materials"][i]["pbrMetallicRoughness"]["baseColorFactor"],
                [1, 0, 0, 1],
            )
            self.assertEqual(len(mappings), 1)
        meta["factory_colors"].append(
            dict(color, sequence=2, base_texture="nodamage_snowcamo.tga")
        )
        scene = Scene("bun_warthog_10_slod", meta)
        resolver.body_atlas.side_effect = lambda key: Mock(
            path=key, sampler="basesampler"
        )
        with patch.object(scene, "texture", side_effect=[0, 1]):
            scene.material(Mock(material="body", section="body"), resolver, False)
        self.assertEqual(
            [m["extras"]["source"] for m in scene.doc["materials"]],
            ["nodamage", "nodamage_snowcamo"],
        )
        for m in scene.doc["materials"]:
            self.assertEqual(m["pbrMetallicRoughness"]["baseColorFactor"], [1, 1, 1, 1])

    def test_only_unused_black_and_glass_coordinates_may_be_nonfinite(self):
        resolver = Mock()
        resolver.lookup.return_value = None
        for slot in ("black", "glass", "body"):
            mesh = Mesh(
                "interior",
                slot,
                np.eye(3),
                np.eye(3),
                np.full((3, 2), np.nan),
                np.array([[0, 1, 2]]),
            )
            scene = Scene("test", {})
            args = ("cockpit", "test.carbin", [mesh], resolver, "car")
            if slot == "body":
                with self.assertRaisesRegex(ValueError, "non-finite"):
                    scene.add(*args)
            else:
                scene.add(*args)
                primitive = scene.doc["meshes"][0]["primitives"][0]
                self.assertNotIn("TEXCOORD_0", primitive["attributes"])
                self.assertEqual(scene.triangles, 1)


class CatalogTests(TestCase):
    def test_duplicate_missing_extra_and_modified_catalog(self):
        row = {
            "file": "previews/a.glb",
            "body_sha256": "a",
            "triangles": 1,
            "images": 0,
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(forza, "SOURCE", Path(folder)),
        ):
            dest = Path(folder) / "dest"
            (dest / "previews").mkdir(parents=True)
            (Path(folder) / "index.json").write_text('{"discs":[]}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                forza.verify_rows([row, row], dest, False)
            with self.assertRaisesRegex(ValueError, "missing"):
                forza.verify_rows([row], dest, False)
            (dest / row["file"]).touch()
            forza.verify_rows([row], dest, False)
            forza.verify_rows([row], dest, True)
            (dest / "index.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "differs"):
                forza.verify_rows([row], dest, True)
            (dest / "previews/extra").touch()
            with self.assertRaisesRegex(ValueError, "unexpected"):
                forza.verify_rows([row], dest, False)

    def test_refresh_preserves_unmanaged_files_and_rolls_back_failed_install(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "dest"
            staged = Path(folder) / "missing"
            (dest / "previews").mkdir(parents=True)
            index = dest / "index.json"
            index.write_text(json.dumps({"cars": []}))
            extra = dest / "private"
            extra.touch()
            with self.assertRaisesRegex(ValueError, "unmanaged"):
                forza.install(staged, dest, True)
            self.assertTrue(extra.exists())
            extra.unlink()
            with self.assertRaises(FileNotFoundError):
                forza.install(staged, dest, True)
            self.assertTrue(index.is_file())


if __name__ == "__main__":
    main(verbosity=2)
