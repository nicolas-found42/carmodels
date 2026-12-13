"""Resolve FM4 catalogue metadata from the disc's SQLite and English LSB2 tables.

The supplied-disc profile has table IDs 0xCD49 for Data_Car and 0x3323 for
List_CarMake. ForzaStudio EVO's StringTable and ColorPicker describe the
string-key and RRGGBB conventions. The first stock paint uses the sRGB to
linear conversion as a static glTF interpretation of the native RGB values.
"""

from collections import defaultdict
from contextlib import closing
import re
import sqlite3
import struct

from forza_zip import iter_zip


LSB_HEADER = struct.Struct(">4s8I")
LSB_ENTRY = struct.Struct(">HI")
TOKEN = re.compile(r"_&([0-9]{1,10})")


def parse_strings(data):
    """Read only section A, whose sorted keys index UTF-16BE text."""
    if len(data) < 44:
        raise ValueError("truncated LSB2 string table")
    magic, version, kind, start, width, duplicate_start, names, comments, order = (
        LSB_HEADER.unpack_from(data)
    )
    if (magic, version, kind, start, width, duplicate_start) != (
        b"LSB2",
        0x01000000,
        0x02000000,
        36,
        4,
        36,
    ):
        raise ValueError("unsupported LSB2 header")
    span, count = struct.unpack_from(">II", data, start)
    index_start = start + 8
    text_start = index_start + (count + 1) * LSB_ENTRY.size
    end = start + span
    if (
        not 0 < count < 0xFFFF
        or not text_start + 2 <= end <= len(data)
        or any(
            offset and not end <= offset < len(data)
            for offset in (names, comments, order)
        )
    ):
        raise ValueError("LSB2 section A bounds differ")
    index = list(LSB_ENTRY.iter_unpack(data[index_start:text_start]))
    last_key, last_offset = index[-1]
    if (
        last_key != 0xFFFF
        or index[0][1] != 0
        or text_start + 2 * last_offset != end - 2
        or data[end - 2 : end] != b"\0\0"
    ):
        raise ValueError("invalid LSB2 string sentinel")

    out = {}
    for (key, offset), (next_key, next_offset) in zip(index, index[1:]):
        if key >= next_key or not offset < next_offset <= last_offset:
            raise ValueError("LSB2 keys or string offsets are out of order")
        lo, hi = text_start + 2 * offset, text_start + 2 * next_offset
        if data[hi - 2 : hi] != b"\0\0":
            raise ValueError("unterminated LSB2 string")
        try:
            value = data[lo : hi - 2].decode("utf-16-be")
        except UnicodeDecodeError as exc:
            raise ValueError("invalid LSB2 string encoding") from exc
        if "\0" in value:
            raise ValueError("embedded LSB2 string terminator")
        out[key] = value
    return out


def resolve_token(value, table_id, strings):
    match = TOKEN.fullmatch(value or "")
    token = int(match[1]) if match else -1
    if token >> 16 != table_id:
        raise ValueError("FM4 database string token has wrong table ID")
    resolved = strings.get(token & 0xFFFF, "").strip()
    if not resolved:
        raise ValueError("FM4 database string token has no English text")
    return resolved


def rgb8(word):
    if not isinstance(word, int) or not 0 <= word <= 0xFFFFFF:
        raise ValueError("FM4 factory color is outside RRGGBB")
    return [(word >> shift) & 255 for shift in (16, 8, 0)]


def linear_srgb(channel):
    channel /= 255
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def factory_colors(db):
    exceptions = defaultdict(list)
    for ordinal, sequence, second, second_rgb, stripe, stripe_rgb in db.execute(
        """SELECT Ordinal, Sequence, HasColor2, Color2, HasStripe, ColorStripe
           FROM Combo_Colors_Exceptions ORDER BY Ordinal, Sequence, ID"""
    ):
        if second not in (0, 1) or stripe not in (0, 1):
            raise ValueError("invalid FM4 extra paint flag")
        extra = {}
        if second:
            extra["secondary_srgb8"] = rgb8(second_rgb)
        if stripe:
            extra["stripe_srgb8"] = rgb8(stripe_rgb)
        if extra:
            exceptions[ordinal, sequence].append(extra)

    result = defaultdict(list)
    for car_id, sequence, metallic, rgb, base, damage, color_class in db.execute(
        """SELECT Ordinal, Sequence, Metallic, RGB, BaseTexture, DamageTexture, ColorClassId
           FROM Combo_Colors ORDER BY Ordinal, Sequence, ID"""
    ):
        paints = result[car_id]
        if sequence <= (paints[-1]["sequence"] if paints else 0):
            raise ValueError("duplicate or invalid FM4 factory color sequence")
        if metallic not in (0, 1):
            raise ValueError("invalid FM4 metallic flag")
        color = rgb8(rgb)
        paints.append(
            {
                "sequence": sequence,
                "srgb8": color,
                "linear": [linear_srgb(channel) for channel in color],
                "metallic": bool(metallic),
                "base_texture": base,
                "damage_texture": damage,
                "color_class_id": color_class,
                "extras": exceptions.get((car_id, sequence), []),
            }
        )
    return result


def join_metadata(db, names, makes):
    paints_by_car = factory_colors(db)
    result = {}
    for car_id, code, year, name, make, livery, race_livery in db.execute(
        """SELECT ID, MediaName, Year, DisplayName, MakeName, HasLivery, HasRaceLivery
           FROM Data_Car ORDER BY ID"""
    ):
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]+", code):
            raise ValueError("invalid FM4 database media name")
        key = code.lower()
        if key in result:
            raise ValueError("duplicate FM4 database media name")
        if not isinstance(year, int) or not 1800 <= year <= 3000:
            raise ValueError("invalid FM4 database model year")
        model = resolve_token(name, 0xCD49, names)
        manufacturer = resolve_token(make, 0x3323, makes)
        already_named = re.search(
            r"(?<!\w)" + re.escape(manufacturer) + r"(?!\w)", model, re.I
        )
        display_name = (
            model
            if model.startswith("#") or already_named
            else f"{manufacturer} {model}"
        )
        paints = paints_by_car.get(car_id, [])
        row = {
            "display_name": display_name,
            "manufacturer": manufacturer,
            "model_name": model,
            "year": year,
            "native_id": car_id,
            "factory_colors": paints,
        }
        if paints:
            first = paints[0]
            # Special body atlases, stripes, and race liveries need their own
            # native shader/texture assembly before the RGB can be applied.
            if (
                (livery, race_livery) == (0, 0)
                and isinstance(first["base_texture"], str)
                and first["base_texture"].lower() == "nodamage.tga"
                and not first["extras"]
            ):
                row["paint"] = first["linear"]
        result[key] = row
    return result


def read_names(root):
    """Read native FM4 metadata keyed by case-insensitive archive identity."""
    media = root / "disc1" / "Media"
    archive = media / "StringTables" / "EN.zip"
    needed = {"data_car.str", "list_carmake.str"}
    strings = {}
    for name, data in iter_zip(archive):
        key = name.lower()
        if key in needed:
            strings[key] = parse_strings(data)
    if strings.keys() != needed:
        raise ValueError("FM4 English archive lacks car or manufacturer strings")

    path = media / "db" / "gamedb.slt"
    if not path.is_file():
        raise FileNotFoundError(path)
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        return join_metadata(db, strings["data_car.str"], strings["list_carmake.str"])
