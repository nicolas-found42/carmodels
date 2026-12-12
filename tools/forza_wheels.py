"""Assemble static stock wheels, tires and brakes from the FM4 disc assets.

The shipped database binds stock wheel media and four measured hub pivots to
each car. The highest-detail rim and tire meshes are authored as size templates.
This preview fits those meshes to the shipped stock dimensions.
"""

import math
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

import numpy as np
from forza_model import Mesh, decode

# Database positions use +Z forward. Native model space uses -Z forward.
PART_CORNER = {5: "lf", 6: "rf", 7: "rr", 8: "lr"}
CORNER_ORDER = ("lf", "rf", "lr", "rr")
# FM4's 15-inch model tires have a bead radius of about 0.194 m.
BEAD_CLEARANCE = 0.0035
EMBEDDED_WHEEL_BODIES = {
    "ben_8litre_31_slod": "980e041cb70948380163d25a0eed453155e79970e8c2729416d86c90dbf9e823",
    "bun_warthog_10_slod": "4703899e16cad5e0c5883c6aeb96298eea0364616e9718956523ddf12239a279",
}


@dataclass(frozen=True)
class TireSize:
    width: float
    rim: float
    outer: float

    @classmethod
    def from_database(cls, width_mm, aspect, diameter_inches):
        width = width_mm / 1000
        rim = diameter_inches * 0.0127
        outer = rim + width * aspect / 100
        if not 0.05 < width < 1 or not 0.1 < rim < outer < 1:
            raise ValueError("implausible Forza stock tire size")
        return cls(width, rim, outer)


@dataclass(frozen=True)
class StockSpec:
    wheel: str
    front: TireSize
    rear: TireSize
    pivots: dict[str, tuple[float, float, float]]


@dataclass
class WheelPart:
    role: str
    member: str
    assets: dict[str, bytes]
    meshes: list[Mesh]
    archive: str


def read_stock(path):
    """Read the stock wheel join and exact corner coordinates from gamedb.slt."""
    uri = Path(path).resolve().as_uri() + "?mode=ro&immutable=1"
    db = sqlite3.connect(uri, uri=True)
    try:
        pivots = {}
        for car_id, part, x, y, z in db.execute("""
            SELECT Ordinal, PartId, PartPosX, PartPosY, PartPosZ
            FROM CarPartPositions WHERE PartId IN (5, 6, 7, 8)
        """):
            corner = PART_CORNER[part]
            by_corner = pivots.setdefault(car_id, {})
            if corner in by_corner or not all(map(math.isfinite, (x, y, z))):
                raise ValueError(f"invalid wheel pivot for car {car_id} {corner}")
            by_corner[corner] = (x, y, -z)
        out = {}
        for row in db.execute("""
            SELECT c.Id, c.MediaName, w.MediaName,
                c.FrontTireWidthMM, c.FrontTireAspect, c.FrontWheelDiameterIN,
                c.RearTireWidthMM, c.RearTireAspect, c.RearWheelDiameterIN
            FROM Data_Car c LEFT JOIN List_Wheels w ON w.ID = c.StockWheelID
        """):
            car_id, code, wheel, *sizes = row
            if not all(sizes) or not code or not wheel:
                continue
            code = code.casefold()
            if code in out:
                raise ValueError(f"duplicate Forza car media {code}")
            out[code] = StockSpec(
                wheel.casefold(),
                TireSize.from_database(*sizes[:3]),
                TireSize.from_database(*sizes[3:]),
                pivots.get(car_id, {}),
            )
    finally:
        db.close()
    return out


def _member(assets, candidates):
    return next((name for name in candidates if name in assets), None)


def _model_asset(loader, codes):
    for code in dict.fromkeys(codes):
        assets = loader(code)
        if assets:
            member = _member(
                assets, (code + ".carbin", code.removesuffix("_slod") + "_s.carbin")
            )
            if member is None:
                raise ValueError(f"Forza wheel archive {code} has no matching model")
            return code, member, assets
    raise ValueError(f"no Forza wheel archive for {codes[0]}")


def _radius(positions):
    return np.linalg.norm(positions[:, 1:], axis=1)


def _span(meshes):
    vertices = np.concatenate([mesh.positions for mesh in meshes])
    radius = _radius(vertices)
    return float(np.ptp(vertices[:, 0])), float(radius.min()), float(radius.max())


def _wheel_draws(data, *, lod):
    return [
        mesh
        for mesh in decode(data, lod)
        if not mesh.material.casefold().removeprefix("chrome_").startswith("blur")
    ]


def _fallback_specs(code, car_files, wheel_model):
    """Recover dimensions from the embedded LOD1 wheel when DB rows are absent."""
    main = car_files.get(f"{code}.carbin")
    preview = (
        [mesh for mesh in decode(main, 1) if mesh.section.casefold() == "wheel"]
        if main
        else _wheel_draws(wheel_model, lod=1)
    )
    tire = [mesh for mesh in preview if mesh.material.casefold() in ("tire", "tyre")]
    if not tire:
        raise ValueError(f"no native LOD1 tire for {code}")
    width, inner, outer = _span(tire)
    if not 0 < inner < outer or not 0 < width:
        raise ValueError(f"invalid native LOD1 tire bounds for {code}")
    return TireSize(width, inner - BEAD_CLEARANCE, outer)


def _xml_pivots(code, assets, front, rear):
    if "physics/maxdata.xml" not in assets:
        raise ValueError(f"missing native wheel pivot data for {code}")
    misc = ET.fromstring(assets["physics/maxdata.xml"]).find("Misc")
    center = misc.find("BottomCenterWheelbasePos") if misc is not None else None
    if center is None:
        raise ValueError(f"missing wheelbase center for {code}")
    x, y, z = (float(center.attrib[axis]) for axis in "xyz")
    half_base = float(misc.attrib["Wheelbase"]) / 2
    pivots = {}
    for axle, size, z_sign in (("Front", front, -1), ("Rear", rear, 1)):
        half_track = (float(misc.attrib[f"{axle}TrackOuter"]) - size.width) / 2
        ride = float(misc.attrib[f"{axle}StockRideHeight"])
        if not 0.3 < half_base < 3.5 or not 0.15 < half_track < 2 or not 0 <= ride < 1:
            raise ValueError(f"implausible wheelbase, track, or ride height for {code}")
        for side, sign in (("l", -1), ("r", 1)):
            pivots[side + axle[0].lower()] = (
                x + sign * half_track,
                y + size.outer - ride,
                -z + z_sign * half_base,
            )
    return pivots


def _sized_from_model(assets, pivots, front, rear):
    """Use modeled dimensions when the source declares a non-unit tire scale."""
    # Two shipped carattribs files have an unrelated unfinished XML tag at
    # EOF. The Tires element is optional for this fit and DB sizing is still
    # available for those archives.
    try:
        attrs = ET.fromstring(assets.get("carattribs.xml", b"<CarAttributes/>"))
    except ET.ParseError:
        return front, rear
    tires = attrs.find("Tires")
    if tires is None or "physics/maxdata.xml" not in assets:
        return front, rear
    dimensions = ET.fromstring(assets["physics/maxdata.xml"]).find("Misc")
    sized = []
    for axle, size in (("Front", front), ("Rear", rear)):
        scale = float(tires.attrib.get(f"{axle}TireScale", "1"))
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f"invalid {axle.lower()} tire scale")
        if scale == 1:
            sized.append(size)
            continue
        left, right = (pivots[side + axle[0].lower()] for side in "lr")
        # Track and ride height already describe the resulting native fit.
        # Reading the scale as another multiplier would apply it twice.
        width = float(dimensions.attrib[f"{axle}TrackOuter"]) - abs(right[0] - left[0])
        outer = (
            float(dimensions.attrib[f"{axle}StockRideHeight"])
            + (left[1] + right[1]) / 2
        )
        if not 0.05 < width < 1 or not size.rim + BEAD_CLEARANCE < outer < 1:
            raise ValueError(f"implausible scaled {axle.lower()} tire dimensions")
        sized.append(TireSize(width, size.rim, outer))
    return tuple(sized)


def _transform(mesh, pivot, *, side=1, width_scale=1, radial_scale=1, radial_offset=0):
    """Fit the radial profile and transform normals by the inverse Jacobian."""
    positions = mesh.positions.copy()
    normals = mesh.normals.copy()
    positions[:, 0] *= width_scale
    normals[:, 0] /= width_scale
    if radial_offset:
        radius = _radius(positions)
        if (radius <= 1e-7).any():
            raise ValueError("native tire contains a vertex on the wheel axis")
        unit = positions[:, 1:] / radius[:, None]
        normal_radial = (normals[:, 1:] * unit).sum(axis=1)[:, None] * unit
        tangential_scale = (radial_scale + radial_offset / radius)[:, None]
        positions[:, 1:] *= tangential_scale
        normals[:, 1:] = (
            normal_radial / radial_scale
            + (normals[:, 1:] - normal_radial) / tangential_scale
        )
    else:
        positions[:, 1:] *= radial_scale
        normals[:, 1:] /= radial_scale
    # The template's outboard face points toward -X. Rotating it 180 degrees
    # about Y places its face outward on the right and preserves winding.
    positions[:, ::2] *= side
    normals[:, ::2] *= side
    positions += np.asarray(pivot, dtype=np.float32)
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    return replace(mesh, positions=positions, normals=normals)


def _tire_builder(loader, candidates):
    archive, member, assets = _model_asset(loader, candidates)
    tire = _wheel_draws(assets[member], lod=0)
    if not tire:
        raise ValueError(f"no LOD0 tire mesh for {member}")
    width, inner, outer = _span(tire)
    if not 0 < inner < outer or not 0 < width:
        raise ValueError(f"degenerate native tire geometry for {member}")
    if archive.endswith("_slod"):
        # The high-detail tire archives ship geometry without a diffuse image.
        # Its regular counterpart supplies the native tread and sidewall maps.
        assets = {
            **{
                name: data
                for name, data in loader(archive.removesuffix("_slod")).items()
                if name.endswith("_clr.xds")
            },
            **assets,
        }

    def place(corner, size, pivot):
        # The bead seats slightly outside the nominal rim radius, as seen in
        # the tire template's 15-inch reference geometry.
        bead = size.rim + BEAD_CLEARANCE
        scale = (size.outer - bead) / (outer - inner)
        return WheelPart(
            f"tire_{corner}",
            member,
            assets,
            [
                _transform(
                    mesh,
                    pivot,
                    side=1 if corner.startswith("l") else -1,
                    width_scale=size.width / width,
                    radial_scale=scale,
                    radial_offset=bead - scale * inner,
                )
                for mesh in tire
            ],
            archive,
        )

    return place


def _embedded_parts(code, base, car_files, wheel_loader, spec):
    body = car_files.get(f"{base}_s_lod0.carbin", b"")
    if sha256(body).hexdigest() != EMBEDDED_WHEEL_BODIES[code]:
        raise ValueError(f"changed Forza body with embedded wheels: {code}")
    if base == "ben_8litre_31":
        # The body carbin contains both axles' complete wheels and the spare.
        return []
    if spec is None:
        raise ValueError("missing Warthog tire dimensions")
    # SLOD-only Warthog has complete rims in its body and a stub wheel carbin.
    # The DB positions belong to a different, shorter and narrower wheelbase.
    # These centers were measured at the circular bead seats of the pinned body
    # geometry. The disc's H1 Alpha off-road tire is a static tread substitute.
    # The tire dimensions are from the Warthog's own database row.
    place_tire = _tire_builder(wheel_loader, ["tireahum_h1alpha_06_slod"])
    out = []
    for corner in CORNER_ORDER:
        front = corner.endswith("f")
        x = -0.986 if corner.startswith("l") else 0.986
        pivot = (x, 0.3275, -1.6891 if front else 1.5379)
        out.append(place_tire(corner, spec.front if front else spec.rear, pivot))
    return out


def assemble_wheels(code, car_files, wheel_loader, spec=None):
    """Return transformed native parts with material lookup scoped to each archive.

    All member names and wheel lookup keys are normalized to lowercase. The
    wheel loader returns an archive member map or an empty map if absent.
    """
    code = code.casefold()
    base = code.removesuffix("_slod")
    slod = code != base
    if code in EMBEDDED_WHEEL_BODIES:
        return _embedded_parts(code, base, car_files, wheel_loader, spec)
    stock_wheel = spec.wheel if spec else base
    rim_code, rim_member, rim_assets = _model_asset(
        wheel_loader,
        [stock_wheel + "_slod", stock_wheel] if slod else [stock_wheel],
    )
    rim = _wheel_draws(rim_assets[rim_member], lod=0)
    if not rim:
        raise ValueError(f"no LOD0 wheel mesh for {rim_member}")
    rim_width, _, rim_radius = _span(rim)
    if not rim_radius > 0 or not rim_width > 0:
        raise ValueError(f"degenerate native rim geometry for {rim_member}")
    # The model's separate tire lookup is keyed by CAR media, even when the
    # stock rim comes from a different car's wheel archive.
    tire_candidates = ["tirea" + base]
    if slod:
        tire_candidates = ["tirea" + base + "_slod", *tire_candidates, "tirea_slod"]
    tire_candidates.append("tirea")
    place_tire = _tire_builder(wheel_loader, tire_candidates)
    front = (
        spec.front if spec else _fallback_specs(base, car_files, rim_assets[rim_member])
    )
    rear = spec.rear if spec else front
    pivots = (
        spec.pivots
        if spec and spec.pivots.keys() == set(PART_CORNER.values())
        else None
    )
    if not pivots:
        pivots = _xml_pivots(code, car_files, front, rear)
    front, rear = _sized_from_model(car_files, pivots, front, rear)
    out = []
    for corner in CORNER_ORDER:
        side = 1 if corner.startswith("l") else -1
        size = front if corner.endswith("f") else rear
        pivot = pivots[corner]
        bead = size.rim + BEAD_CLEARANCE
        out.append(
            WheelPart(
                f"rim_{corner}",
                rim_member,
                rim_assets,
                [
                    _transform(
                        mesh,
                        pivot,
                        side=side,
                        width_scale=size.width / rim_width,
                        radial_scale=bead / rim_radius,
                    )
                    for mesh in rim
                ],
                rim_code,
            )
        )
        out.append(place_tire(corner, size, pivot))
        # The dedicated brake models already carry the correct handedness and
        # orientation for their named corners. They are authored hub-local.
        for role in ("caliper", "rotor"):
            stem = f"{base}_{role}{corner}"
            member = _member(
                car_files,
                (f"{stem}_s_lod0.carbin", f"{stem}_lod0.carbin")
                if slod
                else (f"{stem}_lod0.carbin",),
            )
            if member is None:
                raise ValueError(f"missing native {role} for {code} {corner}")
            meshes = decode(car_files[member], 0)
            if not meshes:
                raise ValueError(f"no native {role} draw for {code} {corner}")
            out.append(
                WheelPart(
                    f"{role}_{corner}",
                    member,
                    car_files,
                    [_transform(mesh, pivot) for mesh in meshes],
                    code,
                )
            )
    return out
