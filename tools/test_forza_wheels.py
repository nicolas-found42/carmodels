"""Tests for stock wheel identity, native coordinate conversion and mesh fitting."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np
from forza_model import Mesh
from forza_wheels import (
    BEAD_CLEARANCE,
    CORNER_ORDER,
    StockSpec,
    TireSize,
    _wheel_draws,
    assemble_wheels,
    read_stock,
)


def mesh(material, positions):
    positions = np.array(positions, dtype=np.float32)
    return Mesh(
        "wheel",
        material,
        positions,
        np.ones_like(positions) / np.sqrt(3),
        np.zeros((len(positions), 2), dtype=np.float32),
        np.array([[0, 1, 2]], dtype=np.uint32),
    )


def database(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE CarPartPositions(Ordinal, PartId, PartPosX, PartPosY, PartPosZ);
            CREATE TABLE List_Wheels(ID PRIMARY KEY, MediaName);
            CREATE TABLE Data_Car(
                Id PRIMARY KEY, MediaName, StockWheelID,
                FrontTireWidthMM, FrontTireAspect, FrontWheelDiameterIN,
                RearTireWidthMM, RearTireAspect, RearWheelDiameterIN
            );
            INSERT INTO List_Wheels VALUES(7, 'RIM_SHARED'), (8, 'CAR_01');
            INSERT INTO Data_Car VALUES(1, 'CAR_01', 7, 215, 45, 16, 245, 40, 17);
            INSERT INTO CarPartPositions VALUES
                (1, 5, -0.78, 0.15, 1.34), (1, 6, 0.78, 0.15, 1.34),
                (1, 7, 0.75, 0.16, -1.18), (1, 8, -0.75, 0.16, -1.18);
        """)


class ForzaWheelsTest(unittest.TestCase):
    def setUp(self):
        self.rim = mesh("rim", [[-0.12, 0.2, 0], [-0.12, 0, 0.2], [0.12, 0, 0]])
        self.tire = mesh("tread", [[-0.5, 0.19, 0], [0.5, 0, 0.29], [0.5, 0.19, 0]])
        self.caliper = mesh("brake", [[0.01, 0.2, 0], [0.02, 0.12, -0.14], [0, 0, 0]])
        self.spec = StockSpec(
            "rim_shared",
            TireSize.from_database(215, 45, 16),
            TireSize.from_database(245, 40, 17),
            {
                "lf": (-0.78, 0.15, -1.34),
                "rf": (0.78, 0.15, -1.34),
                "lr": (-0.75, 0.16, 1.18),
                "rr": (0.75, 0.16, 1.18),
            },
        )
        self.car = {
            f"car_01_{kind}{corner}_lod0.carbin": b"brake"
            for kind in ("caliper", "rotor")
            for corner in CORNER_ORDER
        }
        self.wheels = {
            "rim_shared": {"rim_shared.carbin": b"rim"},
            "tirea": {"tirea.carbin": b"tire", "treada_clr.xds": b"generic"},
            "tireacar_01": {
                "tireacar_01.carbin": b"tire",
                "treada_clr.xds": b"dedicated",
            },
        }

    def fake_decode(self, data, lod):
        self.assertEqual(lod, 0)
        return [{b"rim": self.rim, b"tire": self.tire, b"brake": self.caliper}[data]]

    def assemble(self, code="car_01"):
        with patch("forza_wheels.decode", side_effect=self.fake_decode):
            return assemble_wheels(
                code, self.car, lambda key: self.wheels.get(key, {}), self.spec
            )

    def test_stationary_rims_exclude_chrome_and_plain_blur_overlays(self):
        names = (
            "blur_rim",
            "Chrome_Blur_Rim",
            "chrome_blur_lip",
            "chrome_rim",
            "chrome_lip",
        )
        draws = [mesh(name, self.rim.positions) for name in names]
        with patch("forza_wheels.decode", return_value=draws):
            self.assertEqual(_wheel_draws(b"wheel", lod=0), draws[3:])

    def test_source_stock_join_and_native_frame(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gamedb.slt"
            database(path)
            self.assertEqual(read_stock(path), {"car_01": self.spec})
            with closing(sqlite3.connect(path)) as db:
                db.execute("INSERT INTO CarPartPositions VALUES (1, 5, 0, 0, 0)")
                db.commit()
            with self.assertRaisesRegex(ValueError, "invalid wheel pivot"):
                read_stock(path)

    def test_four_corner_parts_use_size_pivot_handedness_and_stock_media(self):
        selected = {part.role: part for part in self.assemble()}
        self.assertEqual(
            set(selected),
            {
                f"{part}_{corner}"
                for part in ("rim", "tire", "caliper", "rotor")
                for corner in CORNER_ORDER
            },
        )
        for corner in CORNER_ORDER:
            pivot = self.spec.pivots[corner]
            size = self.spec.front if corner.endswith("f") else self.spec.rear
            tire = selected[f"tire_{corner}"]
            rim = selected[f"rim_{corner}"]
            self.assertEqual(tire.archive, "tireacar_01")
            self.assertEqual(tire.assets["treada_clr.xds"], b"dedicated")
            self.assertEqual(rim.archive, "rim_shared")
            vertices = tire.meshes[0].positions - pivot
            np.testing.assert_allclose(np.ptp(vertices[:, 0]), size.width, atol=1e-7)
            radii = np.linalg.norm(vertices[:, 1:], axis=1)
            np.testing.assert_allclose(
                radii.min(), size.rim + BEAD_CLEARANCE, atol=1e-7
            )
            np.testing.assert_allclose(radii.max(), size.outer, atol=1e-7)
            np.testing.assert_allclose(
                np.linalg.norm(tire.meshes[0].normals, axis=1), 1
            )
            face_x = rim.meshes[0].positions[0, 0]
            self.assertEqual(face_x < pivot[0], corner.startswith("l"))
            np.testing.assert_array_equal(rim.meshes[0].indices, self.rim.indices)
            np.testing.assert_allclose(
                selected[f"caliper_{corner}"].meshes[0].positions,
                self.caliper.positions + pivot,
                atol=1e-7,
            )

    def test_superlod_prefers_native_superlod_and_reuses_matching_diffuse(self):
        self.wheels["rim_shared_slod"] = {"rim_shared_s.carbin": b"rim"}
        self.wheels["tireacar_01_slod"] = {"tireacar_01_s.carbin": b"tire"}
        self.car["car_01_caliperlf_s_lod0.carbin"] = b"brake"
        selected = {part.role: part for part in self.assemble("car_01_slod")}
        self.assertEqual(selected["rim_lf"].member, "rim_shared_s.carbin")
        self.assertEqual(selected["tire_lf"].member, "tireacar_01_s.carbin")
        self.assertEqual(selected["tire_lf"].assets["treada_clr.xds"], b"dedicated")
        self.assertEqual(
            selected["caliper_lf"].member, "car_01_caliperlf_s_lod0.carbin"
        )
        self.assertEqual(selected["caliper_rf"].member, "car_01_caliperrf_lod0.carbin")

    def test_nonunit_tire_scale_uses_authored_track_and_ride(self):
        self.car["carattribs.xml"] = (
            b'<CarAttributes><Tires FrontTireScale="1.05"/></CarAttributes>'
        )
        self.car["physics/maxdata.xml"] = (
            b'<MAXData><Misc FrontTrackOuter="1.82" FrontStockRideHeight="0.17"/></MAXData>'
        )
        parts = {part.role: part for part in self.assemble()}
        front = parts["tire_lf"].meshes[0].positions - self.spec.pivots["lf"]
        rear = parts["tire_lr"].meshes[0].positions - self.spec.pivots["lr"]
        np.testing.assert_allclose(np.ptp(front[:, 0]), 1.82 - 2 * 0.78, atol=1e-7)
        np.testing.assert_allclose(
            np.linalg.norm(front[:, 1:], axis=1).max(), 0.32, atol=1e-7
        )
        np.testing.assert_allclose(np.ptp(rear[:, 0]), self.spec.rear.width, atol=1e-7)
        np.testing.assert_allclose(
            np.linalg.norm(rear[:, 1:], axis=1).max(), self.spec.rear.outer, atol=1e-7
        )

    def test_reject_missing_stock_rim_and_missing_corner(self):
        del self.car["car_01_rotorrr_lod0.carbin"]
        with self.assertRaisesRegex(ValueError, "missing native rotor.*rr"):
            self.assemble()
        del self.wheels["rim_shared"]
        self.wheels["car_01"] = {"car_01.carbin": b"rim"}
        with self.assertRaisesRegex(
            ValueError, "no Forza wheel archive for rim_shared"
        ):
            self.assemble()

    def test_reject_changed_embedded_wheel_bodies(self):
        for base in ("ben_8litre_31", "bun_warthog_10"):
            with (
                self.subTest(base=base),
                self.assertRaisesRegex(ValueError, "changed Forza body"),
            ):
                assemble_wheels(
                    base + "_slod",
                    {base + "_s_lod0.carbin": b"changed"},
                    lambda _key: {},
                    self.spec,
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
