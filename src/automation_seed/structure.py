"""Independently sample observed powertrain assemblies for a selected body."""

from dataclasses import dataclass
from typing import Any

from .catalog import PowertrainMatch, StockCatalog, StockDesign
from .rng import Stream


@dataclass(frozen=True)
class StructuralSelection:
    engine: StockDesign
    report: dict[str, Any]


def _architecture(design: StockDesign) -> tuple[str, str, str, str]:
    return design.engine_layout, design.aspiration, design.drive_type, design.gearbox_type


def _select(
    catalog: StockCatalog, structure: StockDesign, matches: tuple[PowertrainMatch, ...], stream: Stream, edge: bool,
    *, prefer_novel: bool = False,
) -> PowertrainMatch | None:
    if not matches:
        return None
    novel = tuple(
        match for match in matches
        if not catalog.has_stock_variant_architecture(
            structure.body_variant_uid, match.donor.engine_layout, match.donor.aspiration,
        )
    )
    varied = tuple(match for match in matches if _architecture(match.donor) != _architecture(structure))
    options = novel if novel and (prefer_novel or stream.integer(0, 3) != 0) else varied or matches
    architectures: dict[tuple[str, str, str, str], list[PowertrainMatch]] = {}
    for match in options:
        architectures.setdefault(_architecture(match.donor), []).append(match)
    keys = sorted(architectures)
    group = sorted(
        architectures[keys[stream.integer(0, len(keys) - 1)]],
        key=lambda item: (item.donor.displacement, item.donor.variant_uid, item.donor.trim_uid),
    )
    return group[stream.sample(0, len(group) - 1, edge)]


def select_structure(
    catalog: StockCatalog, structure: StockDesign, root: bytes, attempt: int, edge: bool,
    *, include_projected: bool = False, prefer_novel: bool = False,
) -> StructuralSelection:
    """Select a donor before building, passing a different engine as powertrain_donor."""
    matches = catalog.powertrain_candidates(structure, include_projected=include_projected)
    match = _select(catalog, structure, matches, Stream(root, "observed-powertrain", attempt), edge,
                    prefer_novel=prefer_novel)
    engine = match.donor if match is not None else structure
    structural_fields = {
        "engine_layout": (structure.engine_layout, engine.engine_layout),
        "aspiration": (structure.aspiration, engine.aspiration),
        "drivetrain": (structure.drive_type, engine.drive_type),
        "transmission": (structure.gearbox_type, engine.gearbox_type),
    }
    field_provenance = {
        name: {"source": "body_trim", "uid": structure.trim_uid}
        for name in ("body_family", "body_variant", "chassis", "front_suspension", "rear_suspension")
    }
    transferred_fields = {"engine_layout", "aspiration"}
    if match is not None and match.transfer_mounts:
        transferred_fields.update({"drivetrain", "transmission"})
    for name, (_, value) in structural_fields.items():
        if name not in transferred_fields:
            field_provenance[name] = {
                "source": "body_trim", "uid": structure.trim_uid, "value": structural_fields[name][0],
            }
            continue
        field_provenance[name] = {
            "source": "donor_powertrain" if match is not None else "body_trim",
            "uid": engine.variant_uid if name in {"engine_layout", "aspiration"} else engine.trim_uid,
            "value": value,
        }
    return StructuralSelection(engine, {
        "route": match.route if match is not None else "no_eligible_powertrain_donor",
        "candidate_count": len(matches),
        "platform_evidence_version": 2 if include_projected else 1,
        "validation": "offline",
        "body_trim_uid": structure.trim_uid,
        "donor_trim_uid": match.donor.trim_uid if match is not None else None,
        "engine_variant": engine.variant_uid,
        "engine_swapped": engine.variant_uid != structure.variant_uid,
        "mounts_identical": match.identical_mounts if match is not None else None,
        "mounts_transferred": match is not None and match.transfer_mounts,
        "cross_body_variant": engine.body_variant_uid != structure.body_variant_uid,
        "cross_body_family": engine.body_family_uid != structure.body_family_uid,
        "body_variant_architecture_in_stock": catalog.has_stock_variant_architecture(
            structure.body_variant_uid, engine.engine_layout, engine.aspiration,
        ),
        "generated_structural_fields": sorted(
            name for name, (before, after) in structural_fields.items()
            if name in transferred_fields and before != after
        ),
        "field_provenance": field_provenance,
    })
