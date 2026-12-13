"""Legacy SAP ERP (DDIC / Zero-FK Cold Start) Graph A & DraftVaultIR builder (Task 3.4-B)."""

from __future__ import annotations

from collections.abc import Set as AbstractSet

from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftVaultIR,
)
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
    sb_bind,
    tb_bind,
)


def build_legacy_erp(
    fix: FiveDomainBenchmarkFixture, profiles: list[SourceProfile], pack_sha: str
) -> tuple[GraphAOntology, DraftVaultIR]:
    """Build Legacy SAP ERP Graph A + DraftVaultIR with zero-FK AIND, FastRFD split & SAL."""
    _ = pack_sha
    ns, s1 = "urn:opendv:eval:legacy_erp", "sap_erp"
    t_kna1, t_crm, t_mara = f"{s1}:KNA1", f"{s1}:CRM_KUNNR_XREF", f"{s1}:MARA"
    t_vbak, t_vbap = f"{s1}:VBAK", f"{s1}:VBAP"
    t_lips, t_bseg = f"{s1}:LIPS_DELIV", f"{s1}:BSEG_WIDE"
    e_ord = f"{ns}/ref_sap_order_type"

    concepts = [
        con_spec(ns, "ErpCustomer", "TIER_2_ENTERPRISE_SOR", [ca_attr("mandt", bk=True), ca_attr("kunnr", bk=True), ca_attr("name1"), ca_attr("erdat"), ca_attr("stcd1_tax_pii", pii=True), ca_attr("cjk_rank"), ca_attr("cust_int_no", "INT64"), ca_attr("crm_tier")], [tb_bind(s1, t_kna1, "MANDT", "mandt"), tb_bind(s1, t_kna1, "KUNNR", "kunnr"), tb_bind(s1, t_kna1, "STCD1_TAX_PII", "stcd1_tax_pii"), tb_bind(s1, t_crm, "MANDT", "mandt"), tb_bind(s1, t_crm, "CUST_INT_NO", "cust_int_no")], bkcc="SAP_KNA1", gov_tags=["PII_ISOLATION"]),
        con_spec(ns, "ErpMaterial", "TIER_1_GLOBAL_STANDARD", [ca_attr("mandt", bk=True), ca_attr("matnr", bk=True), ca_attr("mtart"), ca_attr("ntgew", DEC_18_4), ca_attr("gewei")], [tb_bind(s1, t_mara, "MANDT", "mandt"), tb_bind(s1, t_mara, "MATNR", "matnr")], bkcc="SAP_MARA"),
        con_spec(ns, "SalesOrder", "TIER_2_ENTERPRISE_SOR", [ca_attr("mandt", bk=True), ca_attr("vbeln", bk=True), ca_attr("auart", enum_uri=e_ord), ca_attr("erdat"), ca_attr("waerk")], [tb_bind(s1, t_vbak, "MANDT", "mandt"), tb_bind(s1, t_vbak, "VBELN", "vbeln"), tb_bind(s1, t_vbak, "AUART", "auart")], bkcc="SAP_VBAK"),
        con_spec(ns, "SalesOrderItem", "TIER_2_ENTERPRISE_SOR", [ca_attr("mandt", bk=True), ca_attr("vbeln", bk=True), ca_attr("posnr", bk=True), ca_attr("kwmeng", DEC_18_4), ca_attr("vrkme"), ca_attr("netwr", DEC_18_4), ca_attr("lfimg", DEC_18_4), ca_attr("meins")], [tb_bind(s1, t_vbap, "MANDT", "mandt"), tb_bind(s1, t_vbap, "VBELN", "vbeln"), tb_bind(s1, t_vbap, "POSNR", "posnr")], bkcc="SAP_VBAP"),
        con_spec(ns, "AccountingSegment", "TIER_2_ENTERPRISE_SOR", [ca_attr("mandt", bk=True), ca_attr("bukrs", bk=True), ca_attr("belnr", bk=True), ca_attr("gjahr", bk=True), ca_attr("buzei", bk=True), ca_attr("dmbtr", DEC_18_4)], [tb_bind(s1, t_bseg, c, c.lower()) for c in ("MANDT", "BUKRS", "BELNR", "GJAHR", "BUZEI")], bkcc="SAP_BSEG"),
        con_spec(ns, "CostCenter", "TIER_2_ENTERPRISE_SOR", [ca_attr("mandt", bk=True), ca_attr("kostl", bk=True), ca_attr("kostl_txt"), ca_attr("kostl_mgr_email", pii=True)], [tb_bind(s1, t_bseg, c, c.lower()) for c in ("MANDT", "KOSTL", "KOSTL_MGR_EMAIL")], bkcc="SAP_KOSTL", gov_tags=["PII_ISOLATION"]),
        con_spec(ns, "ProfitCenter", "TIER_2_ENTERPRISE_SOR", [ca_attr("mandt", bk=True), ca_attr("prctr", bk=True), ca_attr("prctr_seg"), ca_attr("prctr_txt")], [tb_bind(s1, t_bseg, "MANDT", "mandt"), tb_bind(s1, t_bseg, "PRCTR", "prctr")], bkcc="SAP_PRCTR"),
    ]
    rels = [
        rel_spec(ns, "sal_erp_customer_xref", "ErpCustomer", "ErpCustomer", t_crm, ["MANDT", "CUST_INT_NO"], ["MANDT", "KUNNR"]),
        rel_spec(ns, "lnk_sales_order_customer", "SalesOrder", "ErpCustomer", t_vbak, ["MANDT", "VBELN"], ["MANDT", "KUNNR"]),
        rel_spec(ns, "lnk_sales_order_item", "SalesOrder", "SalesOrderItem", t_vbap, ["MANDT", "VBELN"], ["MANDT", "VBELN", "POSNR"]),
        rel_spec(ns, "lnk_order_item_material", "SalesOrderItem", "ErpMaterial", t_vbap, ["MANDT", "MATNR"], ["MANDT", "MATNR"]),
        rel_spec(ns, "lnk_order_delivery_item", "SalesOrderItem", "SalesOrder", t_lips, ["CLNT_CD", "DOC_NR", "POS_IDX"], ["MANDT", "VBELN"]),
        rel_spec(ns, "lnk_bseg_posting", "AccountingSegment", "CostCenter", t_bseg, ["MANDT", "KOSTL"], ["MANDT", "KOSTL"]),
        rel_spec(ns, "lnk_bseg_customer", "AccountingSegment", "ErpCustomer", t_bseg, ["MANDT", "KUNNR"], ["MANDT", "KUNNR"], target_link="lnk_bseg_posting"),
        rel_spec(ns, "lnk_bseg_profit", "AccountingSegment", "ProfitCenter", t_bseg, ["MANDT", "PRCTR"], ["MANDT", "PRCTR"], target_link="lnk_bseg_posting"),
    ]
    enums = [enum_spec(ns, "ref_sap_order_type", {"OR": "Standard Order", "RE": "Returns", "CR": "Credit Memo"}, s1, t_vbak, "AUART")]
    cqs = [
        cq_spec(ns, "CQ-ERP-01", "Net sales order value per sold-to customer reconciling KUNNR & CRM tier", "ErpCustomer", ["ErpCustomer", "SalesOrder", "SalesOrderItem"], ["lnk_sales_order_customer", "lnk_sales_order_item"], [("ErpCustomer", "mandt", "NONE"), ("ErpCustomer", "kunnr", "NONE"), ("SalesOrderItem", "netwr", "SUM")], aggs=["ErpCustomer"]),
        cq_spec(ns, "CQ-ERP-02", "Composite (MANDT, VBELN, POSNR) order-to-delivery fulfillment quantities", "SalesOrderItem", ["SalesOrderItem", "ErpMaterial", "SalesOrder"], ["lnk_order_delivery_item", "lnk_order_item_material"], [("SalesOrderItem", "mandt", "NONE"), ("SalesOrderItem", "vbeln", "NONE"), ("SalesOrderItem", "posnr", "NONE"), ("SalesOrderItem", "kwmeng", "NONE")]),
        cq_spec(ns, "CQ-ERP-03", "Order counts by DD07T sales order type handling '00000000' DATS sentinels", "SalesOrder", ["SalesOrder"], [], [("SalesOrder", "auart", "NONE"), ("SalesOrder", "vbeln", "COUNT_DISTINCT")], aggs=["SalesOrder"]),
        cq_spec(ns, "CQ-ERP-04", "BSEG posting total per FastRFD Cost Center and CJK customer rank", "CostCenter", ["CostCenter", "ErpCustomer", "AccountingSegment"], ["lnk_bseg_posting", "lnk_bseg_customer"], [("CostCenter", "kostl", "NONE"), ("ErpCustomer", "cjk_rank", "NONE"), ("AccountingSegment", "dmbtr", "SUM")], aggs=["CostCenter", "ErpCustomer"]),
    ]
    ont = GraphAOntology(ontology_version="2.0.0", domain_namespace=ns, concepts=concepts, relationships=rels, enumerations=enums, competency_questions=cqs)
    cust_hub = DraftHubSpec(
        hub_name="hub_erp_customer", concept_uri=f"{ns}/ErpCustomer", key_tier="TIER_2_ENTERPRISE_SOR",
        business_keys=[
            BusinessKeyPart(source_id=s1, table_id=t_kna1, col_name="MANDT", canonical_col_name="MANDT", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="SAP_KNA1"),
            BusinessKeyPart(source_id=s1, table_id=t_kna1, col_name="KUNNR", canonical_col_name="KUNNR", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="SAP_KNA1"),
            BusinessKeyPart(source_id=s1, table_id=t_crm, col_name="MANDT", canonical_col_name="MANDT", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="SAP_CRM_XREF"),
            BusinessKeyPart(source_id=s1, table_id=t_crm, col_name="CUST_INT_NO", canonical_col_name="KUNNR", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="SAP_CRM_XREF"),
        ],
        source_bindings=[sb_bind(s1, t_kna1, {"MANDT": "MANDT", "KUNNR": "KUNNR"}), sb_bind(s1, t_crm, {"MANDT": "MANDT", "KUNNR": "CUST_INT_NO"})],
    )
    crm_hub = DraftHubSpec(
        hub_name="hub_erp_customer_crm", concept_uri=None, key_tier="TIER_3_LOCAL_SCOPED",
        business_keys=[
            BusinessKeyPart(source_id=s1, table_id=t_crm, col_name="MANDT", canonical_col_name="MANDT", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="SAP_CRM_XREF"),
            BusinessKeyPart(source_id=s1, table_id=t_crm, col_name="CUST_INT_NO", canonical_col_name="KUNNR", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="SAP_CRM_XREF"),
        ],
        source_bindings=[sb_bind(s1, t_crm, {"MANDT": "MANDT", "KUNNR": "CUST_INT_NO"})],
    )
    hubs = [
        cust_hub, crm_hub,
        hub_spec("hub_erp_material", f"{ns}/ErpMaterial", "TIER_1_GLOBAL_STANDARD", [(s1, t_mara, "MANDT", "GLOBAL"), (s1, t_mara, "MATNR", "GLOBAL")]),
        hub_spec("hub_sales_order", f"{ns}/SalesOrder", "TIER_2_ENTERPRISE_SOR", [(s1, t_vbak, "MANDT", "SAP_VBAK"), (s1, t_vbak, "VBELN", "SAP_VBAK")]),
        hub_spec("hub_erp_order_item", f"{ns}/SalesOrderItem", "TIER_2_ENTERPRISE_SOR", [(s1, t_vbap, c, "SAP_VBAP") for c in ("MANDT", "VBELN", "POSNR")]),
        hub_spec("hub_accounting_segment", f"{ns}/AccountingSegment", "TIER_2_ENTERPRISE_SOR", [(s1, t_bseg, c, "SAP_BSEG") for c in ("MANDT", "BUKRS", "BELNR", "GJAHR", "BUZEI")]),
        hub_spec("hub_cost_center", f"{ns}/CostCenter", "TIER_2_ENTERPRISE_SOR", [(s1, t_bseg, "MANDT", "SAP_KOSTL"), (s1, t_bseg, "KOSTL", "SAP_KOSTL")]),
        hub_spec("hub_profit_center", f"{ns}/ProfitCenter", "TIER_2_ENTERPRISE_SOR", [(s1, t_bseg, "MANDT", "SAP_PRCTR"), (s1, t_bseg, "PRCTR", "SAP_PRCTR")]),
    ]
    links = [
        lnk_spec("sal_erp_customer_xref", f"{ns}/sal_erp_customer_xref", [lp_part("hub_erp_customer", "erp_cust", "hk_erp_customer", ["MANDT", "CUST_INT_NO"], tbl_id=t_crm), lp_part("hub_erp_customer_crm", "crm_cust", "hk_customer_crm", ["MANDT", "CUST_INT_NO"], tbl_id=t_crm)], s1, t_crm, kind="SAME_AS", col_maps={"MANDT": "MANDT", "CUST_INT_NO": "CUST_INT_NO"}),
        lnk_spec("lnk_sales_order_customer", f"{ns}/lnk_sales_order_customer", [lp_part("hub_sales_order", "order", "hk_sales_order", ["MANDT", "VBELN"]), lp_part("hub_erp_customer", "customer", "hk_erp_customer", ["MANDT", "KUNNR"], tbl_id=t_kna1)], s1, t_vbak),
        lnk_spec("lnk_sales_order_item", f"{ns}/lnk_sales_order_item", [lp_part("hub_sales_order", "order", "hk_sales_order", ["MANDT", "VBELN"]), lp_part("hub_erp_order_item", "item", "hk_erp_order_item", ["MANDT", "VBELN", "POSNR"])], s1, t_vbap),
        lnk_spec("lnk_order_item_material", f"{ns}/lnk_order_item_material", [lp_part("hub_erp_order_item", "item", "hk_erp_order_item", ["MANDT", "VBELN", "POSNR"]), lp_part("hub_erp_material", "material", "hk_erp_material", ["MANDT", "MATNR"])], s1, t_vbap),
        lnk_spec("lnk_order_delivery_item", f"{ns}/lnk_order_delivery_item", [lp_part("hub_erp_order_item", "item", "hk_erp_order_item", ["CLNT_CD", "DOC_NR", "POS_IDX"]), lp_part("hub_sales_order", "order", "hk_sales_order", ["CLNT_CD", "DOC_NR"])], s1, t_lips),
        lnk_spec("lnk_bseg_posting", None, [lp_part("hub_accounting_segment", "segment", "hk_accounting_segment", ["MANDT", "BUKRS", "BELNR", "GJAHR", "BUZEI"]), lp_part("hub_cost_center", "cost_center", "hk_cost_center", ["MANDT", "KOSTL"]), lp_part("hub_erp_customer", "customer", "hk_erp_customer", ["MANDT", "KUNNR"], tbl_id=t_kna1), lp_part("hub_profit_center", "profit_center", "hk_profit_center", ["MANDT", "PRCTR"])], s1, t_bseg),
    ]
    def _esat(
        name: str,
        parent: str,
        tid: str,
        cols: list[str],
        decs: AbstractSet[str] = frozenset(),
        *,
        pii: bool = False,
    ) -> DraftSatelliteSpec:
        flds = [df_field(c, DEC_18_4 if c in decs else "UTF8_STRING", pii=pii) for c in cols]
        return sat_spec(name, parent, s1, tid, flds, kind="PII" if pii else "STANDARD", extra_cols={c: c.upper() for c in cols})

    c_nfc, c_cjk = "Kundennummer_\u00c4nderung", "\u9867\u5ba2\u30e9\u30f3\u30af"
    sats = [
        sat_spec("sat_erp_customer", "hub_erp_customer", s1, t_kna1, [df_field("name1"), df_field("erdat"), df_field("cjk_rank"), df_field("attr_nfc")], extra_cols={"name1": "NAME1", "erdat": "ERDAT", "cjk_rank": c_cjk, "attr_nfc": c_nfc}),
        _esat("sat_erp_customer_pii", "hub_erp_customer", t_kna1, ["stcd1_tax_pii"], pii=True),
        _esat("sat_erp_customer_crm", "hub_erp_customer_crm", t_crm, ["crm_tier"]),
        _esat("sat_erp_material", "hub_erp_material", t_mara, ["mtart", "ntgew", "gewei"], {"ntgew"}),
        _esat("sat_sales_order", "hub_sales_order", t_vbak, ["auart", "erdat", "waerk"]),
        _esat("sat_sales_order_item", "hub_erp_order_item", t_vbap, ["kwmeng", "vrkme", "netwr"], {"kwmeng", "netwr"}),
        _esat("sat_order_delivery_item", "lnk_order_delivery_item", t_lips, ["lfimg", "meins"], {"lfimg"}),
        _esat("sat_accounting_segment", "hub_accounting_segment", t_bseg, ["dmbtr"], {"dmbtr"}),
        _esat("sat_cost_center", "hub_cost_center", t_bseg, ["kostl_txt"]),
        _esat("sat_cost_center_pii", "hub_cost_center", t_bseg, ["kostl_mgr_email"], pii=True),
        _esat("sat_profit_center", "hub_profit_center", t_bseg, ["prctr_seg", "prctr_txt"]),
    ]
    draft = DraftVaultIR(project_id=fix.domain_id, ontology_version="2.0.0", wave_number=1, hubs=hubs, links=links, satellites=sats)
    return ont, draft.model_copy(update={"column_triage": auto_triage(profiles, draft)})
