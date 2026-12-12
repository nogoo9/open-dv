"""Asset Management (FIBO) Graph A & DraftVaultIR builder (Task 3.4-B)."""

from __future__ import annotations

from opendv.models.business_vault import (
    BinaryArithExpr,
    BusinessComputedFieldSpec,
    BusinessSatInputSpec,
    ColRefExpr,
    DraftBusinessRuleSatSpec,
    LiteralExpr,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftPitSpec, DraftVaultIR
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


def build_asset_management(
    fix: FiveDomainBenchmarkFixture, profiles: list[SourceProfile], pack_sha: str
) -> tuple[GraphAOntology, DraftVaultIR]:
    """Build AM Graph A + DraftVaultIR targeting FIBO-Core + Business Rule Sat + PIT."""
    ns = "urn:opendv:eval:asset_management"
    f_iss = "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/FinancialInstruments/Issuer"
    f_sec = "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/FinancialInstruments/Security"
    f_lei = "https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LEIEntities/LegalEntityIdentifier"
    f_act = "https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Account"

    s1, s2 = "am_ibor", "am_esg_wide"
    t_iss, t_sec, t_fil = f"{s1}:issuers", f"{s1}:securities", f"{s1}:institutional_filers"
    t_hld, t_yc, t_nav = f"{s1}:holdings_13f", f"{s1}:yield_curves", f"{s1}:portfolio_nav_history"
    t_ref, t_wide = f"{s1}:ref_breach_severity", f"{s2}:am_esg_stewardship_wide"
    e_sev = f"{ns}/ref_breach_severity"
    pid = fix.reference_pack_id

    concepts = [
        con_spec(
            ns, "Issuer", "TIER_1_GLOBAL_STANDARD",
            [ca_attr("lei_code", bk=True), ca_attr("cik"), ca_attr("company_name"), ca_attr("exchange_mic")],
            [tb_bind(s1, t_iss, c) for c in ("lei_code", "cik", "company_name", "exchange_mic")],
            bkcc="GLEIF_LEI", std_uri=f_iss, pack_id=pid, pack_sha=pack_sha,
        ),
        con_spec(
            ns, "Security", "TIER_1_GLOBAL_STANDARD",
            [ca_attr("isin", bk=True), ca_attr("cusip"), ca_attr("ticker"), ca_attr("security_type"), ca_attr("currency_cd")],
            [tb_bind(s1, t_sec, c) for c in ("isin", "cusip", "ticker", "security_type", "currency_cd")],
            bkcc="ISO_6166_ISIN", std_uri=f_sec, pack_id=pid, pack_sha=pack_sha,
        ),
        con_spec(
            ns, "InstitutionalFiler", "TIER_1_GLOBAL_STANDARD",
            [ca_attr("filer_cik", bk=True), ca_attr("filer_name")],
            [tb_bind(s1, t_fil, "filer_cik"), tb_bind(s1, t_fil, "filer_name")],
            bkcc="SEC_EDGAR_CIK", std_uri=f_lei, pack_id=pid, pack_sha=pack_sha,
        ),
        con_spec(
            ns, "YieldCurve", "TIER_2_ENTERPRISE_SOR",
            [ca_attr("curve_id", bk=True), ca_attr("observation_date", "DATE32", temporal="event_timestamp"),
             ca_attr("rate_2y", DEC_18_4), ca_attr("rate_10y", DEC_18_4), ca_attr("spread_10y_2y", DEC_18_4)],
            [tb_bind(s1, t_yc, c) for c in ("curve_id", "observation_date", "rate_2y", "rate_10y", "spread_10y_2y")],
        ),
        con_spec(
            ns, "PortfolioNav", "TIER_2_ENTERPRISE_SOR",
            [ca_attr("portfolio_code", bk=True), ca_attr("share_class", bk=True),
             ca_attr("as_of_date", "DATE32"), ca_attr("applied_dts", "DATE32", temporal="bitemporal_effective"),
             ca_attr("nav_per_share", DEC_18_4), ca_attr("aum_usd", DEC_18_4), ca_attr("restatement_reason")],
            [tb_bind(s1, t_nav, c) for c in ("portfolio_code", "share_class", "applied_dts", "nav_per_share")],
            std_uri=f_act, pack_id=pid, pack_sha=pack_sha,
        ),
        con_spec(
            ns, "EsgRating", "TIER_2_ENTERPRISE_SOR",
            [ca_attr("esg_rating_id", bk=True), ca_attr("esg_provider_code"), ca_attr("esg_overall_grade")],
            [tb_bind(s2, t_wide, c) for c in ("esg_rating_id", "esg_provider_code", "esg_overall_grade")],
        ),
        con_spec(
            ns, "CarbonDisclosure", "TIER_2_ENTERPRISE_SOR",
            [ca_attr("carbon_disclosure_id", bk=True), ca_attr("scope1_tco2e", DEC_18_4),
             ca_attr("carbon_intensity_tco2e_per_musd", DEC_18_4)],
            [tb_bind(s2, t_wide, c) for c in ("carbon_disclosure_id", "scope1_tco2e", "carbon_intensity_tco2e_per_musd")],
        ),
        con_spec(
            ns, "ProxyBallot", "TIER_2_ENTERPRISE_SOR",
            [ca_attr("proxy_ballot_id", bk=True), ca_attr("proposal_category"), ca_attr("vote_cast"),
             ca_attr("stewardship_officer_email", pii=True)],
            [tb_bind(s2, t_wide, c) for c in ("proxy_ballot_id", "proposal_category", "vote_cast", "stewardship_officer_email")],
            gov_tags=["PII_ISOLATION"],
        ),
        con_spec(
            ns, "MandateRule", "TIER_2_ENTERPRISE_SOR",
            [ca_attr("mandate_rule_id", bk=True), ca_attr("mandate_policy_name"), ca_attr("breach_severity", enum_uri=e_sev)],
            [tb_bind(s2, t_wide, c) for c in ("mandate_rule_id", "mandate_policy_name", "breach_severity")],
        ),
    ]
    hld_attrs = [
        ca_attr("holding_id", bk=True), ca_attr("shares", "INT64"), ca_attr("market_value_usd", DEC_18_4),
        ca_attr("haircut_bps", DEC_18_4), ca_attr("custodian_fee_bps", DEC_18_4),
        ca_attr("as_of_date", "DATE32", temporal="event_timestamp"),
    ]
    rels = [
        rel_spec(ns, "lnk_security_issuer", "Security", "Issuer", t_sec, ["isin", "lei_code"], ["lei_code"]),
        rel_spec(ns, "lnk_holding", "InstitutionalFiler", "Security", t_hld, ["filer_cik", "isin"], ["isin"], attrs=hld_attrs),
        rel_spec(ns, "lnk_esg_security", "EsgRating", "Security", t_wide, ["esg_rating_id", "isin"], ["isin"]),
        rel_spec(ns, "lnk_proxy_filer", "ProxyBallot", "InstitutionalFiler", t_wide, ["proxy_ballot_id", "filer_cik"], ["filer_cik"]),
        rel_spec(ns, "lnk_esg_mandate", "EsgRating", "MandateRule", t_wide, ["esg_rating_id", "mandate_rule_id"], ["mandate_rule_id"]),
        rel_spec(ns, "lnk_esg_carbon", "EsgRating", "CarbonDisclosure", t_wide, ["esg_rating_id", "carbon_disclosure_id"], ["carbon_disclosure_id"]),
    ]
    enums = [enum_spec(ns, "ref_breach_severity", {"COMPLIANT": "Compliant", "SOFT_WARN": "Soft Warning", "HARD_BREACH": "Hard Breach"}, s1, t_ref, "severity_code")]
    cqs = [
        cq_spec(ns, "CQ-AM-01", "Filers holding HARD_BREACH securities during inverted yield curve",
                "InstitutionalFiler", ["InstitutionalFiler", "Security", "Issuer", "EsgRating", "MandateRule"],
                ["lnk_holding", "lnk_security_issuer", "lnk_esg_security", "lnk_esg_mandate"],
                [("InstitutionalFiler", "filer_cik", "NONE"), ("Security", "isin", "NONE"), ("MandateRule", "breach_severity", "NONE")]),
        cq_spec(ns, "CQ-AM-02", "Point-in-time restated NAV per portfolio and share class",
                "PortfolioNav", ["PortfolioNav"], [],
                [("PortfolioNav", "portfolio_code", "NONE"), ("PortfolioNav", "share_class", "NONE"), ("PortfolioNav", "nav_per_share", "NONE")],
                mode="BITEMPORAL_AS_AT", as_of="2026-03-31T23:59:59Z"),
        cq_spec(ns, "CQ-AM-03", "Basis-point custodian fee USD and haircut-adjusted market value per holding",
                "InstitutionalFiler", ["InstitutionalFiler", "Security"], ["lnk_holding"],
                [("lnk_holding", "holding_id", "NONE"), ("lnk_holding", "market_value_usd", "NONE"), ("lnk_holding", "custodian_fee_bps", "NONE")]),
        cq_spec(ns, "CQ-AM-04", "Opposing proxy ballots per proposal category without officer PII",
                "ProxyBallot", ["ProxyBallot"], [],
                [("ProxyBallot", "proposal_category", "NONE"), ("ProxyBallot", "proxy_ballot_id", "COUNT_DISTINCT")], aggs=["ProxyBallot"]),
    ]
    ont = GraphAOntology(ontology_version="2.0.0", domain_namespace=ns, concepts=concepts, relationships=rels, enumerations=enums, competency_questions=cqs)
    hubs = [
        hub_spec("hub_issuer", f"{ns}/Issuer", "TIER_1_GLOBAL_STANDARD", [(s1, t_iss, "lei_code", "GLOBAL")]),
        hub_spec("hub_security", f"{ns}/Security", "TIER_1_GLOBAL_STANDARD", [(s1, t_sec, "isin", "GLOBAL")]),
        hub_spec("hub_institutional_filer", f"{ns}/InstitutionalFiler", "TIER_1_GLOBAL_STANDARD", [(s1, t_fil, "filer_cik", "GLOBAL")]),
        hub_spec("hub_yield_curve", f"{ns}/YieldCurve", "TIER_2_ENTERPRISE_SOR", [(s1, t_yc, "curve_id", "IBOR_YC")]),
        hub_spec("hub_portfolio_nav", f"{ns}/PortfolioNav", "TIER_2_ENTERPRISE_SOR", [(s1, t_nav, "portfolio_code", "IBOR_NAV"), (s1, t_nav, "share_class", "IBOR_NAV")]),
        hub_spec("hub_esg_rating", f"{ns}/EsgRating", "TIER_2_ENTERPRISE_SOR", [(s2, t_wide, "esg_rating_id", "ESG_RATE")]),
        hub_spec("hub_carbon_disclosure", f"{ns}/CarbonDisclosure", "TIER_2_ENTERPRISE_SOR", [(s2, t_wide, "carbon_disclosure_id", "CARBON")]),
        hub_spec("hub_proxy_ballot", f"{ns}/ProxyBallot", "TIER_2_ENTERPRISE_SOR", [(s2, t_wide, "proxy_ballot_id", "PROXY")]),
        hub_spec("hub_mandate_rule", f"{ns}/MandateRule", "TIER_2_ENTERPRISE_SOR", [(s2, t_wide, "mandate_rule_id", "MANDATE")]),
    ]
    links = [
        lnk_spec("lnk_security_issuer", f"{ns}/lnk_security_issuer", [lp_part("hub_security", "security", "hk_security", ["isin"]), lp_part("hub_issuer", "issuer", "hk_issuer", ["lei_code"])], s1, t_sec),
        lnk_spec("lnk_holding", f"{ns}/lnk_holding", [lp_part("hub_institutional_filer", "filer", "hk_institutional_filer", ["filer_cik"]), lp_part("hub_security", "security", "hk_security", ["isin"])], s1, t_hld, deg=["holding_id"]),
        lnk_spec("lnk_esg_security", f"{ns}/lnk_esg_security", [lp_part("hub_esg_rating", "esg", "hk_esg_rating", ["esg_rating_id"]), lp_part("hub_security", "security", "hk_security", ["isin"])], s2, t_wide),
        lnk_spec("lnk_proxy_filer", f"{ns}/lnk_proxy_filer", [lp_part("hub_proxy_ballot", "ballot", "hk_proxy_ballot", ["proxy_ballot_id"]), lp_part("hub_institutional_filer", "filer", "hk_institutional_filer", ["filer_cik"])], s2, t_wide),
        lnk_spec("lnk_esg_mandate", f"{ns}/lnk_esg_mandate", [lp_part("hub_esg_rating", "esg", "hk_esg_rating", ["esg_rating_id"]), lp_part("hub_mandate_rule", "mandate", "hk_mandate_rule", ["mandate_rule_id"])], s2, t_wide),
        lnk_spec("lnk_esg_carbon", f"{ns}/lnk_esg_carbon", [lp_part("hub_esg_rating", "esg", "hk_esg_rating", ["esg_rating_id"]), lp_part("hub_carbon_disclosure", "carbon", "hk_carbon_disclosure", ["carbon_disclosure_id"])], s2, t_wide),
    ]
    sats = [
        sat_spec("sat_issuer", "hub_issuer", s1, t_iss, [df_field("cik"), df_field("company_name"), df_field("exchange_mic")]),
        sat_spec("sat_security", "hub_security", s1, t_sec, [df_field("cusip"), df_field("ticker"), df_field("security_type"), df_field("currency_cd")]),
        sat_spec("sat_institutional_filer", "hub_institutional_filer", s1, t_fil, [df_field("filer_name")]),
        sat_spec("sat_yield_curve", "hub_yield_curve", s1, t_yc, [df_field("observation_date", "DATE32"), df_field("rate_2y", DEC_18_4), df_field("rate_10y", DEC_18_4), df_field("spread_10y_2y", DEC_18_4)]),
        sat_spec("sat_portfolio_nav", "hub_portfolio_nav", s1, t_nav, [df_field("as_of_date", "DATE32"), df_field("nav_per_share", DEC_18_4), df_field("aum_usd", DEC_18_4), df_field("restatement_reason")], bitemporal=True, applied_dts="applied_dts"),
        sat_spec("sat_holding", "lnk_holding", s1, t_hld, [df_field("shares", "INT64"), df_field("market_value_usd", DEC_18_4), df_field("haircut_bps", DEC_18_4), df_field("custodian_fee_bps", DEC_18_4), df_field("as_of_date", "DATE32")]),
        sat_spec("sat_esg_rating", "hub_esg_rating", s2, t_wide, [df_field("esg_provider_code"), df_field("esg_overall_grade")]),
        sat_spec("sat_carbon_disclosure", "hub_carbon_disclosure", s2, t_wide, [df_field("scope1_tco2e", DEC_18_4), df_field("carbon_intensity_tco2e_per_musd", DEC_18_4)]),
        sat_spec("sat_proxy_ballot", "hub_proxy_ballot", s2, t_wide, [df_field("proposal_category"), df_field("vote_cast")]),
        sat_spec("sat_proxy_ballot_pii", "hub_proxy_ballot", s2, t_wide, [df_field("stewardship_officer_email", pii=True)], kind="PII"),
        sat_spec("sat_mandate_rule", "hub_mandate_rule", s2, t_wide, [df_field("mandate_policy_name"), df_field("breach_severity")]),
    ]
    bv_sats = [
        DraftBusinessRuleSatSpec(
            sat_name="bv_sat_holding_economics",
            parent_name="lnk_holding",
            rule_id="BR-AM-BPS",
            inputs=[BusinessSatInputSpec(alias="h", entity_name="lnk_holding", join_kind="ANCHOR"), BusinessSatInputSpec(alias="sh", entity_name="sat_holding", join_kind="INNER")],
            computed_fields=[
                BusinessComputedFieldSpec(
                    name="custodian_fee_usd", logical_type=DEC_18_4,
                    expr=BinaryArithExpr(op="DIV_SAFE", left=BinaryArithExpr(op="MUL", left=ColRefExpr(source_alias="sh", column_name="market_value_usd"), right=ColRefExpr(source_alias="sh", column_name="custodian_fee_bps")), right=LiteralExpr(value=10000.0, logical_type=DEC_18_4)),
                ),
                BusinessComputedFieldSpec(
                    name="haircut_adj_mv_usd", logical_type=DEC_18_4,
                    expr=BinaryArithExpr(op="MUL", left=ColRefExpr(source_alias="sh", column_name="market_value_usd"), right=BinaryArithExpr(op="SUB", left=LiteralExpr(value=1.0, logical_type=DEC_18_4), right=BinaryArithExpr(op="DIV_SAFE", left=ColRefExpr(source_alias="sh", column_name="haircut_bps"), right=LiteralExpr(value=10000.0, logical_type=DEC_18_4)))),
                ),
            ],
        )
    ]
    pits = [DraftPitSpec(pit_name="pit_portfolio_nav", root_entity="hub_portfolio_nav", root_entity_kind="HUB", target_satellites=["sat_portfolio_nav"])]
    draft = DraftVaultIR(project_id=fix.domain_id, ontology_version="2.0.0", wave_number=1, hubs=hubs, links=links, satellites=sats, pits=pits, business_rule_sats=bv_sats)
    return ont, draft.model_copy(update={"column_triage": auto_triage(profiles, draft)})
