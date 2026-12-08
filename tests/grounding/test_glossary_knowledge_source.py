"""M2.2 tests for GlossaryKnowledgeSource, YAML loader security, and ReDoS guard."""

from __future__ import annotations

import pytest

from opendv.grounding import KnowledgeSource
from opendv.grounding.providers.glossary import (
    MAX_GLOSSARY_BYTES,
    GlossaryKnowledgeSource,
    get_example_glossary_path,
    load_glossary,
    validate_safe_regex,
)
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    TableEvidence,
)


def _det_policy() -> GroundingPolicy:
    return GroundingPolicy(mode="deterministic_only", skip_reason="glossary unit test")


def test_example_glossary_loads_and_covers_all_kinds() -> None:
    """Bundled example_glossary.yaml loads cleanly and maps all 10 glossary kinds."""
    src = GlossaryKnowledgeSource()
    assert isinstance(src, KnowledgeSource)
    assert get_example_glossary_path().is_file()
    cal = src.calibration_params
    assert cal is not None
    assert cal.calibration_mode == "empirical_calibrated"
    assert cal.T == 0.5
    assert cal.s_null_base == -1.22
    assert cal.gamma_null == 0.10
    assert cal.c_cal == 2.95
    assert cal.beta_0 == -1.2
    assert cal.channel_weights == {
        "lex": 2.2,
        "surface": 2.4,
        "shape_range": 1.8,
        "anchor": 1.1,
        "agent": 2.0,
    }
    assert src.pack_sha256 == src.metadata.sha256
    assert src.metadata.anchor_entry_kinds == frozenset({"glossary_term"})
    assert src.metadata.origin_kind == "reference_standard"

    cust = src.get_item("urn:opendv:glossary:customer")
    assert (
        cust is not None
        and cust.entry_kind == "glossary_term"
        and cust.semantic_context.archetype == "entity"
    )

    inv = src.get_item("urn:opendv:glossary:billing_invoice")
    assert (
        inv is not None
        and inv.entry_kind == "glossary_term"
        and inv.semantic_context.archetype == "event_occurrence"
    )

    cid = src.get_item("urn:opendv:glossary:customer_id")
    assert cid is not None and cid.semantic_context.archetype == "identifier"
    assert cid.semantic_context.identified_entity_uri == "urn:opendv:glossary:customer"

    amt = src.get_item("urn:opendv:glossary:order_total_amount")
    assert amt is not None and amt.semantic_context.archetype == "value_object"

    status = src.get_item("urn:opendv:glossary:subscription_status")
    assert status is not None and status.semantic_context.archetype == "code_classifier"

    email = src.get_item("urn:opendv:glossary:customer_email")
    assert email is not None and email.semantic_context.pii_category_hint == "EMAIL"

    # R5-M12: kind: relationship -> ("object_property", None), excluded from anchor recall
    rel = src.get_item("urn:opendv:glossary:billed_to_customer")
    assert rel is not None
    assert rel.entry_kind == "object_property"
    assert rel.semantic_context.archetype is None
    assert rel.semantic_context.domain_entity_uri == "urn:opendv:glossary:billing_invoice"
    assert rel.semantic_context.target_entity_uri == "urn:opendv:glossary:customer"
    anchor_hits = src.recall_by_text(
        "billed to customer", entry_kinds=src.metadata.anchor_entry_kinds
    )
    assert all(h.entry_id != "urn:opendv:glossary:billed_to_customer" for h in anchor_hits)


def test_glossary_bytes_size_limit_and_yaml_anchor_alias_rejection() -> None:
    """Verify pre-read bytes loading (R5-M2), >8MB rejection, and YAML anchor/alias blocking."""
    assert MAX_GLOSSARY_BYTES == 8 * 1024 * 1024
    raw_bytes = get_example_glossary_path().read_bytes()
    src = GlossaryKnowledgeSource(glossary_bytes=raw_bytes)
    assert src.get_item("urn:opendv:glossary:customer") is not None

    oversized = b"version: 1\nterms:\n  t:\n    label: T\n    definition: " + b"a" * (
        MAX_GLOSSARY_BYTES + 10
    )
    with pytest.raises(OpenDVError) as size_exc:
        load_glossary(glossary_bytes=oversized)
    assert size_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    yaml_with_alias = """
version: 1
terms:
  base_term: &anchor_base
    label: Base Term
    definition: Base definition
  aliased_term: *anchor_base
"""
    with pytest.raises(OpenDVError) as alias_exc:
        load_glossary(glossary_text=yaml_with_alias)
    assert alias_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    yaml_with_lone_anchor = """
version: 1
terms:
  lone_term: &lone_anchor
    label: Lone Term
    definition: Lone definition
"""
    with pytest.raises(OpenDVError) as anchor_exc:
        load_glossary(glossary_text=yaml_with_lone_anchor)
    assert anchor_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_glossary_redos_regex_guard() -> None:
    """Pure-Python ReDoS guard rejects nested/sequential quantifiers, (?x), (?#...), lookarounds, backrefs."""
    for valid in (
        r"^CUST-[0-9]{4,10}$",
        r"^INV-[0-9]{4}-[0-9]{4,8}$",
        r"^(?:USD|EUR)?$",
        r"^(?:foo|bar)$",
        r"^(?:[A-Z]{2})?$",
        r"^(?:foo)+$",
        r"[+?*]",
        r"^[+?*]=$",
        r"^[\(\[]?[A-Z]+[\)\]]?$",
        r"^(?P<idx>[A-Z]{2})$",
        r"(?i)^foo+$",
        r"^(?i:foo)+$",
        r"^[0-9]{1,4}-[0-9]{1,2}-[0-9]{1,2}$",
        r"^(?:USD|EUR|GBP|CAD|JPY)$",
        r"^USD|EUR|GBP|CAD|JPY$",
        r"^[A-Z]{1,100}$",
        r"^(?:USD|EUR)-([0-9]{1,4})-([0-9]{1,2})-([0-9]{1,2})$",
        r"^(?:a|aa)(?:b|bb)(?:c|cc)$",
        r"^(?:(?:A|B)|(?:C|D))$",
        r"^a{1000}a{1000}a{1000}a{1000}b$",
    ):
        compiled = validate_safe_regex(valid)
        assert compiled is not None
    assert validate_safe_regex(r"^CUST-[0-9]{4,10}$").fullmatch("CUST-12345") is not None

    for evil in (
        r"^(a+)+$",
        r"^(a*)*$",
        r"^(a|a)+$",
        r"^(?:[a-z]+)*$",
        r"^(?=[a-z]+)+a$",
        r"^(a)\1+$",
        r"((?:a|aa))+$",
        r"(a?){25}a{25}$",
        r"(a{0,1}){25}a{25}$",
        r"((?:a)?){25}a{25}$",
        r"(a{,25})+$",
        r"(a+){,25}b$",
        r"(a|aa){,25}$",
        r"(a{,1}){25}a{25}$",
        r"(?x)(a|aa) +$",
        r"(?x)(a ?) {25} a{25}$",
        "(?x)#[\n(a|aa)+$\n#]",
        r"(?x:a|aa)+$",
        r"(?im-x:a|aa)+$",
        r"(?#[)(a|aa)+$(?#])",
        "a*" * 18 + "b$",
        "(?:a*)" * 18 + "b$",
        ".*" * 12 + "b$",
        "a?" * 25 + "a{25}$",
        r"(a{,})+$",
        r"^(a{,})+$",
        r"(a{,})+?$",
        r"(a+){,}b$",
        r"(a{,}){,}b$",
        r"(a|aa){,}b$",
        "a{,}" * 18 + "b$",
        r"(a*a*a*)$",
        r"^.*.*.*b$",
        "(?:a|)" * 30 + "b$",
        "(?:a|aa)" * 35 + "b$",
        "(?i:a|aa)" * 35 + "b$",
        "(?:a|aa|aaa)" * 20 + "b$",
        "(a|aa)" * 30 + "b$",
        r"(a*a*)$",
        r"(a+a+)$",
        r"^a{0,500}a{0,500}a{0,500}a{0,500}b$",
        r"^a*a{0,500}a{0,500}a{0,500}b$",
        r"^a{0,64}a{0,64}a{0,64}a{0,64}b$",
        r"^a{0,200}a{0,200}a{0,200}a{0,200}b$",
        r"a{,9999}a{,9999}a{,9999}a{,9999}b$",
        r"^a*a{0,16}a{0,16}a{0,16}b$",
        r"^a{0,2000}a{0,16}a{0,16}a{0,16}b$",
        r"^a*(?:a|aa)(?:a|aa)(?:a|aa)a{0,16}a{0,16}a{0,16}b$",
        (
            r"^a*(?:a|aa|aaa|aaaa|aaaaa|aaaaaa)"
            r"(?:a|aa|aaa|aaaa|aaaaa|aaaaaa)"
            r"(?:a|aa|aaa|aaaa|aaaaa|aaaaaa)a{0,16}a{0,16}a{0,16}b$"
        ),
        (
            r"^(?:a|aa|aaa|aaaa|aaaaa|aaaaaa|aaaaaaa|aaaaaaaa|aaaaaaaaa|aaaaaaaaaa)"
            r"(?:a|aa|aaa|aaaa|aaaaa|aaaaaa|aaaaaaa|aaaaaaaa|aaaaaaaaa|aaaaaaaaaa)"
            r"(?:a|aa|aaa|aaaa|aaaaa|aaaaaa|aaaaaaa|aaaaaaaa|aaaaaaaaa|aaaaaaaaaa)"
            r"a{0,16}a{0,16}a{0,16}a{0,16}b$"
        ),
        f"^a{{0,{'9' * 400}}}$",
        "a" * 513,
        "[unclosed",
        r"^.*a{0,15}[a-z]{990}b$",
        r"^.*a{0,3}a{0,3}[a-z]{990}b$",
        r"^.*(?:a|aa|aaa|aaaa)(?:a|aa|aaa|aaaa)[a-z]{990}b$",
        r"^.*" + "(?=[a-z]{1000})" * 30 + "b$",
        r"^.*a{0,3}a{0,3}" + "(?=[a-z]{1000})" * 32 + "b$",
        r"^a{0,7}a{0,7}a{0,7}" + "(?=[a-z]{1000})" * 32 + "b$",
        r"^.*a{0,3}a{0,3}" + "a" * 490 + "b$",
        r"^(?=a)a$",
        r"^(?!b)a$",
        r"^a(?<=a)$",
        r"^a(?<!b)$",
        r"^a(?#comment)b$",
        r"^a{0,3}" + "(" * 100 + "a" + ")" * 100 + "*b$",
        r"^" + "(" * 126 + "a" + ")" * 126 + "*b$",
        r"^(?:" + "(" * 126 + "aa" + ")" * 126 + ")*b$",
    ):
        with pytest.raises(OpenDVError) as exc_info:
            validate_safe_regex(evil)
        assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_glossary_no_fibo_acronyms_or_checksums_and_surface_scoring() -> None:
    """GlossaryKnowledgeSource disables FIBO acronyms/checksums and scores allowed_values & patterns."""
    src = GlossaryKnowledgeSource()
    assert src.expand_query_terms(["nav", "lei", "sec"]) == ["nav", "lei", "sec"]

    # allowed_values match
    status_hits = src.match_values_or_mentions(["ACTIVE", "TRIALING", "PAST_DUE"])
    assert any(h.entry_id == "urn:opendv:glossary:subscription_status" for h in status_hits)

    # regex pattern match
    cust_hits = src.match_values_or_mentions(["CUST-10001", "CUST-20002"])
    assert any(h.entry_id == "urn:opendv:glossary:customer_id" for h in cust_hits)

    # expected_type hard veto (numeric column vs date term)
    col = ColumnEvidence(
        column_name="invoice_issued_date", data_type="BIGINT", sample_values=[10, 20]
    )
    tbl_req = GroundingRequest(
        tables=[TableEvidence(table_name="billing_invoice", columns=[col])],
        policy=_det_policy(),
    )
    resp = ColumnGroundingEngine(src).ground(tbl_req)
    col_res = resp.tables[0].columns[0]
    assert all(c.entry_id != "urn:opendv:glossary:invoice_issued_date" for c in col_res.choices)


def test_flat_glossary_dynamic_anchor_entry_kinds_and_engine_integration() -> None:
    """Flat glossaries without entity/event terms emit empty anchor_entry_kinds; structured glossaries emit anchors."""
    flat_yaml = """
version: 1
terms:
  order_id:
    label: Order ID
    definition: Enterprise order key.
    kind: identifier
  order_status:
    label: Order Status
    definition: Status of customer order.
    kind: code
    allowed_values:
      - OPEN
      - CLOSED
"""
    flat_src = GlossaryKnowledgeSource(glossary_text=flat_yaml)
    assert flat_src.metadata.anchor_entry_kinds == frozenset()

    flat_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="orders",
                columns=[
                    ColumnEvidence(
                        column_name="order_id",
                        data_type="VARCHAR",
                        is_pk=True,
                        sample_values=[f"ORD-{i}" for i in range(15)],
                    ),
                    ColumnEvidence(
                        column_name="order_status",
                        data_type="VARCHAR",
                        sample_values=["OPEN", "CLOSED"] * 10,
                    ),
                ],
            )
        ],
        policy=_det_policy(),
    )
    flat_resp = ColumnGroundingEngine(flat_src).ground(flat_req)
    assert flat_resp.tables[0].inferred_table_anchors == []
    by_col = {c.column_name: c for c in flat_resp.tables[0].columns}
    assert by_col["order_status"].choices[0].entry_id == "urn:opendv:glossary:order_status"

    # Structured example glossary produces non-empty table anchor and zero FIBO URIs
    struct_src = GlossaryKnowledgeSource()
    struct_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="billing_invoice",
                columns=[
                    ColumnEvidence(
                        column_name="invoice_id",
                        data_type="VARCHAR",
                        is_pk=True,
                        sample_values=[f"INV-2026-{i:04d}" for i in range(15)],
                    ),
                    ColumnEvidence(
                        column_name="order_total_amount",
                        data_type="DECIMAL(18,2)",
                        sample_values=[100.5 + i for i in range(15)],
                    ),
                    ColumnEvidence(
                        column_name="iso_currency_code",
                        data_type="VARCHAR",
                        sample_values=["USD", "EUR"] * 8,
                    ),
                ],
            )
        ],
        policy=_det_policy(),
    )
    struct_resp = ColumnGroundingEngine(struct_src).ground(struct_req)
    assert struct_resp.tables[0].inferred_table_anchors
    assert (
        struct_resp.tables[0].inferred_table_anchors[0].entry_id
        == "urn:opendv:glossary:billing_invoice"
    )
    for col_res in struct_resp.tables[0].columns:
        for ch in col_res.choices:
            assert "edmcouncil.org/fibo" not in ch.entry_id


# --- Case-insensitive reference resolution (UAT-ARB-01 regression) ---


def _ci_glossary_yaml(*, parent_ref: str = "Entity_Base", extra: str = "") -> str:
    return (
        "version: 1\nterms:\n"
        "  category:\n    label: Category\n    definition: Product category.\n    kind: entity\n"
        "    aliases: [Categories]\n"
        "  category_name:\n    label: Category Name\n    definition: Name of a category.\n"
        "    kind: attribute\n    domain_entity: Category\n    aliases: [CategoryName]\n"
        "  entity_base:\n    label: Base\n    definition: Base entity.\n    kind: entity\n"
        f"  child_entity:\n    label: Child\n    definition: Child entity.\n    kind: entity\n    parent: {parent_ref}\n"
        f"{extra}"
    )


def test_glossary_reference_case_mismatch_is_resolved() -> None:
    """A ref differing from the term id only by case validates and resolves to that term."""
    from opendv.grounding.providers.glossary import validate_glossary_references

    loaded = load_glossary(glossary_text=_ci_glossary_yaml())
    validate_glossary_references(loaded.document)
    src = GlossaryKnowledgeSource(glossary_bytes=_ci_glossary_yaml().encode("utf-8"))
    item = src.get_item("urn:opendv:glossary:category_name")
    assert item is not None
    assert item.neighborhood_links["domain"] == ["urn:opendv:glossary:category"]
    child = src.get_item("urn:opendv:glossary:child_entity")
    assert child is not None and child.parent_ids == ["urn:opendv:glossary:entity_base"]


def test_glossary_reference_unknown_term_still_rejected() -> None:
    from opendv.grounding.providers.glossary import validate_glossary_references

    bad = _ci_glossary_yaml().replace("domain_entity: Category", "domain_entity: Categoryy")
    with pytest.raises(OpenDVError) as exc:
        validate_glossary_references(load_glossary(glossary_text=bad).document)
    assert exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION


def test_glossary_reference_ambiguous_case_variants_rejected() -> None:
    """Two ids differing only by case make a non-exact ref ambiguous (not silently picked)."""
    from opendv.grounding.providers.glossary import validate_glossary_references

    extra = "  Category:\n    label: Category Upper\n    definition: Duplicate.\n    kind: entity\n"
    yaml_text = _ci_glossary_yaml(extra=extra).replace(
        "domain_entity: Category", "domain_entity: CATEGORY"
    )
    doc = load_glossary(glossary_text=yaml_text).document
    with pytest.raises(OpenDVError) as exc:
        validate_glossary_references(doc)
    assert exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION


def test_glossary_parent_cycle_detected_through_case_mismatched_refs() -> None:
    from opendv.grounding.providers.glossary import validate_glossary_references

    cyc = (
        "version: 1\nterms:\n"
        "  alpha:\n    label: A\n    definition: A.\n    kind: entity\n    parent: BETA\n"
        "  beta:\n    label: B\n    definition: B.\n    kind: entity\n    parent: Alpha\n"
    )
    with pytest.raises(OpenDVError) as exc:
        validate_glossary_references(load_glossary(glossary_text=cyc).document)
    assert "cycle" in exc.value.detail.lower() or "cycle" in str(exc.value).lower()


def test_prune_keeps_audit_term_referenced_with_different_case() -> None:
    from opendv.grounding.providers.glossary import GlossaryTermSpec
    from opendv.service.workflows._glossary_bootstrap import _prune_post_llm_terms

    terms = {
        "created_at": GlossaryTermSpec(label="Created", definition="Audit ts.", kind="temporal"),
        "order": GlossaryTermSpec(
            label="Order", definition="An order.", kind="entity", identifies="Created_At"
        ),
    }
    assert "created_at" in _prune_post_llm_terms(terms)


def test_glossary_reference_separator_and_case_variants_resolve() -> None:
    """CamelCase refs resolve to snake_case term ids (UAT-ARB-01: CustomerDemographic)."""
    from opendv.grounding.providers.glossary._ref_resolution import resolve_term_key

    ids = ["customer_demographic", "order_line", "Order-Header"]
    assert resolve_term_key("CustomerDemographic", ids) == "customer_demographic"
    assert resolve_term_key("order line", ids) == "order_line"
    assert resolve_term_key("orderheader", ids) == "Order-Header"
    assert resolve_term_key("customer_demographic", ids) == "customer_demographic"
    assert resolve_term_key("Customer", ids) is None
    assert resolve_term_key("ORDER_LINE", [*ids, "orderline"]) is None  # ambiguous


def _item(term_id: str, **kw: object):  # type: ignore[no-untyped-def]
    from opendv.models.grounding_packets import BootstrapTermItem

    return BootstrapTermItem(term_id=term_id, label=term_id, definition="d", **kw)  # type: ignore[arg-type]


def test_to_term_id_canonicalizes_case_and_separators() -> None:
    from opendv.grounding.providers.glossary._ref_resolution import to_term_id

    assert to_term_id("CustomerDemographic") == "customer_demographic"
    assert to_term_id("EmployeeID") == "employee_id"
    assert to_term_id("XMLParser") == "xml_parser"
    assert to_term_id("order-line items") == "order_line_items"
    assert to_term_id("already_snake") == "already_snake"
    assert to_term_id("address2") == "address2"


def test_canonicalize_term_items_rewrites_ids_and_local_refs() -> None:
    from opendv.grounding.providers.glossary._ref_resolution import canonicalize_term_items

    items = [
        _item("Category", kind="entity"),
        _item(
            "CategoryName",
            kind="attribute",
            domain_entity="Category",
            parent="urn:opendv:glossary:base",
            identifies="http://example.org/x",
        ),
        _item("child", kind="entity", parent="CustomerDemographic"),
    ]
    out = canonicalize_term_items(items, known_ids={"customer_demographic"})
    assert [i.term_id for i in out] == ["category", "category_name", "child"]
    assert out[1].domain_entity == "category"
    assert out[1].parent == "urn:opendv:glossary:base"  # external refs untouched
    assert out[1].identifies == "http://example.org/x"
    assert out[2].parent == "customer_demographic"
    assert items[0].term_id == "Category"  # inputs not mutated


def test_canonicalize_term_items_rejects_collisions_and_empty_ids() -> None:
    from opendv.grounding.providers.glossary._ref_resolution import canonicalize_term_items

    with pytest.raises(ValueError, match="Duplicate term_id"):
        canonicalize_term_items([_item("OrderLine"), _item("order_line")], known_ids=())
    with pytest.raises(ValueError, match="no alphanumeric"):
        canonicalize_term_items([_item("___")], known_ids=())


def test_bootstrap_shard_validation_accepts_camelcase_refs_after_canonicalization() -> None:
    from opendv.models.grounding_packets import BootstrapDraftOutput
    from opendv.service.workflows._glossary_bootstrap import _validate_shard_terms

    out = BootstrapDraftOutput(
        terms=[
            _item("CustomerDemographic", kind="entity"),
            _item("birth_date", kind="temporal", domain_entity="CustomerDemographic"),
        ]
    )
    terms = _validate_shard_terms(out, accumulated_terms={}, base_terms={})
    assert set(terms) == {"customer_demographic", "birth_date"}
    assert terms["birth_date"].domain_entity == "customer_demographic"


def test_glossary_expected_type_veto_and_boost_rules() -> None:
    """Verify expected_type veto and shape_range_score boost across temporal, boolean, and numeric columns."""
    import yaml

    from opendv.models.grounding import InferredValueProfile
    from opendv.models.grounding_spi import RecallHit
    from opendv.models.sources import ColumnShapeStats

    glossary_doc = {
        "version": 1,
        "terms": {
            "order_date": {
                "label": "Order Date",
                "definition": "Calendar date when order was placed.",
                "kind": "temporal",
                "aliases": ["order_date"],
                "expected_type": "date",
            },
            "is_active": {
                "label": "Is Active",
                "definition": "Active status flag.",
                "kind": "attribute",
                "aliases": ["is_active"],
                "expected_type": "boolean",
            },
            "unit_count": {
                "label": "Unit Count",
                "definition": "Integer quantity of units.",
                "kind": "quantity_measure",
                "aliases": ["unit_count"],
                "expected_type": "integer",
            },
            "net_amount": {
                "label": "Net Amount",
                "definition": "Decimal monetary amount.",
                "kind": "quantity_measure",
                "aliases": ["net_amount"],
                "expected_type": "number",
            },
        },
    }
    src = GlossaryKnowledgeSource(glossary_bytes=yaml.safe_dump(glossary_doc).encode("utf-8"))
    shape = ColumnShapeStats(profiled_non_null_count=2, distinct_ratio=1.0)
    date_col = ColumnEvidence(
        column_name="order_date",
        data_type="DATE",
        sample_values=["2026-01-01", "2026-01-02"],
    )
    date_prof = InferredValueProfile(
        observed_sample_count=2,
        non_null_count=2,
        masked_count=0,
        declared_logical_type="DATE32",
        inferred_logical_type="DATE32",
        type_confidence=1.0,
        shape=shape,
    )
    hits_for_date = [
        RecallHit(
            entry_id="urn:opendv:glossary:missing_term",
            label="Missing",
            entry_kind="glossary_term",
            raw_score=0.9,  # type: ignore[arg-type]
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
        RecallHit(
            entry_id="urn:opendv:glossary:order_date",
            label="Order Date",
            entry_kind="glossary_term",
            raw_score=0.9,  # type: ignore[arg-type]
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
        RecallHit(
            entry_id="urn:opendv:glossary:unit_count",
            label="Unit Count",
            entry_kind="glossary_term",
            raw_score=0.7,  # type: ignore[arg-type]
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
    ]
    eval_date = src.evaluate_structured_candidates(date_col, date_prof, hits_for_date)
    by_id_date = {r.entry_id: r for r in eval_date}
    assert "urn:opendv:glossary:missing_term" not in by_id_date
    assert by_id_date["urn:opendv:glossary:order_date"].hard_veto is False
    assert by_id_date["urn:opendv:glossary:order_date"].shape_range_score == pytest.approx(0.9)
    assert by_id_date["urn:opendv:glossary:unit_count"].hard_veto is True
    assert (
        by_id_date["urn:opendv:glossary:unit_count"].veto_reason
        == "expected_numeric_contradicts_temporal_or_boolean"
    )

    bool_col = ColumnEvidence(
        column_name="is_active",
        data_type="BOOLEAN",
        sample_values=["true", "false"],
    )
    bool_prof = InferredValueProfile(
        observed_sample_count=2,
        non_null_count=2,
        masked_count=0,
        declared_logical_type="BOOLEAN",
        inferred_logical_type="BOOLEAN",
        type_confidence=1.0,
        shape=shape,
    )
    hits_for_bool = [
        RecallHit(
            entry_id="urn:opendv:glossary:is_active",
            label="Is Active",
            entry_kind="glossary_term",
            raw_score=0.9,  # type: ignore[arg-type]
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
        RecallHit(
            entry_id="urn:opendv:glossary:net_amount",
            label="Net Amount",
            entry_kind="glossary_term",
            raw_score=0.7,  # type: ignore[arg-type]
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
    ]
    eval_bool = src.evaluate_structured_candidates(bool_col, bool_prof, hits_for_bool)
    by_id_bool = {r.entry_id: r for r in eval_bool}
    assert by_id_bool["urn:opendv:glossary:is_active"].hard_veto is False
    assert by_id_bool["urn:opendv:glossary:is_active"].shape_range_score == pytest.approx(0.9)
    assert by_id_bool["urn:opendv:glossary:net_amount"].hard_veto is True
    assert (
        by_id_bool["urn:opendv:glossary:net_amount"].veto_reason
        == "expected_numeric_contradicts_temporal_or_boolean"
    )
