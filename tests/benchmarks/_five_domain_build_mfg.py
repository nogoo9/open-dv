"""Manufacturing (ISA-95/GS1) Graph A & DraftVaultIR builder (Task 3.4-B)."""

from __future__ import annotations

from opendv.models.business_vault import (
    BinaryArithExpr,
    BusinessComputedFieldSpec,
    BusinessSatInputSpec,
    ColRefExpr,
    DraftBusinessRuleSatSpec,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftBridgeSpec, DraftVaultIR
from tests.benchmarks._five_domain_fixtures import FiveDomainBenchmarkFixture
from tests.benchmarks._five_domain_vault_common import (
    DEC_18_4,
    auto_triage,
    ca_attr,
    con_spec,
    cq_spec,
    df_field,
    enum_spec,
    hub_spec,
    lnk_spec,
    lp_part,
    rel_spec,
    sat_spec,
    tb_bind,
)


def build_manufacturing(
    fix: FiveDomainBenchmarkFixture, profiles: list[SourceProfile], pack_sha: str
) -> tuple[GraphAOntology, DraftVaultIR]:
    """Build Manufacturing Graph A + DraftVaultIR with recursive HAL BOM Bridge & DIV_SAFE."""
    ns, s1, pid = "urn:opendv:eval:manufacturing", "mfg_isa95", fix.reference_pack_id
    t_plt, t_wc, t_prt = f"{s1}:plants", f"{s1}:workcenters", f"{s1}:parts"
    t_bom, t_veh, t_wo, t_ref = f"{s1}:part_bom", f"{s1}:vehicle_units", f"{s1}:work_orders", f"{s1}:ref_uom"
    e_uom = f"{ns}/ref_uom"
    concepts = [
        con_spec(ns, "Plant", "TIER_2_ENTERPRISE_SOR", [ca_attr("plant_cd", bk=True), ca_attr("gln"), ca_attr("plant_name")], [tb_bind(s1, t_plt, c) for c in ("plant_cd", "gln", "plant_name")], bkcc="ISA95_PLT", std_uri="https://gs1.org/voc/BusinessLocation", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "WorkCenter", "TIER_2_ENTERPRISE_SOR", [ca_attr("plant_cd", bk=True), ca_attr("line_cd", bk=True), ca_attr("workcenter_cd", bk=True), ca_attr("wc_category"), ca_attr("operator_badge_email", pii=True)], [tb_bind(s1, t_wc, c) for c in ("plant_cd", "line_cd", "workcenter_cd", "operator_badge_email")], bkcc="ISA95_WC", std_uri="https://isa.org/isa95/Equipment", pack_id=pid, pack_sha=pack_sha, gov_tags=["PII_ISOLATION"]),
        con_spec(ns, "Part", "TIER_1_GLOBAL_STANDARD", [ca_attr("gtin", bk=True), ca_attr("part_sku"), ca_attr("part_desc"), ca_attr("base_uom", enum_uri=e_uom), ca_attr("root_gtin"), ca_attr("component_gtin"), ca_attr("recursion_depth", "INT64")], [tb_bind(s1, t_prt, c) for c in ("gtin", "part_sku", "base_uom")], bkcc="GS1_GTIN", std_uri="https://isa.org/isa95/MaterialDefinition", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "VehicleUnit", "TIER_1_GLOBAL_STANDARD", [ca_attr("vin", bk=True), ca_attr("lot_code"), ca_attr("mfg_date", "DATE32")], [tb_bind(s1, t_veh, "vin"), tb_bind(s1, t_veh, "lot_code")], bkcc="ISO_3779_VIN", std_uri="https://isa.org/isa95/TraceableManufacturingEntity", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "WorkOrder", "TIER_2_ENTERPRISE_SOR", [ca_attr("wo_id", bk=True), ca_attr("gross_qty", DEC_18_4), ca_attr("good_qty", DEC_18_4), ca_attr("scrap_qty", DEC_18_4), ca_attr("order_uom", enum_uri=e_uom), ca_attr("applied_dts", "DATE32", temporal="bitemporal_effective"), ca_attr("scrap_yield_ratio", DEC_18_4)], [tb_bind(s1, t_wo, c) for c in ("wo_id", "gross_qty", "good_qty", "order_uom", "applied_dts")], bkcc="ISA95_WO", std_uri="https://isa.org/isa95/OperationsRequest", pack_id=pid, pack_sha=pack_sha),
    ]
    rels = [
        rel_spec(ns, "hal_part_bom", "Part", "Part", t_bom, ["parent_gtin"], ["component_gtin"], attrs=[ca_attr("bom_edge_id", bk=True), ca_attr("qty_per_assy", DEC_18_4), ca_attr("assy_uom")]),
        rel_spec(ns, "lnk_plant_workcenter", "Plant", "WorkCenter", t_wc, ["plant_cd", "line_cd", "workcenter_cd"], ["plant_cd", "line_cd", "workcenter_cd"]),
        rel_spec(ns, "lnk_vehicle_part", "VehicleUnit", "Part", t_veh, ["vin", "finished_gtin"], ["gtin"]),
        rel_spec(ns, "lnk_work_order_execution", "WorkCenter", "WorkOrder", t_wo, ["plant_cd", "line_cd", "workcenter_cd", "wo_id"], ["wo_id"]),
        rel_spec(ns, "lnk_work_order_part", "WorkOrder", "Part", t_wo, ["wo_id", "gtin"], ["gtin"], target_link="lnk_work_order_execution"),
    ]
    enums = [enum_spec(ns, "ref_uom", {"EA": "Each", "KGM": "Kilogram", "MTR": "Meter", "LTR": "Liter"}, s1, t_ref, "uom_code")]
    cqs = [
        cq_spec(ns, "CQ-MFG-01", "Recursive multi-level BOM explosion terminating cleanly under rework cycle", "Part", ["Part"], ["hal_part_bom"], [("Part", "gtin", "NONE"), ("Part", "component_gtin", "NONE"), ("Part", "recursion_depth", "NONE")]),
        cq_spec(ns, "CQ-MFG-02", "DIV_SAFE scrap-yield ratio per work order including zero-output calibration runs", "WorkCenter", ["WorkCenter", "WorkOrder", "Part"], ["lnk_work_order_execution", "lnk_work_order_part"], [("WorkOrder", "wo_id", "NONE"), ("WorkOrder", "gross_qty", "NONE"), ("WorkOrder", "scrap_yield_ratio", "NONE")]),
        cq_spec(ns, "CQ-MFG-03", "Finished VIN lot genealogy to sub-tier component GTINs without fan-out", "VehicleUnit", ["VehicleUnit", "Part"], ["lnk_vehicle_part", "hal_part_bom"], [("VehicleUnit", "vin", "NONE"), ("Part", "gtin", "NONE")]),
        cq_spec(ns, "CQ-MFG-04", "Total good output per GLN plant and UNECE UOM", "Plant", ["Plant", "WorkCenter", "WorkOrder"], ["lnk_plant_workcenter", "lnk_work_order_execution"], [("Plant", "gln", "NONE"), ("WorkOrder", "order_uom", "NONE"), ("WorkOrder", "good_qty", "SUM")], aggs=["Plant", "WorkOrder"]),
    ]
    ont = GraphAOntology(ontology_version="2.0.0", domain_namespace=ns, concepts=concepts, relationships=rels, enumerations=enums, competency_questions=cqs)
    hubs = [
        hub_spec("hub_plant", f"{ns}/Plant", "TIER_2_ENTERPRISE_SOR", [(s1, t_plt, "plant_cd", "ISA95_PLT")]),
        hub_spec("hub_workcenter", f"{ns}/WorkCenter", "TIER_2_ENTERPRISE_SOR", [(s1, t_wc, c, "ISA95_WC") for c in ("plant_cd", "line_cd", "workcenter_cd")]),
        hub_spec("hub_part", f"{ns}/Part", "TIER_1_GLOBAL_STANDARD", [(s1, t_prt, "gtin", "GLOBAL")]),
        hub_spec("hub_vehicle_unit", f"{ns}/VehicleUnit", "TIER_1_GLOBAL_STANDARD", [(s1, t_veh, "vin", "GLOBAL")]),
        hub_spec("hub_work_order", f"{ns}/WorkOrder", "TIER_2_ENTERPRISE_SOR", [(s1, t_wo, "wo_id", "ISA95_WO")]),
    ]
    links = [
        lnk_spec("hal_part_bom", f"{ns}/hal_part_bom", [lp_part("hub_part", "parent", "hk_part_parent", ["parent_gtin"]), lp_part("hub_part", "component", "hk_part_component", ["component_gtin"])], s1, t_bom, kind="HIERARCHICAL", deg=["bom_edge_id"]),
        lnk_spec("lnk_plant_workcenter", f"{ns}/lnk_plant_workcenter", [lp_part("hub_plant", "plant", "hk_plant", ["plant_cd"]), lp_part("hub_workcenter", "workcenter", "hk_workcenter", ["plant_cd", "line_cd", "workcenter_cd"])], s1, t_wc),
        lnk_spec("lnk_vehicle_part", f"{ns}/lnk_vehicle_part", [lp_part("hub_vehicle_unit", "vehicle", "hk_vehicle_unit", ["vin"]), lp_part("hub_part", "finished_part", "hk_part", ["finished_gtin"])], s1, t_veh),
        lnk_spec("lnk_work_order_execution", None, [lp_part("hub_workcenter", "workcenter", "hk_workcenter", ["plant_cd", "line_cd", "workcenter_cd"]), lp_part("hub_work_order", "work_order", "hk_work_order", ["wo_id"]), lp_part("hub_part", "part", "hk_part", ["gtin"])], s1, t_wo),
    ]
    sats = [
        sat_spec("sat_plant", "hub_plant", s1, t_plt, [df_field("gln"), df_field("plant_name")]),
        sat_spec("sat_workcenter", "hub_workcenter", s1, t_wc, [df_field("wc_category")]),
        sat_spec("sat_workcenter_pii", "hub_workcenter", s1, t_wc, [df_field("operator_badge_email", pii=True)], kind="PII"),
        sat_spec("sat_part", "hub_part", s1, t_prt, [df_field("part_sku"), df_field("part_desc"), df_field("base_uom")]),
        sat_spec("sat_part_bom", "hal_part_bom", s1, t_bom, [df_field("qty_per_assy", DEC_18_4), df_field("assy_uom")]),
        sat_spec("sat_vehicle_unit", "hub_vehicle_unit", s1, t_veh, [df_field("lot_code"), df_field("mfg_date", "UTF8_STRING")]),
        sat_spec("sat_work_order", "hub_work_order", s1, t_wo, [df_field("gross_qty", DEC_18_4), df_field("good_qty", DEC_18_4), df_field("scrap_qty", DEC_18_4), df_field("order_uom")], bitemporal=True, applied_dts="applied_dts"),
    ]
    bv_sats = [
        DraftBusinessRuleSatSpec(
            sat_name="bv_sat_work_order_yield", parent_name="hub_work_order", rule_id="BR-MFG-YIELD",
            inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_work_order", join_kind="ANCHOR"), BusinessSatInputSpec(alias="sw", entity_name="sat_work_order", join_kind="INNER")],
            computed_fields=[BusinessComputedFieldSpec(name="scrap_yield_ratio", logical_type=DEC_18_4, expr=BinaryArithExpr(op="DIV_SAFE", left=ColRefExpr(source_alias="sw", column_name="good_qty"), right=ColRefExpr(source_alias="sw", column_name="gross_qty")))],
        )
    ]
    bridges = [DraftBridgeSpec(bridge_name="brg_part_bom", root_hub="hub_part", recursive_hal_link="hal_part_bom", max_recursion_depth=6)]
    draft = DraftVaultIR(project_id=fix.domain_id, ontology_version="2.0.0", wave_number=1, hubs=hubs, links=links, satellites=sats, bridges=bridges, business_rule_sats=bv_sats)
    return ont, draft.model_copy(update={"column_triage": auto_triage(profiles, draft)})
