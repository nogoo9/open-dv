"""Telecom & B2B SaaS (TMF SID) Graph A & DraftVaultIR builder (Task 3.4-B)."""

from __future__ import annotations

from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import (
    DecimalType,
    DraftPitSpec,
    DraftStagingSpec,
    DraftVaultIR,
    StructuredExtractSpec,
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
    tb_bind,
)


def build_telecom(
    fix: FiveDomainBenchmarkFixture, profiles: list[SourceProfile], pack_sha: str
) -> tuple[GraphAOntology, DraftVaultIR]:
    """Build Telecom/SaaS Graph A + DraftVaultIR with StructType, JSON path, T_LNK & Link-PIT."""
    ns, s1, pid = "urn:opendv:eval:telecom", "telco_saas", fix.reference_pack_id
    t_acc, t_sub_b, t_sub_c = f"{s1}:accounts", f"{s1}:subscribers_billing", f"{s1}:subscribers_crm"
    t_dev, t_sub, t_whk = f"{s1}:devices", f"{s1}:subscriptions", f"{s1}:saas_webhooks"
    t_cdr, t_ref = f"{s1}:cdr_usage_events", f"{s1}:ref_service_tier"
    e_tier = f"{ns}/ref_service_tier"
    dec_12_4 = DecimalType(precision=12, scale=4)

    concepts = [
        con_spec(ns, "Account", "TIER_1_GLOBAL_STANDARD", [ca_attr("account_uuid", bk=True), ca_attr("org_name"), ca_attr("plan_sku"), ca_attr("seat_limit", "INT64"), ca_attr("overage_rate_usd", dec_12_4)], [tb_bind(s1, t_acc, "account_uuid"), tb_bind(s1, t_acc, "org_name")], bkcc="RFC9562_UUIDV7", std_uri="https://tmforum.org/oda/CustomerAccount", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "Subscriber", "TIER_1_GLOBAL_STANDARD", [ca_attr("msisdn_e164", bk=True), ca_attr("service_tier", enum_uri=e_tier), ca_attr("sales_region"), ca_attr("activated_dts", "DATE32", temporal="valid_from"), ca_attr("subscriber_email", pii=True)], [tb_bind(s1, t_sub_b, "msisdn_e164"), tb_bind(s1, t_sub_b, "service_tier"), tb_bind(s1, t_sub_b, "subscriber_email"), tb_bind(s1, t_sub_c, "msisdn_e164"), tb_bind(s1, t_sub_c, "sales_region")], bkcc="ITU_E164", std_uri="https://tmforum.org/oda/Subscriber", pack_id=pid, pack_sha=pack_sha, gov_tags=["PII_ISOLATION"]),
        con_spec(ns, "Device", "TIER_1_GLOBAL_STANDARD", [ca_attr("imei", bk=True), ca_attr("device_model")], [tb_bind(s1, t_dev, "imei"), tb_bind(s1, t_dev, "device_model")], bkcc="GSMA_IMEI", std_uri="https://tmforum.org/oda/PhysicalDevice", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "Subscription", "TIER_2_ENTERPRISE_SOR", [ca_attr("subscription_id", bk=True)], [tb_bind(s1, t_sub, "subscription_id")], bkcc="TMF_SUB", std_uri="https://tmforum.org/oda/ProductOffering", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "WebhookEvent", "TIER_2_ENTERPRISE_SOR", [ca_attr("webhook_id", bk=True), ca_attr("received_dts", "TIMESTAMP_UTC_US", temporal="event_timestamp"), ca_attr("event_type"), ca_attr("mrr_delta_usd", DEC_18_4)], [tb_bind(s1, t_whk, "webhook_id"), tb_bind(s1, t_whk, "received_dts")], bkcc="SAAS_WHK"),
    ]
    sub_attrs = [ca_attr("mrr_usd", DEC_18_4), ca_attr("currency_cd"), ca_attr("sla_uptime_pct", DEC_18_4), ca_attr("sla_class_cd"), ca_attr("commercial_applied_dts", "DATE32", temporal="bitemporal_effective"), ca_attr("sla_applied_dts", "DATE32")]
    cdr_attrs = [ca_attr("cdr_event_id", bk=True), ca_attr("event_dts", "TIMESTAMP_UTC_US", temporal="event_timestamp"), ca_attr("duration_sec", "INT64"), ca_attr("bytes_transferred", "INT64"), ca_attr("orig_msisdn_e164"), ca_attr("imei")]
    rels = [
        rel_spec(ns, "lnk_account_subscriber", "Account", "Subscriber", t_sub_b, ["account_uuid", "msisdn_e164"], ["msisdn_e164"]),
        rel_spec(ns, "lnk_subscriber_device", "Subscriber", "Device", t_dev, ["msisdn_e164", "imei"], ["imei"]),
        rel_spec(ns, "lnk_account_subscription", "Account", "Subscription", t_sub, ["account_uuid", "subscription_id"], ["subscription_id"], attrs=sub_attrs),
        rel_spec(ns, "t_lnk_cdr_usage", "Subscriber", "Device", t_cdr, ["orig_msisdn_e164", "imei"], ["imei"], attrs=cdr_attrs),
        rel_spec(ns, "lnk_webhook_account", "WebhookEvent", "Account", t_whk, ["webhook_id", "account_uuid"], ["account_uuid"]),
    ]
    enums = [enum_spec(ns, "ref_service_tier", {"STANDARD": "Standard", "CARRIER_PRO": "Carrier Pro", "ENTERPRISE": "Enterprise"}, s1, t_ref, "tier_code")]
    cqs = [
        cq_spec(ns, "CQ-TEL-01", "Point-in-time MRR and SLA uptime joining 2 subscription Link-Sats", "Account", ["Account", "Subscriber", "Subscription"], ["lnk_account_subscriber", "lnk_account_subscription"], [("Subscription", "subscription_id", "NONE"), ("lnk_account_subscription", "mrr_usd", "NONE"), ("lnk_account_subscription", "sla_uptime_pct", "NONE")], mode="AS_OF_PIT", as_of="2026-03-31T23:59:59Z"),
        cq_spec(ns, "CQ-TEL-02", "CDR usage duration and bytes per originating E.164 subscriber and IMEI", "Subscriber", ["Subscriber", "Device"], ["t_lnk_cdr_usage"], [("t_lnk_cdr_usage", "orig_msisdn_e164", "NONE"), ("t_lnk_cdr_usage", "imei", "NONE"), ("t_lnk_cdr_usage", "duration_sec", "SUM"), ("t_lnk_cdr_usage", "bytes_transferred", "SUM")], aggs=["Subscriber", "Device"]),
        cq_spec(ns, "CQ-TEL-03", "Canonical E.164 service tier under billing-over-CRM COALESCE survivorship", "Subscriber", ["Subscriber"], [], [("Subscriber", "msisdn_e164", "NONE"), ("Subscriber", "service_tier", "NONE")]),
        cq_spec(ns, "CQ-TEL-04", "Webhook JSON-path expansion MRR and StructType seat limits per account", "Account", ["Account", "Subscription", "WebhookEvent"], ["lnk_account_subscription", "lnk_webhook_account"], [("Account", "account_uuid", "NONE"), ("Account", "seat_limit", "NONE"), ("WebhookEvent", "mrr_delta_usd", "NONE")]),
    ]
    ont = GraphAOntology(ontology_version="2.0.0", domain_namespace=ns, concepts=concepts, relationships=rels, enumerations=enums, competency_questions=cqs)
    staging = [
        DraftStagingSpec(
            source_id=s1, table_id=t_acc,
            structured_extracts=[
                StructuredExtractSpec(target_col="plan_sku", source_ref="plan_struct", extract_kind="STRUCT_FIELD", path_segments=("plan_sku",), logical_type="UTF8_STRING"),
                StructuredExtractSpec(target_col="seat_limit", source_ref="plan_struct", extract_kind="STRUCT_FIELD", path_segments=("seat_limit",), logical_type="INT64"),
                StructuredExtractSpec(target_col="overage_rate_usd", source_ref="plan_struct", extract_kind="STRUCT_FIELD", path_segments=("overage_rate_usd",), logical_type=dec_12_4),
            ],
        ),
        DraftStagingSpec(
            source_id=s1, table_id=t_whk,
            structured_extracts=[
                StructuredExtractSpec(target_col="event_type", source_ref="payload_json", extract_kind="JSON_PATH", path_segments=("event_type",), logical_type="UTF8_STRING"),
                StructuredExtractSpec(target_col="account_uuid", source_ref="payload_json", extract_kind="JSON_PATH", path_segments=("payload", "account_uuid"), logical_type="UTF8_STRING"),
                StructuredExtractSpec(target_col="mrr_delta_usd", source_ref="payload_json", extract_kind="JSON_PATH", path_segments=("payload", "mrr_delta_usd"), logical_type=DEC_18_4),
            ],
        ),
    ]
    hubs = [
        hub_spec("hub_account", f"{ns}/Account", "TIER_1_GLOBAL_STANDARD", [(s1, t_acc, "account_uuid", "GLOBAL")]),
        hub_spec("hub_subscriber", f"{ns}/Subscriber", "TIER_1_GLOBAL_STANDARD", [(s1, t_sub_b, "msisdn_e164", "GLOBAL"), (s1, t_sub_c, "msisdn_e164", "GLOBAL")], priority=[f"{s1}:subscribers_billing", f"{s1}:subscribers_crm"]),
        hub_spec("hub_device", f"{ns}/Device", "TIER_1_GLOBAL_STANDARD", [(s1, t_dev, "imei", "GLOBAL")]),
        hub_spec("hub_subscription", f"{ns}/Subscription", "TIER_2_ENTERPRISE_SOR", [(s1, t_sub, "subscription_id", "TMF_SUB")]),
        hub_spec("hub_webhook_event", f"{ns}/WebhookEvent", "TIER_2_ENTERPRISE_SOR", [(s1, t_whk, "webhook_id", "SAAS_WHK")]),
    ]
    links = [
        lnk_spec("lnk_account_subscriber", f"{ns}/lnk_account_subscriber", [lp_part("hub_account", "account", "hk_account", ["account_uuid"]), lp_part("hub_subscriber", "subscriber", "hk_subscriber", ["msisdn_e164"], tbl_id=t_sub_b)], s1, t_sub_b),
        lnk_spec("lnk_subscriber_device", f"{ns}/lnk_subscriber_device", [lp_part("hub_subscriber", "subscriber", "hk_subscriber", ["msisdn_e164"], tbl_id=t_sub_b), lp_part("hub_device", "device", "hk_device", ["imei"])], s1, t_dev),
        lnk_spec("lnk_account_subscription", f"{ns}/lnk_account_subscription", [lp_part("hub_account", "account", "hk_account", ["account_uuid"]), lp_part("hub_subscription", "subscription", "hk_subscription", ["subscription_id"]), lp_part("hub_subscriber", "subscriber", "hk_subscriber", ["msisdn_e164"], tbl_id=t_sub_b)], s1, t_sub),
        lnk_spec("t_lnk_cdr_usage", f"{ns}/t_lnk_cdr_usage", [lp_part("hub_subscriber", "originating", "hk_subscriber_orig", ["orig_msisdn_e164"], tbl_id=t_sub_b), lp_part("hub_subscriber", "terminating", "hk_subscriber_term", ["term_msisdn_e164"], tbl_id=t_sub_b), lp_part("hub_device", "device", "hk_device", ["imei"])], s1, t_cdr, kind="TRANSACTIONAL", deg=["cdr_event_id"], attrs=[df_field("event_dts", "TIMESTAMP_UTC_US"), df_field("duration_sec", "INT64"), df_field("bytes_transferred", "INT64")]),
        lnk_spec("lnk_webhook_account", f"{ns}/lnk_webhook_account", [lp_part("hub_webhook_event", "webhook", "hk_webhook_event", ["webhook_id"]), lp_part("hub_account", "account", "hk_account", ["account_uuid"])], s1, t_whk),
    ]
    sats = [
        sat_spec("sat_account", "hub_account", s1, t_acc, [df_field("org_name"), df_field("plan_sku"), df_field("seat_limit", "INT64"), df_field("overage_rate_usd", dec_12_4)]),
        sat_spec("sat_subscriber_billing", "hub_subscriber", s1, t_sub_b, [df_field("service_tier"), df_field("activated_dts", "DATE32")]),
        sat_spec("sat_subscriber_crm", "hub_subscriber", s1, t_sub_c, [df_field("service_tier"), df_field("sales_region")]),
        sat_spec("sat_subscriber_pii", "hub_subscriber", s1, t_sub_b, [df_field("subscriber_email", pii=True)], kind="PII"),
        sat_spec("sat_device", "hub_device", s1, t_dev, [df_field("device_model")]),
        sat_spec("sat_lnk_sub_commercial", "lnk_account_subscription", s1, t_sub, [df_field("mrr_usd", DEC_18_4), df_field("currency_cd")], bitemporal=True, applied_dts="commercial_applied_dts"),
        sat_spec("sat_lnk_sub_sla", "lnk_account_subscription", s1, t_sub, [df_field("sla_uptime_pct", DEC_18_4), df_field("sla_class_cd")], bitemporal=True, applied_dts="sla_applied_dts"),
        sat_spec("sat_webhook_event", "hub_webhook_event", s1, t_whk, [df_field("received_dts", "TIMESTAMP_UTC_US"), df_field("event_type"), df_field("mrr_delta_usd", DEC_18_4)]),
    ]
    pits = [
        DraftPitSpec(
            pit_name="pit_lnk_account_subscription",
            root_entity="lnk_account_subscription",
            root_entity_kind="LINK",
            target_satellites=["sat_lnk_sub_commercial", "sat_lnk_sub_sla"],
        )
    ]
    draft = DraftVaultIR(project_id=fix.domain_id, ontology_version="2.0.0", wave_number=1, staging_specs=staging, hubs=hubs, links=links, satellites=sats, pits=pits)
    return ont, draft.model_copy(update={"column_triage": auto_triage(profiles, draft)})
