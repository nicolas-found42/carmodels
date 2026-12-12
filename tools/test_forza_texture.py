"""Synthetic XDS payload, shader bytecode and material-ownership controls."""

from importlib.util import find_spec
from struct import pack, pack_into
import unittest

from forza_texture import ShaderLibrary, TextureError, decode, effect_samplers, header


def xds(
    width,
    height,
    fmt,
    endian,
    *,
    pitch=32,
    packed=False,
    tiled=True,
    base=0,
    mips=0,
    max_level=0,
    length=8192,
):
    return bytearray(
        pack(
            ">13I",
            3,
            1,
            0,
            0,
            0,
            0,
            0,
            int(tiled) << 31 | (pitch // 32) << 22 | 2,
            base << 12 | endian << 6 | fmt,
            (height - 1) << 13 | (width - 1),
            0,
            max_level << 6,
            mips << 12 | int(packed) << 11 | 0x200,
        )
    ) + bytearray(length)


def fxobj(technique, *samplers):
    """One pass, one vertex shader and one pixel shader with sampler registers."""
    data = bytearray(0x500)
    marker, vertex, pixel = 0x40, 0x200, 0x250
    name_base = marker + 12
    block_base = marker + 28
    data[marker : marker + 4] = bytes.fromhex("a3d70141")
    data[0x80 : 0x80 + len(technique)] = technique.encode()
    data[0xB0:0xB4] = b"draw"
    pack_into(">5I", data, 0xC0, 0x80 - name_base, 1, 0, 0, 0xD8 - name_base)
    pack_into(">5I", data, 0xD8, 0xB0 - name_base, 0, 0x100 - block_base, 0, 0)
    pack_into(
        ">3I", data, 0x100, 0xFFFFFFFF, vertex + 8 - block_base, pixel + 8 - block_base
    )
    pack_into(">I", data, vertex, 0x102A1101)
    pack_into(">I", data, pixel, 0x102A1100)
    pack_into(">I", data, vertex + 16, 32)
    pack_into(">I", data, pixel + 16, 32)
    pack_into(">I", data, vertex + 36 + 8, 0xFFFE0300)
    constants = pixel + 36
    pack_into(">3I", data, constants + 8, 0xFFFF0300, len(samplers), 20)
    names = 0x360
    for i, sampler in enumerate(samplers):
        pack_into(">IH", data, constants + 20 + 20 * i, names - constants, 3)
        data[names : names + len(sampler)] = sampler.encode()
        names += len(sampler) + 1
    return bytes(data)


DEFINITIONS = b"""<TextureDefinitions>
  <LightsSampler>
    <Texture value="lights.xds" searchPath="%CARFOLDER%" loadFlags="LOD15"/>
    <Texture value="lights_LOD0.xds" searchPath="%CARFOLDER%" loadFlags="LOD0"/>
    <Texture value="lights_s_LOD0.xds" searchPath="%CARFOLDER%" loadFlags="SuperLOD"/>
  </LightsSampler>
  <BumperFrameSampler>
    <Texture value="bumper_frame.xds" searchPath="%SHAREDCARFOLDER%" loadFlags="!SuperLOD"/>
  </BumperFrameSampler>
  <CockpitInteriorHiSampler>
    <Texture value="interior_lod0.xds" searchPath="%CARFOLDER%" loadFlags="Cockpit & !SuperLOD"/>
  </CockpitInteriorHiSampler>
</TextureDefinitions>"""


class TextureHeaderTests(unittest.TestCase):
    def test_header_fields(self):
        info = header(
            xds(17, 19, 53, 1, pitch=128, packed=True, base=1, mips=2, max_level=3)
        )
        self.assertEqual(
            (info.width, info.height, info.pitch, info.format), (17, 19, 128, 53)
        )
        self.assertEqual((info.base_page, info.mip_page, info.max_level), (1, 2, 3))
        self.assertTrue(info.tiled and info.packed)
        self.assertEqual(info.endian, 1)

    def test_corrupt_header_is_rejected(self):
        data = xds(8, 8, 53, 1)
        for offset, replacement, expected in (
            (0, 4, "invalid XDS resource header"),
            (0x1C, 0, "pitch is narrower"),
            (0x20, 63, "unsupported XDS format"),
            (0x30, 0, "not a single 2D texture"),
        ):
            changed = data.copy()
            pack_into(">I", changed, offset, replacement)
            with (
                self.subTest(offset=offset),
                self.assertRaisesRegex(TextureError, expected),
            ):
                header(changed)
        with self.assertRaisesRegex(TextureError, "truncated XDS header"):
            header(data[:51])


@unittest.skipUnless(
    find_spec("numpy") and find_spec("PIL"), "NumPy and Pillow required for pixels"
)
class PixelTests(unittest.TestCase):
    def test_tiled_odd_size_bc1_uses_physical_tile_and_color_endianness(self):
        data = xds(12, 5, 51, 1)
        # Neighboring top-row blocks occupy offsets 0, 8, and 32 in an
        # 8-byte Xenos tile. The shorter row at logical y=4 begins at 16.
        for offset, color in ((0, 0xF800), (8, 0x07E0), (32, 0x001F), (16, 0xFFFF)):
            pack_into(">H", data, 52 + offset, color)
        image = decode(data)
        self.assertEqual(image.size, (12, 5))
        self.assertEqual(
            [image.getpixel(point) for point in ((0, 0), (4, 0), (8, 0), (0, 4))],
            [
                (255, 0, 0, 255),
                (0, 255, 0, 255),
                (0, 0, 255, 255),
                (255, 255, 255, 255),
            ],
        )

    def test_packed_base_and_next_level_sample_different_blocks(self):
        data = xds(4, 4, 51, 1, packed=True, max_level=2)
        # Square packed mip zero starts at x=16 texels (block x=4);
        # mip one starts at x=8 texels (block x=2). Their addresses
        # differ even though both images fit in one compressed block.
        pack_into(">H", data, 52 + 256, 0xF800)
        pack_into(">H", data, 52 + 32, 0x001F)
        self.assertEqual(decode(data).getpixel((3, 3)), (255, 0, 0, 255))
        self.assertEqual(decode(data, level=1).getpixel((1, 1)), (0, 0, 255, 255))
        with self.assertRaisesRegex(TextureError, "outside declared range"):
            decode(data, level=3)

    def test_independent_base_and_mip_pages_in_linear_uncompressed_texture(self):
        data = xds(2, 2, 50, 2, tiled=False, base=1, mips=2, max_level=1, length=12288)
        data[52 + 4096 : 52 + 4104] = bytes.fromhex("8040201060503020")
        data[52 + 4352 : 52 + 4356] = bytes.fromhex("ff010203")
        data[52 + 8192 : 52 + 8196] = bytes.fromhex("feaa5522")
        image = decode(data)
        self.assertEqual(image.getpixel((0, 0)), (64, 32, 16, 128))
        self.assertEqual(image.getpixel((1, 0)), (80, 48, 32, 96))
        self.assertEqual(image.getpixel((0, 1)), (1, 2, 3, 255))
        self.assertEqual(decode(data, level=1).getpixel((0, 0)), (170, 85, 34, 254))

    def test_xenos_single_channel_surface(self):
        data = xds(2, 2, 2, 0, tiled=False)
        data[52:54] = b"\x01\x24"
        data[308:310] = b"\x69\xff"
        image = decode(data)
        self.assertEqual(
            [image.getpixel((x, y)) for y in range(2) for x in range(2)],
            [
                (1, 1, 1, 255),
                (36, 36, 36, 255),
                (105, 105, 105, 255),
                (255, 255, 255, 255),
            ],
        )

    def test_bc2_bc3_bc4_bc5_channels(self):
        bc_cases = (
            (19, bytes.fromhex("777777777777777700f8000000000000"), (255, 0, 0, 119)),
            (53, bytes.fromhex("7f0000000000000000f8000000000000"), (255, 0, 0, 127)),
            (59, bytes.fromhex("8000000000000000"), (128, 128, 128, 255)),
            (49, bytes.fromhex("80000000000000004000000000000000"), (128, 64, 0, 255)),
        )
        for fmt, raw, rgba in bc_cases:
            with self.subTest(format=fmt):
                data = xds(4, 4, fmt, 1)
                data[52 : 52 + len(raw)] = b"".join(
                    raw[i : i + 2][::-1] for i in range(0, len(raw), 2)
                )
                self.assertEqual(decode(data).getpixel((1, 2)), rgba)

    def test_truncated_tiled_payload_does_not_zero_fill(self):
        data = xds(32, 5, 51, 1, length=128)
        with self.assertRaisesRegex(TextureError, "tiled block exceeds the payload"):
            decode(data)


class ShaderTests(unittest.TestCase):
    def test_effect_resolves_exact_pass_sampler_and_rejects_broken_link(self):
        data = fxobj("car_paint", "BaseSampler", "LightsSampler")
        self.assertEqual(
            effect_samplers(data), {"car_paint": {"basesampler", "lightssampler"}}
        )
        control = bytearray(data)
        pack_into(">3I", control, 0x100, 0xFFFFFFFF, 0, 0)
        self.assertEqual(effect_samplers(control), {})
        control = bytearray(data)
        # A register set other than sampler must not participate.
        pack_into(">H", control, 0x250 + 36 + 20 + 4, 2)
        self.assertEqual(effect_samplers(control), {"car_paint": {"lightssampler"}})

    def test_bindings_follow_shaders_lod_qualifiers_and_archive_ownership(self):
        library = ShaderLibrary(
            {
                "body.fxobj": fxobj("body", "BaseSampler"),
                "shaders_v16.fxobj": fxobj("lamp", "LightsSampler"),
                "lamp.fxobj": fxobj("lamp", "BumperFrameSampler"),
                "shaders_slod_v16.fxobj": fxobj("lamp", "LightsSampler"),
                "bumper.fxobj": fxobj("bumper", "BaseSampler", "BumperFrameSampler"),
                "cockpit_body.fxobj": fxobj("cockpit_body", "CockpitInteriorHiSampler"),
                "tread.fxobj": fxobj("tread", "TreadSampler"),
            },
            {"textures.xml": DEFINITIONS, "bumper_frame.xds": b"shared"},
        )
        car = {
            "lights.xds": b"low",
            "Lights_LOD0.xds": b"high",
            "lights_s_LOD0.xds": b"slod",
            "nodamage_lod0.xds": b"paint-mask",
            "Bumper_frame.xds": b"wrong",
            "Interior_LOD0.xds": b"cabin",
            "wheel_lod0.xds": b"wrong",
        }
        res = library.resolver(
            car, wheel={"Wheel_LOD0.xds": b"wheel"}, tire={"TreadA_clr.xds": b"tire"}
        )
        self.assertEqual(res.lookup("LAMP", lod=3).data, b"low")
        self.assertEqual(res.lookup("LAMP").data, b"high")
        self.assertEqual(
            library.resolver(car, superlod=True).lookup("lamp").data, b"slod"
        )
        self.assertEqual(res.lookup("bumper").scope, "shared")
        self.assertEqual(res.lookup("bumper").data, b"shared")
        self.assertEqual(res.lookup("body").data, b"paint-mask")
        alternate = library.resolver(
            {**car, "nodamage_blue_lod0.xds": b"blue"}, base="nodamage_blue"
        )
        self.assertEqual(alternate.lookup("body").data, b"blue")
        self.assertEqual(res.lookup("body", cockpit=True).data, b"cabin")
        self.assertEqual(res.lookup("rim").data, b"wheel")
        self.assertEqual(res.lookup("tread").data, b"tire")
        self.assertIsNone(res.lookup("missing"))
        self.assertIsNone(library.resolver(car).lookup("rim"))
        self.assertIsNone(library.resolver({}).lookup("lamp"))

    def test_invalid_texture_definition_is_rejected(self):
        shaders = {"lamp.fxobj": fxobj("lamp", "LightsSampler")}
        with self.assertRaisesRegex(TextureError, "unknown load condition"):
            ShaderLibrary(
                shaders, {"textures.xml": DEFINITIONS.replace(b"LOD15", b"Unknown")}
            )
        with self.assertRaisesRegex(
            TextureError, "no valid Forza car shader techniques"
        ):
            ShaderLibrary({"lamp.fxobj": b""}, {"textures.xml": DEFINITIONS})


if __name__ == "__main__":
    unittest.main(verbosity=2)
