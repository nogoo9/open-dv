import { isMap, LineCounter, parseDocument } from "yaml";
import { api } from "../api/client";
import type {
	CanonicalBusinessConcept,
	GraphAOntology,
	OntologyBundleResp,
	OntologyDelta,
	OntologyEnumeration,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export const pendingStagedCandidateIds = (
	bundle: OntologyBundleResp | null | undefined,
): string[] =>
	(bundle?.staged_candidates ?? [])
		.filter((c) => c.status !== "PROMOTED" && c.status !== "DISMISSED")
		.map((c) => c.candidate_id);

export const hasPendingStagedCandidates = (
	bundle: OntologyBundleResp | null | undefined,
): boolean => pendingStagedCandidateIds(bundle).length > 0;

const NON_CONCEPT_OP_NAMES = new Set([
	"AddRelationship",
	"DeleteRelationship",
	"AddAttribute",
	"UpdateAttributeMetadata",
	"RemoveAttribute",
	"AddEnumeration",
	"DeleteEnumeration",
	"AddEnumerationCode",
	"RemoveEnumerationCode",
	"UpdateConceptDescription",
	"AddSynonym",
	"AddTableBinding",
	"AddSourceCitation",
	"AddExternalMapping",
	"AddKeyAuthorityPattern",
	"AddMcpEvidence",
]);

export function buildEffectiveOps(
	bundle: OntologyBundleResp | null | undefined,
	baseWorking: GraphAOntology | null | undefined,
	pendingOps: readonly OntologyDelta[],
): OntologyDelta[] {
	if (!hasPendingStagedCandidates(bundle)) return [...pendingOps];
	const committed = new Set(
		(bundle?.ontology.concepts ?? []).map((c) => c.concept_uri),
	);
	const stagedOps: OntologyDelta[] = (baseWorking?.concepts ?? [])
		.filter(
			(c) =>
				!committed.has(c.concept_uri) &&
				!(
					NON_CONCEPT_OP_NAMES.has(c.concept_name) &&
					(c.attributes ?? []).length === 0 &&
					(c.table_bindings ?? []).length === 0
				),
		)
		.map((c) => ({
			op_type: "AddConcept" as const,
			concept_uri: c.concept_uri,
			concept_name: c.concept_name,
			description: c.description.startsWith("Staged (")
				? c.concept_name
				: c.description,
			parent_concept_uri: c.parent_concept_uri ?? null,
			key_authority_tier: c.key_authority_tier,
			key_authority_patterns: c.key_authority_patterns ?? [],
			bkcc_default: c.bkcc_default ?? null,
			governance_tags: (c.governance_tags ?? []).filter(
				(t) => t !== "staged:quarantined",
			),
			governance_constraints: c.governance_constraints ?? {},
			attributes: c.attributes ?? [],
			synonyms: c.synonyms ?? [],
			external_mappings: c.external_mappings ?? [],
			table_bindings: c.table_bindings ?? [],
			source_citations: c.source_citations ?? [],
			mcp_evidence: c.mcp_evidence ?? [],
			is_planned_deferral: c.is_planned_deferral ?? false,
			rationale: "Promote staged discovery candidate",
		}));
	return [...stagedOps, ...pendingOps];
}

export async function fetchEffectiveOntology(
	projectId: string,
	bundle: OntologyBundleResp,
	signal?: AbortSignal,
): Promise<{ yamlText: string; workingOntology: GraphAOntology }> {
	const hasStaged = hasPendingStagedCandidates(bundle);
	const [yamlText, workingOntology] = await Promise.all([
		api.exportOntology(projectId, "yaml", hasStaged, signal),
		hasStaged
			? api
					.exportOntology(projectId, "json", true, signal)
					.then((j) => JSON.parse(j) as GraphAOntology)
			: Promise.resolve(bundle.ontology),
	]);
	return { yamlText, workingOntology };
}

export function applyOntologyPreviewOp(
	ont: GraphAOntology,
	op: OntologyDelta,
): GraphAOntology {
	const cs = ont.concepts ?? [];
	const rs = ont.relationships ?? [];
	const es = ont.enumerations ?? [];
	const mapC = (
		uri: string,
		fn: (c: CanonicalBusinessConcept) => CanonicalBusinessConcept,
	) => ({
		...ont,
		concepts: cs.map((c) => (c.concept_uri === uri ? fn(c) : c)),
	});
	const mapE = (
		uri: string,
		fn: (e: OntologyEnumeration) => OntologyEnumeration,
	) => ({
		...ont,
		enumerations: es.map((e) => (e.enum_uri === uri ? fn(e) : e)),
	});
	switch (op.op_type) {
		case "AddConcept":
			return cs.some((c) => c.concept_uri === op.concept_uri)
				? ont
				: {
						...ont,
						concepts: [
							...cs,
							{
								concept_uri: op.concept_uri,
								concept_name: op.concept_name,
								description: op.description,
								key_authority_tier: op.key_authority_tier,
								bkcc_default: op.bkcc_default ?? null,
								parent_concept_uri: op.parent_concept_uri ?? null,
								attributes: (op.attributes ??
									[]) as CanonicalBusinessConcept["attributes"],
								synonyms: op.synonyms ?? [],
								governance_tags: op.governance_tags ?? [],
								governance_constraints: op.governance_constraints ?? {},
								key_authority_patterns: op.key_authority_patterns ?? [],
								external_mappings: (op.external_mappings ??
									[]) as CanonicalBusinessConcept["external_mappings"],
								table_bindings: op.table_bindings ?? [],
								source_citations: op.source_citations ?? [],
								mcp_evidence: op.mcp_evidence ?? [],
								is_planned_deferral: op.is_planned_deferral ?? false,
							},
						],
					};
		case "DeleteConcept":
			return {
				...ont,
				concepts: cs.filter((c) => c.concept_uri !== op.concept_uri),
				relationships: rs.filter(
					(r) =>
						r.source_concept_uri !== op.concept_uri &&
						r.target_concept_uri !== op.concept_uri,
				),
			};
		case "RenameConcept":
			return mapC(op.concept_uri, (c) => ({
				...c,
				concept_name: op.new_concept_name,
			}));
		case "SetConceptKeyAuthority":
			return mapC(op.concept_uri, (c) => ({
				...c,
				key_authority_tier: op.key_authority_tier,
				bkcc_default: op.bkcc_default ?? c.bkcc_default,
			}));
		case "AddKeyAuthorityPattern":
			return mapC(op.concept_uri, (c) => ({
				...c,
				key_authority_patterns: [
					...(c.key_authority_patterns ?? []),
					op.pattern,
				],
			}));
		case "SetDescription":
		case "ReviseDescription":
			return mapC(op.concept_uri, (c) => ({
				...c,
				description: op.description,
			}));
		case "AddAttribute":
			return mapC(op.concept_uri, (c) => ({
				...c,
				attributes: [
					...(c.attributes ?? []),
					op.attribute as NonNullable<
						CanonicalBusinessConcept["attributes"]
					>[number],
				],
			}));
		case "UpdateAttributeMetadata":
			return mapC(op.concept_uri, (c) => ({
				...c,
				attributes: (c.attributes ?? []).map((a) =>
					a.name === op.attribute_name
						? {
								...a,
								...(op.description != null
									? { description: op.description }
									: {}),
								...(op.is_business_key != null
									? { is_business_key: op.is_business_key }
									: {}),
								...(op.is_pii != null ? { is_pii: op.is_pii } : {}),
								...(op.nullable != null ? { nullable: op.nullable } : {}),
								...(op.sql_type_hint != null
									? { sql_type_hint: op.sql_type_hint }
									: {}),
							}
						: a,
				),
			}));
		case "RemoveAttribute":
			return mapC(op.concept_uri, (c) => ({
				...c,
				attributes: (c.attributes ?? []).filter(
					(a) => a.name !== op.attribute_name,
				),
			}));
		case "AddRelationship":
			return {
				...ont,
				relationships: [
					...rs.filter(
						(r) => r.relationship_uri !== op.relationship.relationship_uri,
					),
					op.relationship,
				],
			};
		case "DeleteRelationship":
			return {
				...ont,
				relationships: rs.filter(
					(r) => r.relationship_uri !== op.relationship_uri,
				),
			};
		case "AddEnumeration":
			return {
				...ont,
				enumerations: [
					...es.filter((e) => e.enum_uri !== op.enumeration.enum_uri),
					op.enumeration,
				],
			};
		case "DeleteEnumeration":
			return {
				...ont,
				enumerations: es.filter((e) => e.enum_uri !== op.enum_uri),
			};
		case "AddEnumerationCode":
			return mapE(op.enum_uri, (e) => ({
				...e,
				codes: { ...e.codes, [op.code]: op.description },
			}));
		case "RemoveEnumerationCode":
			return mapE(op.enum_uri, (e) => {
				const codes = { ...e.codes };
				delete codes[op.code];
				return { ...e, codes };
			});
		default:
			return ont;
	}
}

export const applyOntologyPreviewOps = (
	base: GraphAOntology,
	ops: readonly OntologyDelta[],
): GraphAOntology =>
	ops.reduce((acc, op) => applyOntologyPreviewOp(acc, op), base);

export interface YamlCstCheckResult {
	valid: boolean;
	error: string | null;
	line: number | null;
	col: number | null;
	preservedYaml: string;
}

export function checkYamlCstSyntax(yamlText: string): YamlCstCheckResult {
	const lineCounter = new LineCounter();
	const doc = parseDocument(yamlText, {
		keepSourceTokens: true,
		lineCounter,
		prettyErrors: true,
	});
	if (doc.errors.length > 0) {
		const first = doc.errors[0];
		const pos = first?.linePos?.[0];
		return {
			valid: false,
			error: first?.message ?? "YAML syntax error",
			line: pos?.line ?? 1,
			col: pos?.col ?? 1,
			preservedYaml: yamlText,
		};
	}
	if (yamlText.trim() && !isMap(doc.contents)) {
		return {
			valid: false,
			error: "Ontology YAML root must be a mapping object.",
			line: 1,
			col: 1,
			preservedYaml: doc.toString(),
		};
	}
	return {
		valid: true,
		error: null,
		line: null,
		col: null,
		preservedYaml: doc.toString(),
	};
}

export async function enterConflictRebaseState(projectId: string) {
	const [proj, bundle, serverYaml] = await Promise.all([
		api.getProject(projectId),
		api.getOntologyBundle(projectId),
		api.exportOntology(projectId, "yaml", false),
	]);
	useProjectStore.getState().updateOntologyState({
		conflictHeadRevisionId: proj.active_ontology_rev_id ?? "head",
		conflictServerOntology: bundle,
		conflictServerYaml: serverYaml,
	});
}
