"""Tests for bridge-path survey guard and super-node filtering in hint_survey.py."""

from __future__ import annotations

from opendv.models.modeling_preferences import TableClusterResult
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.verifier.hint_survey import survey_modeling_hints


def _tbl(
    table_id: str,
    table_name: str,
    pk_col: str,
    fk_ref: str | None = None,
    fk_col: str = "ref_id",
) -> TableProfile:
    cols = [
        ColumnProfile(
            col_name=pk_col,
            sql_type="VARCHAR",
            is_pk=True,
            nullable=False,
            null_ratio=0.0,
            distinct_count_est=500,
        )
    ]
    if fk_ref is not None:
        cols.append(
            ColumnProfile(
                col_name=fk_col,
                sql_type="VARCHAR",
                is_pk=False,
                fk_ref=fk_ref,
                nullable=False,
                null_ratio=0.0,
                distinct_count_est=250,
            )
        )
    return TableProfile(
        table_id=table_id,
        table_name=table_name,
        row_count_est=500,
        columns=cols,
    )


def _profile(source_id: str, tables: list[TableProfile]) -> SourceProfile:
    return SourceProfile(
        source_id=source_id,
        schema_fingerprint=f"fp_{source_id}",
        table_count=len(tables),
        tables=tables,
    )


def test_supernode_guard_blocks_intermediate_hub_hops_but_keeps_leaf_and_terminal_paths() -> None:
    hub_id = "tbl_hub_cust"
    downstream_tables = [
        _tbl(f"tbl_down_{i:02d}", f"down_{i:02d}", f"down_{i:02d}_id") for i in range(30)
    ]
    # Hub has outgoing FK edges to downstream tables so feeder -> hub -> downstream is 2 hops.
    hub_cols = [
        ColumnProfile(
            col_name="cust_key",
            sql_type="VARCHAR",
            is_pk=True,
            nullable=False,
            null_ratio=0.0,
            distinct_count_est=1000,
        ),
        *[
            ColumnProfile(
                col_name=f"down_{i:02d}_id",
                sql_type="VARCHAR",
                is_pk=False,
                fk_ref=f"down_{i:02d}.down_{i:02d}_id",
                nullable=False,
                null_ratio=0.0,
                distinct_count_est=200,
            )
            for i in range(30)
        ],
    ]
    hub_tbl = TableProfile(
        table_id=hub_id,
        table_name="hub_cust",
        row_count_est=1000,
        columns=hub_cols,
    )
    feeder_tables = [
        _tbl(
            f"tbl_feed_{i:02d}",
            f"feed_{i:02d}",
            f"feed_{i:02d}_id",
            fk_ref="hub_cust.cust_key",
            fk_col="cust_key",
        )
        for i in range(30)
    ]
    leaf_b = _tbl("tbl_leaf_b", "leaf_b", "leaf_b_id", fk_ref="hub_cust.cust_key", fk_col="cust_key")
    leaf_a = _tbl("tbl_leaf_a", "leaf_a", "leaf_a_id", fk_ref="leaf_b.leaf_b_id", fk_col="leaf_b_id")
    leaf_root = _tbl(
        "tbl_leaf_root",
        "leaf_root",
        "leaf_root_id",
        fk_ref="leaf_a.leaf_a_id",
        fk_col="leaf_a_id",
    )

    sp = _profile(
        "src_star",
        [hub_tbl, *downstream_tables, *feeder_tables, leaf_b, leaf_a, leaf_root],
    )

    q_unguarded, _ = survey_modeling_hints([sp], max_questions=200)
    unguarded_p2 = [q for q in q_unguarded if q.question_id.startswith("Q-P2-")]
    assert any(" -> hub_cust -> " in q.prompt for q in unguarded_p2)

    q_guarded, _ = survey_modeling_hints(
        [sp],
        anchor_hub_tables={hub_id},
        max_questions=200,
    )
    guarded_p2 = [q for q in q_guarded if q.question_id.startswith("Q-P2-")]
    assert guarded_p2
    assert not any(" -> hub_cust -> " in q.prompt for q in guarded_p2)
    assert any("leaf_root -> leaf_a -> leaf_b as Z3" in q.prompt for q in guarded_p2)
    assert any("leaf_root -> leaf_a -> leaf_b -> hub_cust" in q.prompt for q in guarded_p2)


def test_p2_enforces_four_hop_cutoff() -> None:
    # 5-hop chain: n0 -> n1 -> n2 -> n3 -> n4 -> n5 (6 nodes, 5 hops)
    n5 = _tbl("t_n5", "hop_n5", "n5_id")
    n4 = _tbl("t_n4", "hop_n4", "n4_id", fk_ref="hop_n5.n5_id", fk_col="n5_id")
    n3 = _tbl("t_n3", "hop_n3", "n3_id", fk_ref="hop_n4.n4_id", fk_col="n4_id")
    n2 = _tbl("t_n2", "hop_n2", "n2_id", fk_ref="hop_n3.n3_id", fk_col="n3_id")
    n1 = _tbl("t_n1", "hop_n1", "n1_id", fk_ref="hop_n2.n2_id", fk_col="n2_id")
    n0 = _tbl("t_n0", "hop_n0", "n0_id", fk_ref="hop_n1.n1_id", fk_col="n1_id")

    sp = _profile("src_chain", [n0, n1, n2, n3, n4, n5])
    questions, _ = survey_modeling_hints([sp], max_questions=100)
    p2_titles = [q.title for q in questions if q.question_id.startswith("Q-P2-")]

    assert any("(4 hops)" in t for t in p2_titles)
    assert not any("(5 hops)" in t for t in p2_titles)
    assert any("hop_n0 -> hop_n1 -> hop_n2 -> hop_n3 -> hop_n4" in q.prompt for q in questions)
    assert not any("hop_n0 -> hop_n1 -> hop_n2 -> hop_n3 -> hop_n4 -> hop_n5" in q.prompt for q in questions)


def test_cluster_result_anchor_hub_clusters_blocks_member_traversal() -> None:
    downstream = _tbl("t_down", "region_ref", "region_id")
    hub_tbl = _tbl(
        "t_orders",
        "order_anchor",
        "order_id",
        fk_ref="region_ref.region_id",
        fk_col="region_id",
    )
    feeder = _tbl(
        "t_line",
        "order_line",
        "line_id",
        fk_ref="order_anchor.order_id",
        fk_col="order_id",
    )

    sp = _profile("src_orders", [downstream, hub_tbl, feeder])
    plain_questions, _ = survey_modeling_hints([sp], max_questions=50)
    assert any(" -> order_anchor -> " in q.prompt for q in plain_questions if q.question_id.startswith("Q-P2-"))

    cluster_res = TableClusterResult(
        clusters=[["t_orders"], ["t_line", "t_down"]],
        table_to_cluster={"t_orders": "cluster_hub", "t_line": "cluster_leaf", "t_down": "cluster_leaf"},
        shard_groups={"cluster_hub": "t_orders", "cluster_leaf": "t_line"},
        anchor_hub_tables=frozenset(),
        anchor_hub_clusters=frozenset({"cluster_hub"}),
    )

    questions, _ = survey_modeling_hints([sp], cluster_result=cluster_res, max_questions=50)
    p2_questions = [q for q in questions if q.question_id.startswith("Q-P2-")]
    assert not any(" -> order_anchor -> " in q.prompt for q in p2_questions)
