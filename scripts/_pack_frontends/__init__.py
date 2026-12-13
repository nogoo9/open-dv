"""Multi-frontend offline Pack v2 compiler registry, archetype classifier, and JCS assembler."""

from __future__ import annotations

import collections
import hashlib
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Literal

from opendv.grounding.providers.fibo.closure import minimal_taxonomic_leaves
from opendv.models.json_hasher import dumps_jcs_bytes

FrontendFormat = Literal["auto", "owl", "skos", "linkml"]

DEFAULT_PACK_COMPILED_AT = "2026-12-01T00:00:00Z"

_CAMEL_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+"
)

# 9-archetype priority local names preserving FIBO/CMNS rules and generalizing across verticals
_ID_PRIORITY_NAMES: Final[frozenset[str]] = frozenset(
    {
        "OrganizationIdentifier",
        "FinancialInstrumentIdentifier",
        "AccountIdentifier",
        "PartyIdentifier",
        "RegistryIdentifier",
        "MarketIdentifier",
        "BankAccountIdentifier",
        "PersonIdentifier",
        "NationalProviderIdentifier",
        "GlobalTradeItemNumber",
        "GlobalLocationNumber",
        "InternationalMobileEquipmentIdentity",
        "InternationalMobileSubscriberIdentity",
        "MobileSubscriberISDNNumber",
        "MedicalRecordNumber",
        "StockKeepingUnit",
        "SerialShippingContainerCode",
        "IntegratedCircuitCardIdentifier",
        "SubscriberIdentity",
    }
)
_ID_PRIORITY_EXCLUDED: Final[frozenset[str]] = frozenset(
    {"EntityLegalFormIdentifier", "CurrencyIdentifier"}
)
_CODE_CLASSIFIER_NAMES: Final[frozenset[str]] = frozenset(
    {
        "CodeElement",
        "Classifier",
        "MeasurementUnit",
        "UnitOfMeasure",
        "GeopoliticalEntity",
        "Country",
        "Currency",
        "Convention",
        "DayCountConvention",
        "BusinessDayConvention",
        "EntityLegalFormIdentifier",
        "CurrencyIdentifier",
        "Enumeration",
        "AdministrativeGender",
        "Concept",
        "Classification",
    }
)
_CODE_SUFFIX_TOKENS: Final[frozenset[str]] = frozenset(
    {"code", "status", "type", "category", "classification", "enum"}
)
_TEMPORAL_NAMES: Final[frozenset[str]] = frozenset(
    {
        "TimeInstant",
        "Date",
        "DateTime",
        "DatePeriod",
        "Duration",
        "ExplicitDate",
        "DateOfBirth",
        "BirthDate",
        "Instant",
        "Period",
        "Interval",
        "Time",
    }
)
_TEMPORAL_SUFFIX_TOKENS: Final[frozenset[str]] = frozenset(
    {"date", "datetime", "time", "instant", "period", "duration", "interval"}
)
_QUANTITY_NAMES: Final[frozenset[str]] = frozenset(
    {
        "QuantityValue",
        "Percentage",
        "Ratio",
        "MonetaryAmount",
        "MonetaryPrice",
        "InterestRate",
        "QuantitativeValue",
        "PriceSpecification",
        "MonetaryValue",
    }
)
_QUANTITY_SUFFIX_TOKENS: Final[frozenset[str]] = frozenset(
    {"quantity", "amount", "measure", "price", "rate", "ratio"}
)
_VALUE_OBJECT_NAMES: Final[frozenset[str]] = frozenset(
    {
        "Name",
        "ContextualName",
        "OrganizationName",
        "PersonName",
        "Address",
        "StreetAddress",
        "ConventionalStreetAddress",
        "PostalAddress",
        "ElectronicMailAddress",
        "TelephoneNumber",
        "Rating",
        "RatingScore",
        "ContractualDefinition",
        "ContactPoint",
        "HumanName",
        "TelecomAddress",
    }
)
_VALUE_OBJECT_EXCLUDED: Final[frozenset[str]] = frozenset(
    {"Covenant", "Collateral", "Option"}
)
_PARTY_ROLE_NAMES: Final[frozenset[str]] = frozenset(
    {"PartyRole", "AgentRole", "FunctionalRole", "ThingInRole"}
)
_EVENT_NAMES: Final[frozenset[str]] = frozenset(
    {
        "Occurrence",
        "Event",
        "Action",
        "ParcelDelivery",
        "UsageRecord",
        "Condition",
        "Claim",
        "TroubleTicket",
        "Encounter",
        "Observation",
        "Procedure",
        "ShippingEvent",
    }
)
_EVENT_SUFFIX_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "event",
        "encounter",
        "observation",
        "procedure",
        "execution",
        "interaction",
        "transaction",
        "activity",
        "occurrence",
    }
)
_AGREEMENT_NAMES: Final[frozenset[str]] = frozenset(
    {
        "Agreement",
        "Contract",
        "Order",
        "PurchaseOrder",
        "ProductOrder",
        "CustomerOrder",
        "Subscription",
        "Policy",
        "Invoice",
        "Offer",
        "Coverage",
        "MedicationRequest",
    }
)
_AGREEMENT_SUFFIX_TOKENS: Final[frozenset[str]] = frozenset(
    {"agreement", "contract", "order"}
)

_RDF_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".ttl", ".rdf", ".owl", ".nt", ".n3", ".trig", ".jsonld"}
)
_YAML_EXTENSIONS: Final[frozenset[str]] = frozenset({".yaml", ".yml"})


def uri_local_name(uri: str) -> str:
    """Return local fragment/segment name of an ontology URI."""
    return uri.rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def humanize_local_name(local: str) -> str:
    """Convert CamelCase or snake_case identifier into lowercase space-separated words."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", local)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    spaced = spaced.replace("_", " ").replace("-", " ")
    return " ".join(spaced.split()).lower()


def _camel_snake_tokens(local: str) -> list[str]:
    tokens: list[str] = []
    for seg in re.split(r"[^A-Za-z0-9]+", local):
        if not seg:
            continue
        tokens.extend(tok.lower() for tok in _CAMEL_TOKEN_RE.findall(seg))
    return tokens


def classify_general_archetype(
    uri: str,
    ancestors: set[str],
    *,
    identified_entity_uris: Sequence[str] = (),
    is_played_by: Sequence[str] = (),
    is_enum_or_skos_code: bool = False,
) -> str:
    """Classify a class/concept into one of the 9 canonical Open-DV semantic archetypes.

    Archetypes: identifier, code_classifier, temporal, quantity_measure, value_object,
    party_role, event_occurrence, agreement, entity.
    """
    local_self = uri_local_name(uri)
    anc_locals = {uri_local_name(a) for a in (ancestors | {uri}) if a}
    anc_tokens = [_camel_snake_tokens(loc) for loc in anc_locals if loc]

    if local_self not in _ID_PRIORITY_EXCLUDED and (
        bool(anc_locals & _ID_PRIORITY_NAMES) or bool(identified_entity_uris)
    ):
        return "identifier"

    if is_enum_or_skos_code or (anc_locals & _CODE_CLASSIFIER_NAMES):
        return "code_classifier"
    if any(toks and toks[-1] in _CODE_SUFFIX_TOKENS for toks in anc_tokens):
        return "code_classifier"

    if local_self not in _ID_PRIORITY_EXCLUDED and (
        "Identifier" in anc_locals
        or any(toks and toks[-1] in ("identifier", "id") for toks in anc_tokens)
    ):
        return "identifier"

    if (anc_locals & _TEMPORAL_NAMES) or any(
        toks
        and (
            toks[-1] in _TEMPORAL_SUFFIX_TOKENS
            or (len(toks) >= 2 and toks[-2:] == ["date", "time"])
        )
        for toks in anc_tokens
    ):
        return "temporal"

    if (anc_locals & _QUANTITY_NAMES) or any(
        toks and ("monetary" in toks or toks[-1] in _QUANTITY_SUFFIX_TOKENS)
        for toks in anc_tokens
    ):
        return "quantity_measure"

    if not (anc_locals & _VALUE_OBJECT_EXCLUDED) and (
        bool(anc_locals & _VALUE_OBJECT_NAMES)
        or any(toks and toks[-1] in ("address", "name") for toks in anc_tokens)
    ):
        return "value_object"

    if (
        bool(is_played_by)
        or bool(anc_locals & _PARTY_ROLE_NAMES)
        or any(toks and toks[-1] == "role" for toks in anc_tokens)
    ):
        return "party_role"

    if (anc_locals & _EVENT_NAMES) or any(
        toks and toks[-1] in _EVENT_SUFFIX_TOKENS for toks in anc_tokens
    ):
        return "event_occurrence"

    if (anc_locals & _AGREEMENT_NAMES) or any(
        toks and toks[-1] in _AGREEMENT_SUFFIX_TOKENS for toks in anc_tokens
    ):
        return "agreement"

    return "entity"


def inherit_and_classify_classes(
    classes: dict[str, dict[str, Any]],
    *,
    is_skos_taxonomy: bool = False,
) -> None:
    """Propagate inherited is_played_by/identified_entity_uris leaves and assign archetypes."""
    ancestors_map: dict[str, set[str]] = {}
    for start in classes:
        visited: set[str] = {start}
        queue: collections.deque[str] = collections.deque([start])
        while queue:
            curr = queue.popleft()
            entry = classes.get(curr)
            if not entry:
                continue
            for parent in entry.get("sub_class_of", ()):
                if isinstance(parent, str) and parent and parent not in visited:
                    visited.add(parent)
                    queue.append(parent)
        ancestors_map[start] = visited

    def _anc_fn(u: str) -> set[str]:
        return ancestors_map.get(u, {u})

    inherited_played: dict[str, list[str]] = {}
    inherited_ident: dict[str, list[str]] = {}
    for uri, anc_set in ancestors_map.items():
        raw_pb = list(classes[uri].get("is_played_by", ()))
        raw_id = list(classes[uri].get("identified_entity_uris", ()))
        for anc in sorted(anc_set):
            if anc == uri or anc not in classes:
                continue
            raw_pb.extend(classes[anc].get("is_played_by", ()))
            raw_id.extend(classes[anc].get("identified_entity_uris", ()))
        inherited_played[uri] = minimal_taxonomic_leaves(raw_pb, _anc_fn) if raw_pb else []
        inherited_ident[uri] = minimal_taxonomic_leaves(raw_id, _anc_fn) if raw_id else []

    for uri, c_val in classes.items():
        played = inherited_played[uri]
        ident = inherited_ident[uri]
        c_val["is_played_by"] = played
        c_val["identified_entity_uris"] = ident
        is_code = is_skos_taxonomy or c_val.get("archetype") == "code_classifier"
        c_val["archetype"] = classify_general_archetype(
            uri,
            ancestors_map[uri],
            identified_entity_uris=ident,
            is_played_by=played,
            is_enum_or_skos_code=is_code,
        )


def _is_linkml_json(path: Path) -> bool:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError(f"Failed to parse JSON ontology source {path}: {err}") from err
    if not isinstance(parsed, dict):
        return False
    if "@context" in parsed or "@graph" in parsed:
        return False
    return bool(
        any(k in parsed for k in ("classes", "slots", "enums", "types"))
    )


def detect_source_format(sources: Sequence[Path]) -> Literal["owl", "skos", "linkml"]:
    """Auto-detect ontology frontend format ('linkml', 'skos', or 'owl') from source files."""
    if not sources:
        raise ValueError("At least one ontology source path is required")

    for src in sources:
        if not src.exists():
            raise FileNotFoundError(f"Ontology source path does not exist: {src}")

    suffixes = {src.suffix.lower() for src in sources}
    if suffixes <= _YAML_EXTENSIONS:
        return "linkml"
    if ".json" in suffixes and all(
        src.suffix.lower() != ".json" or _is_linkml_json(src) for src in sources
    ) and suffixes <= (_YAML_EXTENSIONS | {".json"}):
        return "linkml"

    # Inspect RDF graph to distinguish pure/primary SKOS concept schemes from OWL/RDFS
    import rdflib
    from rdflib import OWL, RDF, RDFS, SKOS
    from scripts._pack_frontends._owl_rdfs import is_builtin_metamodel_uri, load_rdf_sources

    g = load_rdf_sources(sources)
    has_owl_or_rdfs_class = any(
        isinstance(subj, rdflib.URIRef) and not is_builtin_metamodel_uri(str(subj))
        for cls_type in (OWL.Class, RDFS.Class)
        for subj in g.subjects(RDF.type, cls_type)
    )
    has_skos_concept = any(
        isinstance(subj, rdflib.URIRef)
        for subj in (
            *g.subjects(RDF.type, SKOS.Concept),
            *g.subjects(RDF.type, SKOS.ConceptScheme),
            *g.objects(None, SKOS.hasTopConcept),
            *g.subjects(SKOS.inScheme, None),
            *g.subjects(SKOS.topConceptOf, None),
        )
    )
    if has_skos_concept and not has_owl_or_rdfs_class:
        return "skos"
    if any(ext in suffixes for ext in _RDF_EXTENSIONS) or len(g) > 0:
        return "owl"
    raise ValueError(f"Unable to detect ontology format for sources: {[str(s) for s in sources]}")


def compile_pack_v2(
    classes: dict[str, Any],
    properties: dict[str, Any],
    individuals: dict[str, Any] | None = None,
    *,
    pack_id: str,
    version: str = "2.0.0",
    compiled_at: str = DEFAULT_PACK_COMPILED_AT,
    modules: Sequence[str] = (),
    source_format: str | None = None,
    upstream_repo: str | None = None,
    upstream_tag: str | None = None,
    upstream_commit: str | None = None,
    is_fixture: bool = False,
) -> tuple[bytes, dict[str, Any], str, str]:
    """Assemble and serialize canonical RFC 8785 JCS Pack v2 bytes (zero trailing newline)."""
    pack: dict[str, Any] = {
        "classes": classes,
        "individuals": individuals or {},
        "metadata": {
            "compiled_at": compiled_at,
            "modules": sorted({str(m) for m in modules if m}),
            "pack_id": pack_id,
            "pack_schema_version": "2.0.0",
            "version": version,
        },
        "properties": properties,
    }
    meta: dict[str, Any] = pack["metadata"]
    if source_format:
        meta["source_format"] = source_format
    if upstream_repo:
        meta["upstream_repo"] = upstream_repo
    if upstream_tag:
        meta["upstream_tag"] = upstream_tag
    if upstream_commit:
        meta["upstream_commit"] = upstream_commit
    if is_fixture:
        meta["is_fixture"] = True
    raw_bytes = dumps_jcs_bytes(pack)
    sha256_full = hashlib.sha256(raw_bytes).hexdigest()
    return raw_bytes, pack, sha256_full, sha256_full[:8]


FrontendExtractor = Callable[..., tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]


def get_frontend_extractor(fmt: Literal["owl", "skos", "linkml"]) -> FrontendExtractor:
    """Return the extraction callable for the normalized frontend format."""
    if fmt == "owl":
        from scripts._pack_frontends._owl_rdfs import extract_owl_rdfs_pack_v2

        return extract_owl_rdfs_pack_v2
    if fmt == "skos":
        from scripts._pack_frontends._skos import extract_skos_pack_v2

        return extract_skos_pack_v2
    if fmt == "linkml":
        from scripts._pack_frontends._linkml import extract_linkml_pack_v2

        return extract_linkml_pack_v2
    raise ValueError(f"Unsupported ontology frontend format: {fmt!r}")


__all__ = [
    "DEFAULT_PACK_COMPILED_AT",
    "FrontendExtractor",
    "FrontendFormat",
    "classify_general_archetype",
    "compile_pack_v2",
    "detect_source_format",
    "get_frontend_extractor",
    "humanize_local_name",
    "inherit_and_classify_classes",
    "uri_local_name",
]
