/** Pure formatting helpers for ontology grounding paths, operations, and concept links. */

export interface GroundingPathInfo {
	code: string;
	label: string;
	tone: "ok" | "sal" | "warn" | "err";
	tooltip: string;
}

const GROUNDING_PATH_META: Record<string, GroundingPathInfo> = {
	PATH_A1: {
		code: "PATH_A1",
		label: "Direct Standard Match",
		tone: "ok",
		tooltip:
			"High-confidence direct match (PATH_A1) to a pinned external standard (e.g., FIBO) or enterprise glossary term.",
	},
	PATH_A2: {
		code: "PATH_A2",
		label: "Close Standard Match (Review)",
		tone: "sal",
		tooltip:
			"Semantic or reranked close match (PATH_A2) to a reference standard or glossary term — verify before committing.",
	},
	PATH_B1: {
		code: "PATH_B1",
		label: "Empirical Source Concept",
		tone: "warn",
		tooltip:
			"Custom domain concept (PATH_B1) grounded directly in your attached source tables, glossary, or documents.",
	},
	PATH_B2: {
		code: "PATH_B2",
		label: "Low-Confidence Inference (Quarantined)",
		tone: "err",
		tooltip:
			"Unverified or conflicting inference (PATH_B2) — excluded from Accept All Grounded and requires explicit Steward review or waiver.",
	},
};

export function describeGroundingPath(
	path: string | null | undefined,
): GroundingPathInfo {
	if (path && GROUNDING_PATH_META[path]) {
		return GROUNDING_PATH_META[path];
	}
	return {
		code: path || "UNCLASSIFIED",
		label: "Unclassified Grounding",
		tone: "warn",
		tooltip:
			"No grounding path recorded on this concept; inspect source bindings and external mappings below.",
	};
}

export function formatGroundingPathLabel(
	path: string | null | undefined,
): string {
	return describeGroundingPath(path).label;
}

export function formatKeyTierLabel(keyTier: string): string {
	const labels: Record<string, string> = {
		TIER_1_GLOBAL_STANDARD: "Global Standard Key",
		TIER_1_GLOBAL_STD: "Global Standard Key",
		TIER_2_ENTERPRISE_SOR: "Enterprise System-of-Record Key",
		TIER_3_LOCAL_SCOPED: "Local Scoped Key",
		TIER_3_LOCAL_SURROGATE: "Local Surrogate Key",
	};
	return labels[keyTier] ?? keyTier;
}

export function formatLogicalType(value: unknown): string {
	if (typeof value === "string") return value || "UTF8_STRING";
	if (value && typeof value === "object") {
		const obj = value as Record<string, unknown>;
		if (obj.kind === "DECIMAL") {
			return `DECIMAL(${String(obj.precision ?? 38)},${String(obj.scale ?? 0)})`;
		}
		if (obj.kind === "ARRAY") {
			return `ARRAY<${formatLogicalType(obj.element_type)}>`;
		}
		if (obj.kind === "MAP") {
			return `MAP<${formatLogicalType(obj.key_type)}, ${formatLogicalType(obj.value_type)}>`;
		}
		return JSON.stringify(obj);
	}
	return value == null ? "UTF8_STRING" : String(value);
}

export function buildConceptNameMap(
	items: readonly { concept_uri: string; concept_name: string }[],
	extra?: Record<string, { summary: { concept_name: string } }>,
): Record<string, string> {
	const map: Record<string, string> = {};
	for (const item of items) map[item.concept_uri] = item.concept_name;
	if (extra) {
		for (const [uri, det] of Object.entries(extra)) {
			map[uri] = det.summary.concept_name;
		}
	}
	return map;
}

export function shortUriLabel(uri: unknown): string {
	if (typeof uri !== "string") return "";
	const trimmed = uri.trim();
	if (!trimmed) return "";
	const slash = trimmed.lastIndexOf("/");
	const colon = trimmed.lastIndexOf(":");
	const idx = Math.max(slash, colon);
	const tail = idx >= 0 ? trimmed.slice(idx + 1) : trimmed;
	return tail || trimmed;
}

export function formatCardinalityLabel(
	cardinality: string | null | undefined,
): string {
	const map: Record<string, string> = {
		ONE_TO_ONE: "1:1",
		ONE_TO_MANY: "1:N",
		MANY_TO_ONE: "N:1",
		MANY_TO_MANY: "M:N",
	};
	return (cardinality && map[cardinality]) || cardinality || "";
}

function truncateText(text: string, maxLen = 60): string {
	const clean = text.replace(/\s+/g, " ").trim();
	if (clean.length <= maxLen) return clean;
	return `${clean.slice(0, maxLen - 1)}…`;
}

function asObj(val: unknown): Record<string, unknown> | null {
	return val && typeof val === "object" && !Array.isArray(val)
		? (val as Record<string, unknown>)
		: null;
}

function strField(obj: Record<string, unknown>, key: string): string {
	const v = obj[key];
	return typeof v === "string" ? v.trim() : "";
}

function summarizeAttrUpdate(op: Record<string, unknown>): string {
	const name = strField(op, "attribute_name");
	const parts: string[] = [];
	if (op.logical_type != null) parts.push(formatLogicalType(op.logical_type));
	if (typeof op.is_business_key === "boolean")
		parts.push(`BK=${String(op.is_business_key)}`);
	if (typeof op.is_pii === "boolean") parts.push(`PII=${String(op.is_pii)}`);
	if (typeof op.nullable === "boolean")
		parts.push(`nullable=${String(op.nullable)}`);
	const piiCat = strField(op, "pii_category");
	if (piiCat) parts.push(`pii_category=${piiCat}`);
	const enumUri = strField(op, "enum_uri");
	if (enumUri) parts.push(`enum=${shortUriLabel(enumUri)}`);
	const stdUri = strField(op, "standard_property_uri");
	if (stdUri) parts.push(`std=${shortUriLabel(stdUri)}`);
	const hint = strField(op, "sql_type_hint");
	if (hint) parts.push(`sql=${hint}`);
	const desc = strField(op, "description");
	if (desc) parts.push(`desc="${truncateText(desc, 36)}"`);
	const detail = parts.length > 0 ? ` (${parts.join(", ")})` : "";
	return name
		? `UpdateAttributeMetadata: ${name}${detail}`
		: "UpdateAttributeMetadata";
}

function summarizeFallbackOp(
	opType: string,
	op: Record<string, unknown>,
): string {
	const skip = new Set(["op_type", "op_id", "rationale", "concept_uri"]);
	const pairs: string[] = [];
	for (const [k, v] of Object.entries(op)) {
		if (skip.has(k) || v == null || v === "") continue;
		if (
			typeof v === "string" ||
			typeof v === "number" ||
			typeof v === "boolean"
		) {
			pairs.push(`${k}=${truncateText(String(v), 32)}`);
		} else if (Array.isArray(v) && v.length > 0) {
			pairs.push(`${k}=[${v.length}]`);
		}
		if (pairs.length >= 3) break;
	}
	if (pairs.length === 0) {
		const cUri = shortUriLabel(op.concept_uri);
		return cUri ? `${opType}: ${cUri}` : opType;
	}
	return `${opType}: ${pairs.join(", ")}`;
}

export function formatOpSummary(op: Record<string, unknown>): string {
	const opType = String(op.op_type ?? "Op");
	switch (opType) {
		case "AddConcept": {
			const cname =
				strField(op, "concept_name") || shortUriLabel(op.concept_uri);
			const tier = strField(op, "key_authority_tier");
			const bkcc = strField(op, "bkcc_default");
			const meta = [
				tier ? formatKeyTierLabel(tier) : "",
				bkcc ? `BKCC: ${bkcc}` : "",
			]
				.filter(Boolean)
				.join(", ");
			return meta ? `AddConcept: ${cname} (${meta})` : `AddConcept: ${cname}`;
		}
		case "AddAttribute": {
			const attr = asObj(op.attribute);
			if (!attr) return opType;
			const flags = [
				attr.is_business_key === true ? "BK" : "",
				attr.is_pii === true ? "PII" : "",
			].filter(Boolean);
			const typeStr = formatLogicalType(attr.logical_type);
			const suffix = [typeStr, ...flags].filter(Boolean).join(", ");
			return `AddAttribute: ${strField(attr, "name")} (${suffix})`;
		}
		case "AddTableBinding": {
			const b = asObj(op.binding);
			if (!b) return opType;
			const target = strField(b, "attribute_name");
			const col = `${strField(b, "table_id")}.${strField(b, "col_name")}`;
			return target
				? `AddTableBinding: ${col} → ${target}`
				: `AddTableBinding: ${col}`;
		}
		case "RemoveTableBinding": {
			const target = strField(op, "attribute_name");
			const col = `${strField(op, "table_id")}.${strField(op, "col_name")}`;
			return target
				? `RemoveTableBinding: ${col} → ${target}`
				: `RemoveTableBinding: ${col}`;
		}
		case "AddRelationship": {
			const rel = asObj(op.relationship);
			if (!rel) return opType;
			const src = shortUriLabel(rel.source_concept_uri);
			const tgt = shortUriLabel(rel.target_concept_uri);
			const rname =
				strField(rel, "relationship_name") || strField(rel, "target_link");
			const card = formatCardinalityLabel(strField(rel, "cardinality"));
			const label = card ? `${rname} (${card})` : rname;
			if (src && tgt) return `AddRelationship: ${src} —[${label}]→ ${tgt}`;
			return label ? `AddRelationship: ${label}` : opType;
		}
		case "SetConceptKeyAuthority": {
			const tier = strField(op, "key_authority_tier");
			const bkcc = strField(op, "bkcc_default");
			const tierLabel = tier ? formatKeyTierLabel(tier) : "Unknown Tier";
			return bkcc
				? `SetConceptKeyAuthority: ${tierLabel} · BKCC: ${bkcc}`
				: `SetConceptKeyAuthority: ${tierLabel}`;
		}
		case "AddKeyAuthorityPattern": {
			const pat = asObj(op.pattern);
			if (!pat) return opType;
			const auth = strField(pat, "authority_name");
			const cols = Array.isArray(pat.column_patterns)
				? pat.column_patterns.map(String).filter(Boolean).join(", ")
				: "";
			const tier = strField(pat, "tier");
			const colPart = cols ? ` [${cols}]` : "";
			const tierPart = tier ? ` (${formatKeyTierLabel(tier)})` : "";
			return `AddKeyAuthorityPattern: ${auth}${colPart}${tierPart}`;
		}
		case "RemoveKeyAuthorityPattern":
			return `RemoveKeyAuthorityPattern: ${strField(op, "authority_name")}`;
		case "AddEnumeration": {
			const en = asObj(op.enumeration);
			if (!en) return opType;
			const name = strField(en, "enumeration_name");
			const tbl = strField(en, "target_reference_table");
			const codes = asObj(en.codes);
			const codeCount = codes ? Object.keys(codes).length : 0;
			const tgtPart = tbl ? ` → ${tbl}` : "";
			return `AddEnumeration: ${name}${tgtPart} (${codeCount} codes)`;
		}
		case "AddEnumerationCode": {
			const enLabel = shortUriLabel(op.enum_uri);
			const code = strField(op, "code");
			const desc = strField(op, "description");
			const base = enLabel ? `${enLabel} += ${code}` : code;
			return desc
				? `AddEnumerationCode: ${base} (${truncateText(desc, 36)})`
				: `AddEnumerationCode: ${base}`;
		}
		case "DeleteEnumeration":
		case "UpdateEnumerationMetadata":
			return `${opType}: ${shortUriLabel(op.enum_uri) || opType}`;
		case "RemoveEnumerationCode":
			return `RemoveEnumerationCode: ${shortUriLabel(op.enum_uri)} (${strField(op, "code")})`;
		case "AddSynonym":
		case "RemoveSynonym":
			return `${opType}: ${strField(op, "synonym")}`;
		case "AddExternalMapping": {
			const m = asObj(op.mapping);
			if (!m) return opType;
			const std = shortUriLabel(m.standard_uri);
			const meta = [
				strField(m, "mapping_type"),
				m.confidence != null ? String(m.confidence) : "",
			]
				.filter(Boolean)
				.join(", ");
			return meta
				? `AddExternalMapping: ${std} (${meta})`
				: `AddExternalMapping: ${std}`;
		}
		case "RemoveExternalMapping":
		case "RepinExternalMapping":
		case "RescoreExternalMapping": {
			const std = shortUriLabel(op.standard_uri);
			const extra = [
				strField(op, "mapping_type"),
				op.confidence != null ? String(op.confidence) : "",
			]
				.filter(Boolean)
				.join(", ");
			return extra ? `${opType}: ${std} (${extra})` : `${opType}: ${std}`;
		}
		case "SetParentConcept":
		case "ReparentConcept":
			return `${opType}: ${shortUriLabel(op.parent_concept_uri)}`;
		case "ClearParentConcept":
		case "DeleteConcept":
			return `${opType}: ${shortUriLabel(op.concept_uri)}`;
		case "RenameConcept":
			return `RenameConcept: ${strField(op, "new_concept_name")}`;
		case "SetDescription":
		case "ReviseDescription":
			return `${opType}: "${truncateText(strField(op, "description"), 60)}"`;
		case "SetConceptGovernanceTags": {
			const tags = Array.isArray(op.governance_tags)
				? op.governance_tags.map(String).filter(Boolean)
				: [];
			const constraints = asObj(op.governance_constraints);
			const summary =
				tags.length > 0
					? tags.join(", ")
					: constraints
						? Object.keys(constraints).join(", ")
						: "";
			return summary
				? `SetConceptGovernanceTags: ${summary}`
				: "SetConceptGovernanceTags";
		}
		case "UpdateAttributeMetadata":
			return summarizeAttrUpdate(op);
		case "RemoveAttribute":
			return `RemoveAttribute: ${strField(op, "attribute_name")}`;
		case "AddSourceCitation": {
			const cit = asObj(op.citation);
			return cit
				? `AddSourceCitation: ${strField(cit, "doc_id")} p.${String(cit.page_number ?? "")}`
				: opType;
		}
		case "RemoveSourceCitation":
			return `RemoveSourceCitation: ${strField(op, "doc_id")} p.${String(op.page_number ?? "")}`;
		case "AddMcpEvidence": {
			const ev = asObj(op.evidence);
			return ev
				? `AddMcpEvidence: ${strField(ev, "server_id")}/${strField(ev, "tool_name")}`
				: opType;
		}
		case "RemoveMcpEvidence":
			return `RemoveMcpEvidence: ${strField(op, "receipt_id")}`;
		case "DeleteRelationship":
		case "UpdateRelationshipMetadata":
			return `${opType}: ${shortUriLabel(op.relationship_uri)}`;
		case "ChangeDomainNamespace":
			return `ChangeDomainNamespace: ${strField(op, "domain_namespace")}`;
		default:
			return summarizeFallbackOp(opType, op);
	}
}

export function formatOpTooltip(op: Record<string, unknown>): string {
	const lines: string[] = [formatOpSummary(op)];
	const opType = String(op.op_type ?? "Op");
	if (opType === "AddRelationship") {
		const rel = asObj(op.relationship);
		if (rel) {
			const src = strField(rel, "source_concept_uri");
			const tgt = strField(rel, "target_concept_uri");
			const link = strField(rel, "target_link");
			const cols =
				Array.isArray(rel.source_col_names) && rel.source_col_names.length > 0
					? rel.source_col_names.map(String).join(", ")
					: strField(rel, "source_col_name");
			if (src && tgt) lines.push(`${src} -> ${tgt}`);
			if (link) lines.push(`Target Link: ${link}`);
			if (cols) lines.push(`Source Columns: ${cols}`);
		}
	} else if (opType === "SetConceptKeyAuthority") {
		const tier = strField(op, "key_authority_tier");
		const bkcc = strField(op, "bkcc_default");
		if (tier) lines.push(`Tier Code: ${tier}`);
		if (bkcc) lines.push(`Default BKCC: ${bkcc}`);
	} else if (opType === "AddKeyAuthorityPattern") {
		const pat = asObj(op.pattern);
		if (pat) {
			const policy = strField(pat, "bkcc_policy");
			const cols = Array.isArray(pat.column_patterns)
				? pat.column_patterns.map(String).join(", ")
				: "";
			if (cols) lines.push(`Column Patterns: ${cols}`);
			if (policy) lines.push(`BKCC Policy: ${policy}`);
		}
	}
	const rationale = strField(op, "rationale");
	if (rationale) lines.push(`Rationale: ${rationale}`);
	return lines.join("\n");
}
