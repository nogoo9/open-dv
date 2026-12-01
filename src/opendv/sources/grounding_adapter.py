"""Adapter converting Layer-2b SourceProfile/ColumnShapeStats to Layer-1 GroundingRequest DTOs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet

from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    TableEvidence,
)
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.project import ProjectState
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.wire_dtos_vault import ProfileBundle


def column_profile_to_evidence(
    col: ColumnProfile,
    *,
    steward_note: str | None = None,
    catalog_description: str | None = None,
    sidecar_description: str | None = None,
) -> ColumnEvidence:
    """Convert a Layer-2b ColumnProfile (with precomputed shape_stats) into ColumnEvidence."""
    return ColumnEvidence(
        column_name=col.col_name,
        data_type=col.sql_type,
        sample_values=list(col.sample_values),
        steward_note=steward_note,
        nullable=col.nullable,
        is_pk=col.is_pk,
        pk_ord=col.pk_ord,
        fk_ref=col.fk_ref,
        null_ratio=col.null_ratio,
        distinct_count_est=col.distinct_count_est,
        pii_tags=list(col.pii_tags),
        precomputed_shape=col.shape_stats,
        catalog_description=catalog_description,
        sidecar_description=sidecar_description,
    )


def table_profile_to_evidence(
    table: TableProfile,
    *,
    steward_notes: Sequence[str] = (),
    column_notes: Mapping[str, str] | None = None,
    catalog_description: str | None = None,
    sidecar_description: str | None = None,
    column_catalog_descriptions: Mapping[str, str] | None = None,
    column_sidecar_descriptions: Mapping[str, str] | None = None,
    containment_hints: Sequence[PkContainmentOverlap] = (),
) -> TableEvidence:
    """Convert a TableProfile into a TableEvidence DTO."""
    notes_map = column_notes or {}
    cat_map = column_catalog_descriptions or {}
    side_map = column_sidecar_descriptions or {}
    columns = [
        column_profile_to_evidence(
            col,
            steward_note=notes_map.get(col.col_name),
            catalog_description=cat_map.get(col.col_name),
            sidecar_description=side_map.get(col.col_name),
        )
        for col in table.columns
    ]
    return TableEvidence(
        table_name=table.table_name,
        table_id=table.table_id,
        columns=columns,
        steward_notes=list(steward_notes),
        row_count_est=table.row_count_est,
        catalog_description=catalog_description,
        sidecar_description=sidecar_description,
        containment_hints=list(containment_hints)[:3],
    )


def _index_descriptions(
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None,
) -> tuple[
    dict[str, str],
    dict[str, str],
    dict[str, dict[str, str]],
    dict[str, dict[str, str]],
]:
    tbl_cat: dict[str, str] = {}
    tbl_side: dict[str, str] = {}
    col_cat: dict[str, dict[str, str]] = defaultdict(dict)
    col_side: dict[str, dict[str, str]] = defaultdict(dict)
    if not catalog_metadata:
        return tbl_cat, tbl_side, col_cat, col_side
    for _, bundle in sorted(catalog_metadata.items()):
        for entry in bundle.entries:
            is_cat = entry.origin == "catalog_comment"
            if entry.column_name is None:
                if is_cat:
                    tbl_cat[entry.table_id] = entry.raw_text
                else:
                    tbl_side[entry.table_id] = entry.raw_text
            else:
                if is_cat:
                    col_cat[entry.table_id][entry.column_name] = entry.raw_text
                else:
                    col_side[entry.table_id][entry.column_name] = entry.raw_text
    return tbl_cat, tbl_side, col_cat, col_side


def _containment_hint_sort_key(
    ov: PkContainmentOverlap,
) -> tuple[int, int, int, float, str, tuple[str, ...], tuple[str, ...]]:
    kind_rank = (
        0
        if ov.edge_kind in ("composite_fk", "foreign_key", None)
        else (1 if ov.edge_kind == "self_table_hierarchy" else 2)
    )
    arity = len(ov.left_cols or [ov.left_col])
    tier_rank = 0 if ov.confidence_tier == "HIGH" else 1
    return (
        kind_rank,
        -arity,
        tier_rank,
        -ov.overlap_ratio,
        ov.right_table_id,
        tuple(ov.left_cols or [ov.left_col]),
        tuple(ov.right_cols or [ov.right_col]),
    )


def _top_containment_hints_by_table(
    profiles: Sequence[SourceProfile],
    containment_overlaps: Sequence[PkContainmentOverlap] | None,
) -> dict[str, list[PkContainmentOverlap]]:
    raw_overlaps = (
        list(containment_overlaps)
        if containment_overlaps is not None
        else [ov for prof in profiles for ov in prof.pk_containment_overlaps]
    )
    by_left: dict[str, list[PkContainmentOverlap]] = defaultdict(list)
    for ov in raw_overlaps:
        if ov.confidence_tier == "LOW_SUPPRESSED":
            continue
        by_left[ov.left_table_id].append(ov)
    out: dict[str, list[PkContainmentOverlap]] = {}
    for tid, items in by_left.items():
        out[tid] = sorted(items, key=_containment_hint_sort_key)[:3]
    return out


def source_profiles_to_grounding_request(
    profiles: Sequence[SourceProfile],
    *,
    project_state: ProjectState | None = None,
    table_ids: AbstractSet[str] | None = None,
    table_steward_notes: Mapping[str, Sequence[str]] | None = None,
    column_steward_notes: Mapping[tuple[str, str], str] | None = None,
    global_steward_notes: Sequence[str] = (),
    policy: GroundingPolicy | None = None,
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] | None = None,
    max_tables: int = 1000,
    max_columns: int = 20000,
) -> GroundingRequest:
    """Convert one or more SourceProfiles into a bounded GroundingRequest."""
    _ = project_state
    t_notes_map = table_steward_notes or {}
    c_notes_map = column_steward_notes or {}
    tbl_cat, tbl_side, col_cat, col_side = _index_descriptions(catalog_metadata)
    hints_by_table = _top_containment_hints_by_table(profiles, containment_overlaps)

    tables: list[TableEvidence] = []
    for prof in profiles:
        for tbl in prof.tables:
            if (
                table_ids is not None
                and tbl.table_id not in table_ids
                and tbl.table_name not in table_ids
            ):
                continue
            t_notes = t_notes_map.get(tbl.table_id) or t_notes_map.get(tbl.table_name) or ()
            col_notes: dict[str, str] = {}
            for col in tbl.columns:
                note = c_notes_map.get((tbl.table_id, col.col_name)) or c_notes_map.get(
                    (tbl.table_name, col.col_name)
                )
                if note is not None:
                    col_notes[col.col_name] = note
            tables.append(
                table_profile_to_evidence(
                    tbl,
                    steward_notes=t_notes,
                    column_notes=col_notes,
                    catalog_description=tbl_cat.get(tbl.table_id),
                    sidecar_description=tbl_side.get(tbl.table_id),
                    column_catalog_descriptions=col_cat.get(tbl.table_id),
                    column_sidecar_descriptions=col_side.get(tbl.table_id),
                    containment_hints=hints_by_table.get(tbl.table_id, ()),
                )
            )

    return GroundingRequest(
        tables=tables,
        global_steward_notes=list(global_steward_notes),
        policy=policy or GroundingPolicy(),
        max_tables=max_tables,
        max_columns=max_columns,
    )


def source_profile_to_grounding_request(
    profile: SourceProfile,
    *,
    project_state: ProjectState | None = None,
    table_ids: AbstractSet[str] | None = None,
    table_steward_notes: Mapping[str, Sequence[str]] | None = None,
    column_steward_notes: Mapping[tuple[str, str], str] | None = None,
    global_steward_notes: Sequence[str] = (),
    policy: GroundingPolicy | None = None,
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] | None = None,
    max_tables: int = 1000,
    max_columns: int = 20000,
) -> GroundingRequest:
    """Convenience wrapper converting a single SourceProfile into a GroundingRequest."""
    return source_profiles_to_grounding_request(
        [profile],
        project_state=project_state,
        table_ids=table_ids,
        table_steward_notes=table_steward_notes,
        column_steward_notes=column_steward_notes,
        global_steward_notes=global_steward_notes,
        policy=policy,
        catalog_metadata=catalog_metadata,
        containment_overlaps=containment_overlaps,
        max_tables=max_tables,
        max_columns=max_columns,
    )


def profile_bundle_to_grounding_request(
    bundle: ProfileBundle,
    *,
    table_ids: AbstractSet[str] | None = None,
    table_steward_notes: Mapping[str, Sequence[str]] | None = None,
    column_steward_notes: Mapping[tuple[str, str], str] | None = None,
    global_steward_notes: Sequence[str] = (),
    policy: GroundingPolicy | None = None,
    max_tables: int = 1000,
    max_columns: int = 20000,
) -> GroundingRequest:
    """Convert a stateless ProfileBundle directly into a GroundingRequest."""
    return source_profiles_to_grounding_request(
        bundle.profiles,
        table_ids=table_ids,
        table_steward_notes=table_steward_notes,
        column_steward_notes=column_steward_notes,
        global_steward_notes=global_steward_notes,
        policy=policy,
        catalog_metadata=bundle.catalog_metadata,
        containment_overlaps=bundle.pk_containment_overlaps,
        max_tables=max_tables,
        max_columns=max_columns,
    )


__all__ = [
    "column_profile_to_evidence",
    "profile_bundle_to_grounding_request",
    "source_profile_to_grounding_request",
    "source_profiles_to_grounding_request",
    "table_profile_to_evidence",
]
