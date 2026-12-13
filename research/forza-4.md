# Forza Motorsport 4 disc extraction and showroom models

The local input pair is `games/forza-4/raw/fm4-disc-1.iso` and
`games/forza-4/raw/fm4-disc-2.iso`. Microsoft's manual describes Disc 1 as the
play disc and Disc 2 as installable content. Treat the two inputs as separate
provenance sources even when their content uses the same vehicle name.
[Microsoft game manual](https://download.microsoft.com/download/F/9/9/F99AB8F0-5191-4EDD-B312-7A9B9E4784FA/Forza4_MNL_EN-PEGI.pdf#page=2)

Both supplied discs yielded **526 static showroom models covering 503 native
vehicle identities**. The source catalog counts 501 standard models and 25
Autovista models. Twenty-three Autovista models have a standard counterpart.
The standard inventory includes the disc's Volkswagen NULL CAR placeholder.
The Autovista-only entries are the Bentley 8 Litre and the Warthog.

## Method

1. **Disc and content packages.** This repository already has an XDVDFS reader
   in `tools/xdvdfs.py`. FM4 Recomp's setup code identifies four PIRS packages
   under `content/0000000000000000/4d530910/00000002` on its supported Disc 2.
   Its read-only STFS extractor checks data and hash-table blocks against the
   package's SHA-1 hash tree. The local extractor uses XDVDFS for both discs,
   verifies the selected STFS blocks, and records the disc and package offsets,
   member locations and SHA-256 values in the private extraction index.
   [Disc 2 setup script](https://github.com/retronative/fm4-recomp/blob/4bdc741c3321b15466188ec10e9bace11df9db3b/scripts/prepare_disc2.sh#L5-L34)
   [STFS extractor](https://github.com/retronative/fm4-recomp/blob/4bdc741c3321b15466188ec10e9bace11df9db3b/survey/stfs_extract.py#L44-L99)

2. **Vehicle archive.** The reference reader locates members through the
   little-endian PKZIP central directory. Stored entries are direct bytes.
   Method 21 entries use Microsoft LZX. A full frame has a two-byte big-endian
   compressed length. A partial frame has a `0xff` prefix followed by the
   uncompressed and compressed lengths, each two bytes big-endian. The
   reference removes the frame headers and decodes the payload as one stream,
   keeping the decoder state across frames with a 17-bit window and a zero
   reset interval. The local reader wraps the validated frames in a temporary
   Cabinet for `cabextract` and checks the output length and original ZIP CRC.
   [Container format](https://github.com/ItsNotPaths/carbin-garage/blob/932b4e7836fa14a9e391e18a839eeded74ba115b/docs/FORZA_LZX_FORMAT.md#L1-L56)
   [ZIP implementation](https://github.com/ItsNotPaths/carbin-garage/blob/932b4e7836fa14a9e391e18a839eeded74ba115b/src/carbin_garage/core/zip21.nim#L114-L168)
   [LZX wrapper](https://github.com/ItsNotPaths/carbin-garage/blob/932b4e7836fa14a9e391e18a839eeded74ba115b/src/carbin_garage/core/lzx.nim#L1-L34)

3. **Mesh decode.** The reader handles the supplied big-endian carbin types with
   28- and 32-byte vertex strides. Sections have separate LOD0 and lower-LOD
   vertex pools that share the section transform. Following ForzaStudio EVO,
   compute each position as `offset + (lo + hi) / 2 + snorm(xyz) * snorm(w) * length(hi - lo) / 2`.
   The per-pool remapping proposed by carbin-garage stretched rim-only
   meshes during the local comparison. For the 1997 Acura NSX, the shared
   transform gives a rim radius of about 0.195 m. Remapping the rim pool to
   the full section bounds takes it to about 0.300 m, nearly the tire radius.
   The local reader also applies the stored UV transforms, handles triangle
   lists and strip restarts, and retains native section and material names.
   [FM4 vertex and section format](https://github.com/ItsNotPaths/carbin-garage/blob/932b4e7836fa14a9e391e18a839eeded74ba115b/docs/FM4_CARBIN_CONDENSED.md#L26-L175)
   [ForzaStudio EVO position transform](https://github.com/gandaina/ForzaStudio-EVO/blob/88ed7e887b36372fbfcd7192bec3903b8e685d5c/ForzaStudio/CarbinModel.cs#L1044-L1077)

4. **Assembly.** Each static scene uses the exterior and cockpit LOD0 draws
   with stock-named panels. The four hub pivots come from `CarPartPositions`
   joined through `Ordinal = Data_Car.ID`. Part IDs 5, 6, 7 and 8 correspond to
   left front, right front, right rear and left rear. The converter flips the
   database Z sign to match the carbin's negative-Z-forward coordinate frame.
   The database also specifies stock rim media and front and rear tire sizes.
   The preview fits those meshes to the stock dimensions and translates the
   per-corner native calipers and rotors from their hub-local origins. The
   2003 Subaru #77 Impreza uses measured dimensions from its authored track
   and ride heights because it declares non-unit tire scale.
   [Car archive importer and wheel placement](https://github.com/ItsNotPaths/carbin-garage/blob/932b4e7836fa14a9e391e18a839eeded74ba115b/src/carbin_garage/orchestrator/importwc.nim#L240-L347)

5. **Textures and paint.** The XDS reader decodes the Xenos fetch constants,
   block addressing, endianness and mip layouts. The static material resolver
   follows the car, shared shader, rim and tire inputs to select diffuse images.
   The showroom embeds the selected base mips as PNGs. Seven standard models
   specify alternate factory body atlases. The converter selects those by
   the first factory color's `BaseTexture`. English make and vehicle names come
   from the Disc 1 string tables. The GLB retains ordered factory color records,
   including secondary and stripe fields. Eligible generic body paints use
   `KHR_materials_variants` with sRGB colors converted to linear values.
   [XDS implementation](https://github.com/ItsNotPaths/carbin-garage/blob/932b4e7836fa14a9e391e18a839eeded74ba115b/src/carbin_garage/core/xds.nim#L40-L239)

## Source manifest

| Source | Revision and role |
| --- | --- |
| [Microsoft game manual](https://download.microsoft.com/download/F/9/9/F99AB8F0-5191-4EDD-B312-7A9B9E4784FA/Forza4_MNL_EN-PEGI.pdf#page=2) | Original publisher manual, Disc 1 and Disc 2 roles |
| [FM4 Recomp](https://github.com/retronative/fm4-recomp/tree/4bdc741c3321b15466188ec10e9bace11df9db3b) | GPL-3.0-or-later. Disc 2 package layout and verified STFS reading |
| [carbin-garage](https://github.com/ItsNotPaths/carbin-garage/tree/932b4e7836fa14a9e391e18a839eeded74ba115b) | GPL-3.0-or-later. Method-21 ZIP, FM4 carbin, XDS and glTF assembly. Documents a CLI `import <car.zip> --profile fm4` entry point |
| [ForzaStudio EVO](https://github.com/gandaina/ForzaStudio-EVO/tree/88ed7e887b36372fbfcd7192bec3903b8e685d5c) | GPL-3.0, with MIT notice for the original 4.6 base. C# cross-check for CARBIN parsing and whole-car glTF/GLB. Its documented setup asks for separate `xds.dll` and `xcompress.dll` |
| [Forza Studio 4.0](https://codeescape.com/) | Mike Davis's 2012 release announcement reports Forza Motorsport 4 extraction of cars, wheels, brakes, rotors, calipers and textures. It links the original C# source |
| [FM4CarModelTools](https://github.com/soulbrix/FM4CarModelTools/blob/02fa464ce0b5ec7c944cc728dd4fb2566a3554cc/README.md) | Python section-level OBJ export with LOD and materials. Its author documents a sibling `fm4carbin` parser dependency |

## Local evidence

The repository's XDVDFS reader found both inputs at 8,738,846,720 bytes
each, with an XGD3 game partition at byte offset `0x02080000`. The counts
below come from file records, excluding directory records. The PIRS magic
was checked by reading the first four bytes of each Disc 2 package.

| Input | Outer files | Relevant entries |
| --- | ---: | --- |
| `fm4-disc-1.iso` | 4,065 | 319 ZIPs under `Media/cars/`, 442 ZIPs under `Media/wheels/`, and `Media/db/gamedb.slt` |
| `fm4-disc-2.iso` | 94 | Four PIRS packages in `content/0000000000000000/4d530910/00000002/`, at 730,218,496, 840,794,112, 579,788,800 and 854,151,168 bytes in filename order |

The extraction retained 1,069 play-disc files and 12 install-disc entries,
including four DLC ZIPs, four localization ZIPs and four `zipmount.xml`
files. The archive counts include shared resources, driver assets and wheel
templates. The disc extractor retains `Driver.zip` as source evidence and the
car converter skips it. A central-directory read of `ACU_NSX_97.zip` found
35 method-21 members and one stored member, including `physics/maxdata.xml`.

The Disc 1 database begins with the SQLite 3 signature. A read-only query
joined `Data_Car.MediaName = ACU_NSX_97` to `List_Wheels.ID = 147` through
`Data_Car.StockWheelID`. The wheel row is marked stock and its `MediaName`
is `ACU_NSX_97`. The car row specifies 215/45R16 in front and 245/40R17 in
the rear. The database's model and make fields use localization tokens. The
ForzaStudio EVO reference resolves the low 16 bits of an `_&<id>` to text in
the corresponding LSB2 table, selecting `List_CarMake` for
`Data_Car.MakeName`. Disc 1 carries the English string archive at
`Media/StringTables/EN.zip`.
[ForzaStudio EVO string table reader](https://github.com/gandaina/ForzaStudio-EVO/blob/88ed7e887b36372fbfcd7192bec3903b8e685d5c/ForzaStudio/StringTable.cs#L76-L116)

The wheel assembly sweep produced four rims, four tires, four calipers and
four rotors for 524 of the 526 models. The Autovista Bentley 8 Litre has both
axles' wheels and the side-mounted spare in its body mesh. The Autovista
Warthog has embedded rims and a stub wheel resource. Its preview uses the
disc's H1 Alpha off-road tread fitted to measured positions on the Warthog
model and sized from the Warthog's database record.

The local XDS sweep decoded 11,548 base mips and 85,063 additional declared
mips with zero decoder errors. The source index records the triangle and
embedded-image counts for each GLB, plus the SHA-256 of each GLB, its exterior
and its cockpit carbin.
[Forza Motorsport 4 source index](../dealership/public/forza-4/index.json)

## Reproduce locally

Place the two ISOs at the paths above. Keep the private extraction and the
temporary decoding workspace local. Install `cabextract` on `PATH`. The
conversion used Python 3.14, NumPy 2.5.5 and Pillow 13.0.0.

```sh
uv venv .scratch/forza-4-venv --python 3.14
source .scratch/forza-4-venv/bin/activate
uv pip install numpy==2.5.5 pillow==13.0.0
python3 tools/forza_discs.py
python3 tools/forza.py
python3 tools/import_forza.py
python3 tools/build_model_catalog.py
python3 tools/build_dealership.py
python3 tools/build_game_paints.py
```

For an existing source catalog, `python3 tools/forza.py --check` rederives
and compares the GLBs and index. To replace the previews intentionally, use
`python3 tools/forza.py --refresh` and register the new pins with
`python3 tools/import_forza.py --upgrade-unedited`. Run the three catalog
builds again. The dealership and recovered library both expose the
**Forza Motorsport 4** filter.

## Fidelity limits

The showroom geometry uses the highest-detail static exterior and cockpit
models. Alternate kits, lower LODs, damage, steering and suspension motion,
and animations remain in the native resources. Rim and tire sizing uses
static fits. Original Warthog tread remains unverified. The three Warthog patterns use their own colored
atlases directly. Multiplication by the swatch made the vehicle almost black
in an earlier render. The Bentley and Sagaris custom paint slots use approximate
factory colors. The Sagaris angle-dependent shift remains unresolved. Native
secondary colors, stripes, complex liveries, glass, lights, paint finishes
and shader and lighting response need runtime evidence. The mip sweep used
this decoder and establishes successful decoding across the archive set.
An independent per-pixel comparison remains open.
