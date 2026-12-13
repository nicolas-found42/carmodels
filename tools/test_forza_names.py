"""Checks for the English LSB2 and factory color database joins."""

from contextlib import closing
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from forza_names import parse_strings, read_names, resolve_token


def lsb2(values):
    indices = bytearray()
    text = bytearray()
    for key, value in values:
        indices += struct.pack(">HI", key, len(text) // 2)
        text += value.encode("utf-16-be") + bytes(2)
    indices += struct.pack(">HI", 0xFFFF, len(text) // 2)
    text += bytes(2)
    span = 8 + len(indices) + len(text)
    return (
        struct.pack(
            ">4s10I",
            b"LSB2",
            0x01000000,
            0x02000000,
            36,
            4,
            36,
            0,
            0,
            0,
            span,
            len(values),
        )
        + indices
        + text
    )


def token(table, key):
    return f"_&{(table << 16) | key}"


def fixture(root):
    media = root / "disc1" / "Media"
    dbdir, strings = media / "db", media / "StringTables"
    dbdir.mkdir(parents=True)
    strings.mkdir()
    with ZipFile(strings / "EN.zip", "w") as archive:
        archive.writestr(
            "Data_Car.str", lsb2([(1, "City"), (2, "#42 Coupé"), (3, "Stripe")])
        )
        archive.writestr("List_CarMake.str", lsb2([(1, "Fixture")]))
    path = dbdir / "gamedb.slt"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            """CREATE TABLE Data_Car (
                ID INTEGER PRIMARY KEY, MediaName TEXT, Year INT, DisplayName TEXT,
                MakeName TEXT, HasLivery INT, HasRaceLivery INT
            );
            CREATE TABLE Combo_Colors (
                ID INTEGER PRIMARY KEY, Ordinal INT, Sequence INT, Metallic INT, RGB INT,
                BaseTexture TEXT, DamageTexture TEXT, ColorClassId INT
            );
            CREATE TABLE Combo_Colors_Exceptions (
                ID INTEGER PRIMARY KEY, Ordinal INT, Sequence INT, HasColor2 INT, Color2 INT,
                HasStripe INT, ColorStripe INT
            );
            INSERT INTO Combo_Colors VALUES (1, 41, 1, 0, 0x0080FF, 'nodamage.tga', 'damage.tga', 4);
            INSERT INTO Combo_Colors VALUES (2, 41, 4, 1, 0xFF8000, 'variant.tga', 'damage4.tga', 11);
            INSERT INTO Combo_Colors VALUES (3, 42, 1, 0, 0, 'nodamage.tga', 'damage.tga', 1);
            INSERT INTO Combo_Colors VALUES (4, 43, 1, 0, 0xFFFFFF, 'NoDamage.tga', 'damage.tga', 17);
            INSERT INTO Combo_Colors_Exceptions VALUES (1, 43, 1, 1, 0xFF0000, 0, 0);
            INSERT INTO Combo_Colors_Exceptions VALUES (2, 43, 1, 0, 0, 1, 0x00FF00);
            """
        )
        db.executemany(
            "INSERT INTO Data_Car VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (41, "Fixture_CITY_01", 2001, token(0xCD49, 1), token(0x3323, 1), 0, 0),
                (
                    42,
                    "fixture_racer_02",
                    2002,
                    token(0xCD49, 2),
                    token(0x3323, 1),
                    1,
                    1,
                ),
                (
                    43,
                    "fixture_stripe_03",
                    2003,
                    token(0xCD49, 3),
                    token(0x3323, 1),
                    0,
                    0,
                ),
            ],
        )
    return path


class ForzaNameTests(unittest.TestCase):
    def test_lsb2_reads_unicode_surrogate_pairs_and_empty_unused_keys(self):
        self.assertEqual(
            parse_strings(lsb2([(1, "Coupé"), (100, ""), (123, "𝟎")])),
            {1: "Coupé", 100: "", 123: "𝟎"},
        )

    def test_lsb2_rejects_bad_bounds_order_and_terminator(self):
        original = lsb2([(1, "A"), (2, "BC")])
        bogus_sentinel = original[:56] + b"\xff\xfe" + original[58:]
        missing_terminator = original[:64] + b"\0X" + original[66:]
        for bad, reason in (
            (original[:-1], "section A bounds"),
            (lsb2([(2, "A"), (1, "BC")]), "out of order"),
            (bogus_sentinel, "invalid LSB2 string sentinel"),
            (missing_terminator, "unterminated LSB2 string"),
            (lsb2([(1, "A\0B")]), "embedded LSB2 string terminator"),
        ):
            with (
                self.subTest(reason=reason),
                self.assertRaisesRegex(ValueError, reason),
            ):
                parse_strings(bad)

    def test_token_binds_both_table_and_key(self):
        self.assertEqual(resolve_token(token(0xCD49, 3), 0xCD49, {3: "Car"}), "Car")
        with self.assertRaisesRegex(ValueError, "wrong table ID"):
            resolve_token(token(0x3323, 3), 0xCD49, {3: "Car"})
        with self.assertRaisesRegex(ValueError, "no English text"):
            resolve_token(token(0xCD49, 1), 0xCD49, {3: "Car"})

    def test_archive_and_db_join_names_ordered_palettes_and_livery_guard(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = fixture(root)
            before = path.read_bytes()
            cars = read_names(root)
            self.assertEqual(before, path.read_bytes())
        self.assertEqual(len(cars), 3)
        city = cars["fixture_city_01"]
        self.assertEqual(
            (city["display_name"], city["year"], city["native_id"]),
            ("Fixture City", 2001, 41),
        )
        self.assertEqual([row["sequence"] for row in city["factory_colors"]], [1, 4])
        self.assertEqual(city["factory_colors"][0]["srgb8"], [0, 128, 255])
        self.assertEqual(city["factory_colors"][1]["base_texture"], "variant.tga")
        self.assertEqual(city["paint"][::2], [0, 1])
        self.assertAlmostEqual(city["paint"][1], 0.2158605001139)
        racer = cars["fixture_racer_02"]
        self.assertEqual(racer["display_name"], "#42 Coupé")
        self.assertNotIn("paint", racer)
        stripe = cars["fixture_stripe_03"]
        self.assertEqual(
            stripe["factory_colors"][0]["extras"],
            [{"secondary_srgb8": [255, 0, 0]}, {"stripe_srgb8": [0, 255, 0]}],
        )
        self.assertNotIn("paint", stripe)

    def test_rejects_case_aliased_media_name_and_duplicate_palette_order(self):
        for statement, reason in (
            (
                "INSERT INTO Data_Car SELECT 50, upper(MediaName), Year, DisplayName, MakeName, 0, 0 FROM Data_Car WHERE ID=41",
                "duplicate FM4 database media name",
            ),
            (
                "INSERT INTO Combo_Colors SELECT 50, Ordinal, Sequence, Metallic, RGB, BaseTexture, DamageTexture, ColorClassId FROM Combo_Colors WHERE ID=1",
                "duplicate or invalid FM4 factory color sequence",
            ),
        ):
            with self.subTest(reason=reason), TemporaryDirectory() as directory:
                root = Path(directory)
                path = fixture(root)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(statement)
                with self.assertRaisesRegex(ValueError, reason):
                    read_names(root)


if __name__ == "__main__":
    unittest.main(verbosity=2)
