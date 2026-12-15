"""Deterministic catalog of real installed vanilla Automation 3D interior fixtures.

Every asset GUID, material GUID, fixture category, and local bounding box in this
module was extracted directly from Automation build 25030173 (`pakchunk0`,
`pakchunk5`, and `pakchunk10`). No GUIDs are invented.

Coordinate convention (Automation `.car` / UE4 local space, units = centimeters):
  - ``+X``: vehicle LEFT  (LHD driver side)
  - ``-X``: vehicle RIGHT (RHD driver side)
  - ``+Y``: vehicle FRONT
  - ``-Y``: vehicle REAR
  - ``+Z``: UP

Fixture row wire format (1-indexed Lua table, 29 standard fields + optional 30):
  - ``1``: PreviewUID (32-char uppercase hex GUID)
  - ``2..4``: Position (X, Y, Z in cm)
  - ``5..7``: Rotation (Pitch, Roll, Yaw in degrees)
  - ``8..10``: Scale (X, Y, Z)
  - ``11``: Mirrored (bool)
  - ``12``: Layer (float)
  - ``13``: RotationAngle / 2D angle (float)
  - ``14``: TypeString (e.g. ``EFixtureType::EFT_INTERIOR``)
  - ``15``: Materials (Table: slot_key -> paint/material UID)
  - ``16``: InstanceGUID (32-char uppercase hex GUID)
  - ``17``: FavouriteGUID (32-char uppercase hex GUID or 32 zeros)
  - ``18``: Locked (bool)
  - ``19``: Cardinal (bool)
  - ``20``: CardinalIncludesUp (bool)
  - ``21``: SteamModID (bytes, empty for vanilla)
  - ``22``: Fixture3DPlacementEnabled (bool; True for free 3D interior placement)
  - ``23``: SlotToLightTypeMap (Table)
  - ``24``: AdditionalData (bytes)
  - ``25``: CustomName (bytes)
  - ``26``: nil
  - ``27``: Reserved string (bytes)
  - ``28``: DepthOffset (float)
  - ``29``: Distance3DModeEnabled (bool)
  - ``30``: ExportData (optional Table for native BeamNG prop animation)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import struct
from typing import Any


CATALOG_BUILD_ID = "25030173"
CATALOG_SCHEMA_VERSION = 1

EMPTY_GUID = "0" * 32
_GUID_RE = re.compile(r"^[0-9A-F]{32}$")

# Native Automation camera export positioner fixtures (hardcoded in
# FixtureData::GetDriverCamFixture and FixtureData::GetBonnetCamFixture).
DRIVER_CAM_POSITIONER_UID = "E478C206423C0F3588A10AA14B74D1C7"
BONNET_CAM_POSITIONER_UID = "5A867C2749A7589A97103CB0177A25AB"

# Real vanilla CustomPaint base material GUIDs (pakchunk5/CustomPaints/*)
# used in Trim.PaintParameters.Paints[uid][3].
INTERIOR_CUSTOM_PAINT_BASE_UIDS: dict[str, str] = {
    "leather": "AAD6D43C4C81FAC76B6FB5AD8316FD19",       # CP_Leather
    "cloth": "97687AFB4ADC0542ECBB3383C0C22510",         # CP_Cloth
    "plastic_matte": "9A992F2C4C9E45A1F54288851EED6063", # CP_Plastic_Matte
    "carbon": "47CA113E4756B6B59F5BD3B15F397E69",        # CP_Carbon
    "chrome": "C9B14BF04FAE8EAF308F0EBC9398C7EE",        # CP_Chrome
    "aluminium": "FCEB72B04BAC57C58A1C08B894580FB4",     # CP_Aluminium
    "steel": "B3DC48384CB50A151A684BA1891AC5B5",         # CP_Steel
}

# Real vanilla Panel_Materials_Data_Asset built-in material UIDs (pakchunk5).
PANEL_BUILTIN_MATERIAL_UIDS: dict[str, str] = {
    "plastic_matte": "591BAD6644D2DAC323B28CBA71AABB3E",
    "plastic_black": "E9845FF2400353FD03E2C1832B82C86A",
    "chrome": "2E8F73384AA6C29EBC3E689372A3FEA9",
    "carbon": "163DE49943E733083B9DDA8B69193E0A",
    "anodized_metal": "3479F69C4A0347817B2A8FBAB28A93E5",
}

FIXTURE_ROW_FIELDS: dict[int, str] = {
    1: "PreviewUID",
    2: "PosX",
    3: "PosY",
    4: "PosZ",
    5: "RotPitch",
    6: "RotRoll",
    7: "RotYaw",
    8: "ScaleX",
    9: "ScaleY",
    10: "ScaleZ",
    11: "Mirrored",
    12: "Layer",
    13: "RotationAngle",
    14: "TypeString",
    15: "Materials",
    16: "InstanceGUID",
    17: "FavouriteGUID",
    18: "Locked",
    19: "Cardinal",
    20: "CardinalIncludesUp",
    21: "SteamModID",
    22: "Fixture3DPlacementEnabled",
    23: "SlotToLightTypeMap",
    24: "AdditionalData",
    25: "CustomName",
    26: "NilReserved",
    27: "ReservedStr",
    28: "DepthOffset",
    29: "Distance3DModeEnabled",
    30: "ExportData",
}

VALID_INTERIOR_ROLES: frozenset[str] = frozenset({
    "dashboard",
    "dash_top",
    "cluster_hood",
    "steering_wheel",
    "steering_column",
    "seat_front",
    "seat_rear",
    "gauge_cluster",
    "console",
    "shifter",
    "pedals",
    "floor",
    "firewall",
    "radio",
    "camera_positioner",
})


@dataclass(frozen=True)
class InteriorAsset:
    """Verified vanilla 3D interior fixture asset with measured geometry metadata."""

    uid: str
    role: str
    name: str
    asset_path: str
    fixture_type: str
    bbox_min: tuple[float, float, float]
    bbox_max: tuple[float, float, float]
    default_yaw: float = 0.0
    default_pitch: float = 0.0
    style_tags: tuple[str, ...] = ("standard",)
    year_min: int = 1946
    year_max: int = 2025
    material_slots: tuple[str, ...] = ()
    symmetric_x: bool = True
    supports_prop_animation: bool = False
    preserve_native_graphics: bool = False

    @property
    def size(self) -> tuple[float, float, float]:
        return (
            round(self.bbox_max[0] - self.bbox_min[0], 3),
            round(self.bbox_max[1] - self.bbox_min[1], 3),
            round(self.bbox_max[2] - self.bbox_min[2], 3),
        )

    @property
    def center_offset(self) -> tuple[float, float, float]:
        """Local offset from mesh pivot (0,0,0) to its geometric bounding-box center."""
        return (
            round((self.bbox_min[0] + self.bbox_max[0]) * 0.5, 3),
            round((self.bbox_min[1] + self.bbox_max[1]) * 0.5, 3),
            round((self.bbox_min[2] + self.bbox_max[2]) * 0.5, 3),
        )


@dataclass(frozen=True)
class InteriorCatalog:
    """Deterministic collection of verified vanilla interior assets."""

    build_id: str
    schema_version: int
    assets: tuple[InteriorAsset, ...]

    def by_role(self, role: str) -> tuple[InteriorAsset, ...]:
        return tuple(asset for asset in self.assets if asset.role == role)

    def by_uid(self, uid: str) -> InteriorAsset | None:
        target = uid.upper()
        for asset in self.assets:
            if asset.uid == target:
                return asset
        return None

    def select_candidates(
        self,
        role: str,
        *,
        template: str | None = None,
        year: int | None = None,
        require_symmetric: bool = False,
        require_prop_animation: bool = False,
    ) -> tuple[InteriorAsset, ...]:
        """Return deterministically ordered candidates matching role/template/era."""
        pool = [a for a in self.assets if a.role == role]
        if require_symmetric:
            sym = [a for a in pool if a.symmetric_x]
            if sym:
                pool = sym
        if require_prop_animation:
            anim = [a for a in pool if a.supports_prop_animation]
            if anim:
                pool = anim
        if template:
            tagged = [a for a in pool if template in a.style_tags]
            if tagged:
                pool = tagged
        if year is not None:
            era_match = [a for a in pool if a.year_min <= year <= a.year_max]
            if era_match:
                pool = era_match
        return tuple(sorted(pool, key=lambda a: a.uid))


# Verified vanilla assets from Automation build 25030173 (pakchunk10).
# Every bbox_min/bbox_max was measured directly from the StaticMesh
# FPositionVertexBuffer (or AssetRegistry ApproxSize when in sibling chunks).
_VERIFIED_INTERIOR_ASSETS: tuple[InteriorAsset, ...] = (
    # --- Full Dashboards (symmetric across X so LHD & RHD share identical base) ---
    # Verified from Probe 1 exported DAE (`dd8b0_bodymesh.dae`): MB_InteriorBits
    # TDB* meshes have their detailed driver-facing side oriented along +Y at yaw=0,
    # so default_yaw=180.0 turns the sculpted dashboard face directly toward the driver (-Y).
    InteriorAsset(
        uid="B50F9EF340D21313B1F5F9BB94B343DA",
        role="dashboard",
        name="TDB2_FPD",
        asset_path="3D_Interior/MB_InteriorBits/TDB2_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-71.4, -22.5, -11.3),
        bbox_max=(71.4, 11.7, 18.4),
        default_yaw=180.0,
        style_tags=("standard", "compact", "classic", "van_utility"),
        year_min=1965,
        year_max=2005,
        material_slots=("panel_1", "panel_2", "panel_3"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="F405927A4D406C0D70074BB75F6C040D",
        role="dashboard",
        name="TDB3_FPD",
        asset_path="3D_Interior/MB_InteriorBits/TDB3_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-71.4, -21.3, -4.6),
        bbox_max=(71.4, 15.7, 18.5),
        default_yaw=180.0,
        style_tags=("standard", "compact", "sports"),
        year_min=1975,
        year_max=2025,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="488559C54EB9292313BD56BC3B9A9CA7",
        role="dashboard",
        name="TDB4_FPD",
        asset_path="3D_Interior/MB_InteriorBits/TDB4_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-72.2, -22.2, -8.2),
        bbox_max=(72.2, 10.8, 20.9),
        default_yaw=180.0,
        style_tags=("standard", "sports", "luxury"),
        year_min=1985,
        year_max=2025,
        material_slots=("panel_1", "panel_2", "panel_3"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="8B54006F4A1550CA3B3964A53B9235F5",
        role="dashboard",
        name="TDB10_FPD",
        asset_path="3D_Interior/MB_InteriorBits/TDB10_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-71.4, -15.0, -2.0),
        bbox_max=(71.4, 5.9, 24.7),
        default_yaw=180.0,
        style_tags=("classic", "van_utility", "compact"),
        year_min=1946,
        year_max=1995,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="57C8A20D4F8F56B5D68B5B8152DBB41F",
        role="dashboard",
        name="TDB11_FPD",
        asset_path="3D_Interior/MB_InteriorBits/TDB11_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-71.4, -15.7, -1.7),
        bbox_max=(71.4, 3.6, 23.8),
        default_yaw=180.0,
        style_tags=("classic", "van_utility", "standard"),
        year_min=1946,
        year_max=2000,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="764369454E22CBE4D0B230B07F3A80DE",
        role="dashboard",
        name="TDB6_FPD",
        asset_path="3D_Interior/MB_InteriorBits/TDB6_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-71.4, -18.0, -17.3),
        bbox_max=(71.4, 15.4, 22.9),
        default_yaw=180.0,
        style_tags=("van_utility", "standard", "sports"),
        year_min=1980,
        year_max=2025,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    # --- Dash Top Cowl / Windscreen Shelf ---
    InteriorAsset(
        uid="1DCD9F3F40EE6C6E96A590B3BC538492",
        role="dash_top",
        name="Dashboard_1_Basic",
        asset_path="3D_Interior/Dashboards/Dashboard_1_Basic",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-77.8, -43.5, -4.6),
        bbox_max=(77.8, -0.3, 3.2),
        default_yaw=0.0,
        style_tags=("standard", "compact", "van_utility", "classic"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="AC0437AA4E234DCC778B0E904B1BD9B0",
        role="dash_top",
        name="Dashboard_1_Smooth",
        asset_path="3D_Interior/Dashboards/Dashboard_1_Smooth",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-77.9, -43.5, -4.6),
        bbox_max=(77.9, -0.3, 3.2),
        default_yaw=0.0,
        style_tags=("sports", "standard", "luxury"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="B8855DBC44287E354F46928FF12F3093",
        role="dash_top",
        name="Dashboard_3_Basic",
        asset_path="3D_Interior/Dashboards/Dashboard_3_Basic",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-73.3, -43.5, -4.6),
        bbox_max=(73.3, -0.3, 3.2),
        default_yaw=0.0,
        style_tags=("compact", "classic", "standard"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    # --- Driver-side Instrument Cluster Hood ---
    InteriorAsset(
        uid="26DBBC744F605B4263E5D19BA4B2B357",
        role="cluster_hood",
        name="Fixture3D_Dashboard_01_FPD",
        asset_path="3D_Interior/Dash/Fixture3D_Dashboard_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-17.4, -26.8, -26.1),
        bbox_max=(28.2, 8.2, 13.2),
        default_yaw=0.0,
        style_tags=("standard", "sports", "classic"),
        material_slots=("panel_1",),
        symmetric_x=False,
    ),
    # --- Steering Wheels (all centered on X=0, Z=0; rim extends toward +Y so yaw=180 faces driver) ---
    InteriorAsset(
        uid="6F47BE0B40645833695F62AD9EAAF5BA",
        role="steering_wheel",
        name="Lenkrad_001_BP",
        asset_path="3D_Interior/JD_Interior_Bits/Steering_Wheels/Lenkrad_001_BP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-20.2, 0.0, -20.2),
        bbox_max=(20.2, 11.2, 20.2),
        default_yaw=180.0,
        default_pitch=-20.0,
        style_tags=("standard", "compact", "van_utility"),
        year_min=1975,
        year_max=2015,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="528B31C446ABCBB08AF4D180ACB8AB47",
        role="steering_wheel",
        name="Lenkrad_002_BP",
        asset_path="3D_Interior/JD_Interior_Bits/Steering_Wheels/Lenkrad_002_BP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-20.2, 0.0, -20.2),
        bbox_max=(20.2, 11.2, 20.2),
        default_yaw=180.0,
        default_pitch=-20.0,
        style_tags=("standard", "luxury", "van_utility"),
        year_min=1980,
        year_max=2025,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="7523DF914EF1AC86EE6D66AD1DE79F04",
        role="steering_wheel",
        name="Lenkrad_003_BP",
        asset_path="3D_Interior/JD_Interior_Bits/Steering_Wheels/Lenkrad_003_BP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-20.2, 0.0, -20.2),
        bbox_max=(20.2, 11.2, 20.2),
        default_yaw=180.0,
        default_pitch=-18.0,
        style_tags=("sports", "standard", "compact"),
        year_min=1975,
        year_max=2025,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="FD0AEEA14C560E3DF0B4ACB6E567AEEF",
        role="steering_wheel",
        name="Lenkrad_004_BP",
        asset_path="3D_Interior/JD_Interior_Bits/Steering_Wheels/Lenkrad_004_BP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-20.2, 0.0, -20.2),
        bbox_max=(20.2, 12.0, 20.2),
        default_yaw=180.0,
        default_pitch=-20.0,
        style_tags=("sports", "compact", "classic"),
        year_min=1970,
        year_max=2010,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="3CB4EA1143277C61E0896DBA1F13072A",
        role="steering_wheel",
        name="Lenkrad_005_BP",
        asset_path="3D_Interior/JD_Interior_Bits/Steering_Wheels/Lenkrad_005_BP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-20.2, 0.0, -20.2),
        bbox_max=(20.2, 11.2, 20.2),
        default_yaw=180.0,
        default_pitch=-22.0,
        style_tags=("classic", "van_utility", "compact"),
        year_min=1960,
        year_max=1998,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="DBA1B71944046C10A6A6AFA500D3EC3B",
        role="steering_wheel",
        name="Interior_steering_wheel_classic_01_FPD",
        asset_path="3D_Interior/SteeringWheels/Interior_steering_wheel_classic_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-23.4, 0.0, -23.4),
        bbox_max=(23.4, 8.6, 23.4),
        default_yaw=180.0,
        default_pitch=-24.0,
        style_tags=("classic", "van_utility"),
        year_min=1946,
        year_max=1982,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
    ),
    InteriorAsset(
        uid="9064BBC74350FE48326D40B32598695E",
        role="steering_wheel",
        name="Fixture3D_ClassicSteeringWheel_03_FPD",
        asset_path="3D_Interior/SteeringWheels/Fixture3D_ClassicSteeringWheel_03_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-22.9, -1.3, -23.0),
        bbox_max=(23.1, 8.5, 23.0),
        default_yaw=180.0,
        default_pitch=-22.0,
        style_tags=("classic", "sports"),
        year_min=1950,
        year_max=1988,
        material_slots=(),
        symmetric_x=True,
        supports_prop_animation=True,
    ),
    InteriorAsset(
        uid="ADE5357B4EE190B48E25C6A9E323AFD3",
        role="steering_wheel",
        name="Interior_steering_wheel_modern_01_FPD",
        asset_path="3D_Interior/SteeringWheels/Interior_steering_wheel_modern_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-20.6, 0.0, -20.6),
        bbox_max=(20.6, 7.1, 20.6),
        default_yaw=180.0,
        default_pitch=-18.0,
        style_tags=("sports", "standard", "compact"),
        year_min=1995,
        year_max=2025,
        material_slots=("panel_1",),
        symmetric_x=True,
        supports_prop_animation=True,
    ),
    # --- Steering Column ---
    InteriorAsset(
        uid="E32561DD4C3166BA5E29CB92607B06DB",
        role="steering_column",
        name="Fixture3D_ClassicSteeringColumn_01_FPD",
        asset_path="3D_Interior/SteeringWheels/Fixture3D_ClassicSteeringColumn_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-15.0, -2.9, -5.5),
        bbox_max=(17.1, 22.7, 20.0),
        default_yaw=180.0,
        default_pitch=-20.0,
        style_tags=("standard", "classic", "compact", "sports", "van_utility"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    # --- Front Seats (pivot at floor Z=0, backrest at -Y, facing +Y forward!) ---
    InteriorAsset(
        uid="EEB00F9140FD0BEAAF8A98A85FC5EA73",
        role="seat_front",
        name="Fixture3D_Seat_Front_Classic_01_FPD",
        asset_path="3D_Interior/Seats/Fixture3D_Seat_Front_Classic_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-24.8, -36.4, -0.1),
        bbox_max=(23.7, 28.6, 66.0),
        default_yaw=0.0,
        style_tags=("classic", "compact", "van_utility", "standard"),
        year_min=1946,
        year_max=2000,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="87A5F55A4AE1D787D92B4187B30483B5",
        role="seat_front",
        name="A_01_Siege_AV_Berline_CPP",
        asset_path="3D_Interior/MrA_InteriorBits/Seats/A_01_Siege_AV_Berline_CPP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-27.0, -38.0, 0.0),
        bbox_max=(27.0, 38.0, 79.0),
        default_yaw=0.0,
        style_tags=("standard", "compact", "van_utility", "luxury"),
        year_min=1975,
        year_max=2025,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="CD80874D47919638D27FCCA1C7104199",
        role="seat_front",
        name="A_02_Siege_AV_Coupe_CPP",
        asset_path="3D_Interior/MrA_InteriorBits/Seats/A_02_Siege_AV_Coupe_CPP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-27.0, -38.0, 0.0),
        bbox_max=(27.0, 38.0, 79.0),
        default_yaw=0.0,
        style_tags=("sports", "standard", "compact"),
        year_min=1975,
        year_max=2025,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="527BE43F48840A34285CB58F7FBD1691",
        role="seat_front",
        name="Siege_02AV00_CPP",
        asset_path="3D_Interior/MrA_InteriorBits/Misc/Siege_02AV00_CPP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-26.0, -35.5, 0.0),
        bbox_max=(26.0, 35.5, 91.0),
        default_yaw=0.0,
        style_tags=("sports",),
        year_min=1980,
        year_max=2025,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="CAD04070454F926956FDCEA45DDD2992",
        role="seat_front",
        name="A_17_Siege_independant_CPP",
        asset_path="3D_Interior/MrA_InteriorBits/Seats/A_17_Siege_independant_CPP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-28.5, -38.0, 0.0),
        bbox_max=(28.5, 38.0, 83.0),
        default_yaw=0.0,
        style_tags=("van_utility", "luxury"),
        year_min=1980,
        year_max=2025,
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    # --- Rear Bench Seats ---
    InteriorAsset(
        uid="72DB00274C458F39ADC55BBB2B8BB576",
        role="seat_rear",
        name="Fixture3D_Seat_Back_Classic_01_FDP",
        asset_path="3D_Interior/Seats/Fixture3D_Seat_Back_Classic_01_FDP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-63.0, -32.8, -0.2),
        bbox_max=(63.0, 32.8, 59.0),
        default_yaw=0.0,
        style_tags=("classic", "standard", "compact", "van_utility"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="807DD290426E782ADDE5AEBAA78CCD34",
        role="seat_rear",
        name="A_05_Banquette_accoudoir_ouvert_CPP",
        asset_path="3D_Interior/MrA_InteriorBits/Seats/A_05_Banquette_accoudoir_ouvert_CPP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-62.8, -31.5, -1.0),
        bbox_max=(62.8, 46.1, 79.4),
        default_yaw=0.0,
        style_tags=("standard", "luxury", "van_utility"),
        year_min=1980,
        year_max=2025,
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    # --- Instrument Clusters / Speedometers ---
    # CRITICAL (verified from Probe 1 `dd8b0_bodymesh.dae` emissive dial normals):
    # Speedo* meshes have pivot at bottom-left (X=[0..W], Z=[0..H]) and their
    # emissive dial faces have normal +Y at yaw=0 (backface-culled from driver!).
    # Setting default_yaw=180.0 turns the glowing dials cleanly toward -Y (facing
    # the driver directly, reading normally left-to-right; NEVER mirrored!).
    InteriorAsset(
        uid="F9B055A2479D6915DBE8D997F46CDD0C",
        role="gauge_cluster",
        name="Speedo10_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Speedo10_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(0.0, -0.5, 0.0),
        bbox_max=(29.8, 0.0, 10.4),
        default_yaw=180.0,
        style_tags=("standard", "compact", "van_utility"),
        year_min=1975,
        year_max=2025,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="FED8DEA74922D62C5DE99D98EFE07FE6",
        role="gauge_cluster",
        name="Speedo11_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Speedo11_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(0.0, -0.2, 0.0),
        bbox_max=(34.6, 0.0, 13.3),
        default_yaw=180.0,
        style_tags=("standard", "sports", "luxury"),
        year_min=1985,
        year_max=2025,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="625A545E47CBAAFB52EA2BB4DA1C2A4C",
        role="gauge_cluster",
        name="Speedo12_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Speedo12_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(0.0, -0.4, 0.0),
        bbox_max=(35.2, 0.0, 9.7),
        default_yaw=180.0,
        style_tags=("sports", "standard"),
        year_min=1980,
        year_max=2025,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="46CB95594D4F45AA72FFF180029963EF",
        role="gauge_cluster",
        name="Speedo13_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Speedo13_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(0.0, 0.0, 0.0),
        bbox_max=(32.4, 0.0, 12.8),
        default_yaw=180.0,
        style_tags=("classic", "compact", "van_utility"),
        year_min=1950,
        year_max=2000,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="1568A6904394FCE28305AF8705B50DDF",
        role="gauge_cluster",
        name="Speedo6_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Speedo6_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(0.0, -0.3, 0.0),
        bbox_max=(30.7, 0.3, 9.6),
        default_yaw=180.0,
        style_tags=("classic", "compact", "standard"),
        year_min=1946,
        year_max=1995,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="CA469DF84AA724F7728B8EA26F027B54",
        role="gauge_cluster",
        name="Speedo3_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Speedo3_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(0.0, 0.0, 0.0),
        bbox_max=(42.7, 0.0, 10.0),
        default_yaw=180.0,
        style_tags=("classic", "van_utility", "luxury"),
        year_min=1955,
        year_max=1995,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="EF221001000000010000000000000000",
        role="gauge_cluster",
        name="ABScreensFPD_Race",
        asset_path="3D_Interior/Autobeam_Race_Screen/Fixtures/ABScreensFPD_Race",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-6.9, 0.0, -3.5),
        bbox_max=(6.9, 0.0, 4.3),
        default_yaw=180.0,
        style_tags=("sports",),
        year_min=2000,
        year_max=2025,
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    # --- Center Consoles ---
    InteriorAsset(
        uid="BF7A2EE641ABE65D6304CE80957088E8",
        role="console",
        name="Fixture3D_Console_Classic_01_FPD",
        asset_path="3D_Interior/Misc/Fixture3D_Console_Classic_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-10.3, -30.9, -0.1),
        bbox_max=(10.2, 30.9, 17.7),
        default_yaw=0.0,
        style_tags=("classic", "compact", "standard"),
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="222B4F5D4646BC05736ACC9E9C3D923D",
        role="console",
        name="Milieu1_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Milieu1_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-10.6, -19.3, -6.8),
        bbox_max=(10.6, 42.9, 24.9),
        default_yaw=0.0,
        style_tags=("standard", "sports", "luxury"),
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="C7630A93413A9D344A75D580CEE43691",
        role="console",
        name="Milieu5_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Milieu5_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-8.9, -26.9, -9.6),
        bbox_max=(8.9, 38.7, 15.3),
        default_yaw=0.0,
        style_tags=("compact", "sports", "standard"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="E71D85BA47962FDC7EB923A9F4808255",
        role="console",
        name="Milieu9_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Milieu9_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-9.6, -28.9, -6.2),
        bbox_max=(9.6, 38.7, 8.8),
        default_yaw=0.0,
        style_tags=("van_utility", "classic", "compact"),
        material_slots=("panel_1", "panel_2"),
        symmetric_x=True,
    ),
    # --- Gear Shifters ---
    InteriorAsset(
        uid="4EDFEF5A46F321315A8831A362AC5F1D",
        role="shifter",
        name="Vitesse2_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Vitesse2_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-6.7, -6.7, -1.3),
        bbox_max=(6.7, 6.4, 18.9),
        default_yaw=0.0,
        style_tags=("standard", "compact", "classic"),
        material_slots=(),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="46F63360499DA7339E38849101A0E324",
        role="shifter",
        name="Vitesse4_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Vitesse4_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-4.1, -4.2, -1.5),
        bbox_max=(4.1, 3.9, 15.5),
        default_yaw=0.0,
        style_tags=("sports", "compact"),
        material_slots=(),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="6B363F3241E4FBF4FB6F8A9366FFB5F1",
        role="shifter",
        name="Vitesse7_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Vitesse7_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-6.7, -6.9, -1.4),
        bbox_max=(6.7, 6.4, 17.9),
        default_yaw=0.0,
        style_tags=("standard", "van_utility", "luxury"),
        material_slots=(),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="F5F28024409165636DAE039E2F318162",
        role="shifter",
        name="Vitesse9_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Vitesse9_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-3.9, -10.6, -4.4),
        bbox_max=(5.7, 4.4, 18.5),
        default_yaw=0.0,
        style_tags=("classic", "van_utility"),
        material_slots=(),
        symmetric_x=True,
    ),
    # --- Pedals ---
    InteriorAsset(
        uid="1754D1B14CA935C18C3758AF341E7A04",
        role="pedals",
        name="Fixture3D_Pedals_01_FPD",
        asset_path="3D_Interior/Dash/Fixture3D_Pedals_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-11.7, -11.6, -5.3),
        bbox_max=(9.2, 3.3, 11.0),
        default_yaw=0.0,
        style_tags=("standard", "compact", "sports", "classic", "van_utility"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="CEA05954401EC2A219CC299FC403E511",
        role="pedals",
        name="Pedales1_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Pedales1_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-19.5, -11.0, -10.3),
        bbox_max=(14.6, 6.8, 14.1),
        default_yaw=0.0,
        style_tags=("standard", "sports", "van_utility"),
        material_slots=(),
        symmetric_x=True,
    ),
    # --- Floor / Lower Cabin Pan & Firewall Bulkhead ---
    InteriorAsset(
        uid="332C69DA4FB0D5DE9629DAABA7AA7350",
        role="floor",
        name="RB_MDIK_Floor_Base_Group_FPD",
        asset_path="3D_Interior/RB_Interior_Bits/RB_MDIK_Floor/Floor_Group/RB_MDIK_Floor_Base_Group_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-60.7, -72.9, 0.0),
        bbox_max=(60.7, -0.1, 23.7),
        default_yaw=0.0,
        style_tags=("standard", "compact", "sports", "classic", "van_utility"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="995DA37E43CE397E2D4F4F9F8CA8130D",
        role="floor",
        name="RB_MDIK_Floor_Base_Floor_FPF",
        asset_path="3D_Interior/RB_Interior_Bits/RB_MDIK_Floor/Floor_mod/RB_MDIK_Floor_Base_Floor_FPF",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-60.7, -11.5, 0.0),
        bbox_max=(60.7, 11.5, 0.5),
        default_yaw=0.0,
        style_tags=("van_utility", "compact"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    InteriorAsset(
        uid="8FCF68904FD23AD58349D4A79E26B3F5",
        role="firewall",
        name="Fixture3D_Middle_Panel_01_FPD",
        asset_path="3D_Interior/Dash/Fixture3D_Middle_Panel_01_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-42.9, -16.1, 1.2),
        bbox_max=(76.3, 14.4, 40.2),
        default_yaw=0.0,
        style_tags=("standard", "compact", "sports", "classic", "van_utility"),
        material_slots=("panel_1",),
        symmetric_x=False,
    ),
    InteriorAsset(
        uid="4939E05647821A481B629C8107C42A90",
        role="firewall",
        name="RB_MDIK_Floor_Pedals_Group_FF_FPD",
        asset_path="3D_Interior/RB_Interior_Bits/RB_MDIK_Floor/Floor_Group/RB_MDIK_Floor_Pedals_Group_FF_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-12.0, -72.9, 0.0),
        bbox_max=(20.3, 0.0, 45.3),
        default_yaw=0.0,
        style_tags=("standard", "compact", "sports", "classic", "van_utility"),
        material_slots=("panel_1",),
        symmetric_x=True,
    ),
    # --- Radio / Center Stack Detail ---
    # Verified from Probe 1 `dd8b0_bodymesh.dae`: Radio1_FPD face normal is +Y at yaw=0,
    # so default_yaw=180.0 faces the driver cleanly (-Y).
    InteriorAsset(
        uid="B38CE6C445FCEDB09DE9078209E42E5B",
        role="radio",
        name="Radio1_FPD",
        asset_path="3D_Interior/MB_InteriorBits/Radio1_FPD",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-8.9, -7.6, -5.0),
        bbox_max=(8.9, 1.7, 0.1),
        default_yaw=180.0,
        style_tags=("standard", "compact", "classic", "van_utility", "sports"),
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    InteriorAsset(
        uid="796F5B384E44E174C42559B11A13DD1D",
        role="radio",
        name="Radio_01_BP",
        asset_path="3D_Interior/JD_Interior_Bits/Radio/Radio_01_BP",
        fixture_type="EFixtureType::EFT_INTERIOR",
        bbox_min=(-9.0, -6.0, -2.4),
        bbox_max=(9.0, 2.7, 2.4),
        default_yaw=180.0,
        style_tags=("standard", "luxury", "classic"),
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
    # --- Native Automation Driver Camera Export Positioner ---
    InteriorAsset(
        uid=DRIVER_CAM_POSITIONER_UID,
        role="camera_positioner",
        name="BP_DriverCamPositioner_Preview",
        asset_path="Misc/CameraPositioners/BP_DriverCamPositioner/BP_DriverCamPositioner_Preview",
        fixture_type="EFixtureType::EFT_TRIM_MISC",
        bbox_min=(-6.8, -20.5, -5.7),
        bbox_max=(6.7, 4.8, 9.6),
        default_yaw=0.0,
        style_tags=("standard", "compact", "sports", "classic", "van_utility"),
        material_slots=(),
        symmetric_x=True,
        preserve_native_graphics=True,
    ),
)


def validate_interior_catalog(catalog: InteriorCatalog) -> list[str]:
    """Validate structural integrity of an InteriorCatalog; returns list of errors."""
    errors: list[str] = []
    seen_uids: set[str] = set()
    for asset in catalog.assets:
        if not _GUID_RE.fullmatch(asset.uid) or asset.uid == EMPTY_GUID:
            errors.append(f"Invalid GUID {asset.uid!r} on {asset.name}")
        if asset.uid in seen_uids:
            errors.append(f"Duplicate GUID {asset.uid!r}")
        seen_uids.add(asset.uid)
        if asset.role not in VALID_INTERIOR_ROLES:
            errors.append(f"Unknown interior role {asset.role!r} on {asset.name}")
        dx, dy, dz = asset.size
        if dx < 0 or dy < 0 or dz < 0 or (dx == 0 and dy == 0 and dz == 0):
            errors.append(f"Degenerate bounds on {asset.name}: {asset.size}")
        if asset.preserve_native_graphics and asset.material_slots:
            errors.append(f"Asset {asset.name} preserves native graphics but has overrideable slots")
    for required_role in ("dashboard", "steering_wheel", "seat_front", "gauge_cluster", "floor", "camera_positioner"):
        if not catalog.by_role(required_role):
            errors.append(f"Missing required interior role: {required_role}")
    return errors


def load_interior_catalog() -> InteriorCatalog:
    """Return the verified deterministic offline catalog of vanilla interior assets."""
    return InteriorCatalog(
        build_id=CATALOG_BUILD_ID,
        schema_version=CATALOG_SCHEMA_VERSION,
        assets=_VERIFIED_INTERIOR_ASSETS,
    )


def verify_catalog_against_paks(automation_dir: Path) -> dict[str, Any]:
    """Cross-check every bundled asset path against installed Automation UE4 pakchunk10.

    Purely read-only diagnostic/extractor helper; offline callers only need
    ``load_interior_catalog()``.
    """
    paks_dir = automation_dir / "UE427" / "AutomationGame" / "Content" / "Paks"
    pak10 = paks_dir / "pakchunk10-WindowsNoEditor.pak"
    if not pak10.is_file():
        return {"available": False, "reason": f"Missing {pak10}"}

    # Read Pak V11 footer & index minimally to verify each preview uasset exists.
    file_size = pak10.stat().st_size
    with pak10.open("rb") as fh:
        fh.seek(max(0, file_size - 512))
        tail = fh.read(min(file_size, 512))
        rel = tail.rfind(struct.pack("<I", 0x5A6F12E1))
        if rel == -1:
            return {"available": False, "reason": "Unsupported pak magic"}
        version, idx_off, idx_size = struct.unpack_from("<Iqq", tail, rel + 4)
        fh.seek(idx_off)
        idx_blob = fh.read(idx_size)
        # In Pak V11, the path directory index lives right after the primary index!
        extra_blob = fh.read(min(max(0, file_size - (idx_off + idx_size)), 8_000_000))
    search_blob = idx_blob + extra_blob

    catalog = load_interior_catalog()
    present: list[str] = []
    missing: list[str] = []
    for asset in catalog.assets:
        marker = (asset.asset_path.split("/")[-1] + ".uasset").encode("ascii")
        if marker in search_blob:
            present.append(asset.uid)
        else:
            missing.append(asset.uid)
    return {
        "available": True,
        "pak_version": version,
        "total_assets": len(catalog.assets),
        "verified_present": len(present),
        "missing_uids": missing,
    }
