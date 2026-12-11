import type { EngineComponentCard } from "./diagram-schema";

export const ONTOLOGY_COMPONENTS_B: readonly EngineComponentCard[] = [
	{
		id: "comp-matcher",
		index: 4,
		plainName: "4. FIBO & Quote Matcher",
		modulePath: "src/opendv/grounding/ (spi.py, grounding_adapter.py)",
		layerBadge: "EVIDENCE & SCORING",
		summary:
			"Think of a cryptographic fact-checker: it scores column names against FIBO financial standards and mints verifiable receipts for quotes and matches.",
		responsibilities: [
			"Scores columns against FIBO concepts (>= 0.65 auto-bind threshold), sets Key Authority Tiers (GLOBAL vs LOCAL), and flags ties as AMBIGUOUS.",
			"Merges same-meaning aliases (sec_13f.cusip + esg.issuer_cusip -> Issuer) while preventing 0-overlap name collisions.",
			"Issues signed grounding_receipt_id tokens and checks every PDF quote verbatim against canonical page text.",
		],
		guardrail:
			"Guardrail: Agents cannot forge receipts or invent citations—only server checks mint receipt IDs and verify verbatim page text.",
		exBadge: "SCORE + RECEIPTS",
		exInLabel: "INPUT: Scout Candidates (cusip, cik, PDF p.4 Quote)",
		exInText:
			"cusip -> fibo:CUSIP?   |   13f.cik -> Filer vs Issuer?\nPDF quote: 'ENG-YYYY-NNNN when carbon_intensity > 350.0'",
		exAction: "↓ Computes confidence scores & mints receipts",
		exOutLabel: "OUTPUT: Grounded Scores & Signed Receipt IDs",
		exOutText:
			"cusip -> MATCHED (0.96 fibo:CUSIP, TIER_1 GLOBAL) [rcpt_cusip_9821]\ncik   -> AMBIGUOUS (0.61 Filer vs 0.34 Issuer -> Ask UI!)\np.4   -> VERBATIM MATCH CONFIRMED [cit-sha256]",
		outBadge: "VERIFIED PROOF",
		roleAndGuardrail:
			"Calibrates >= 0.65 semantic match confidence, assigns authority tiers, and mints server grounding receipts.",
		exampleInput: "cusip candidate vs cik ambiguous candidate",
		exampleAction: "Symbolic fast-path + reranking + verbatim span check",
		exampleOutput: "Matched receipt or Ambiguous review flag",
		passPath:
			"Hands signed receipts and ambiguity flags to Coordinator (Comp 5) so only proven claims enter the draft.",
		problemPath:
			"Any candidate below threshold without an explanation is quarantined ('Quarantined candidates require review').",
		techNote:
			"Under the hood: ground_columns (>=0.65), ground_documents, grounding_receipt_id, CITATION_SPAN_UNRESOLVED (Layers 2 & 4).",
		formalSpec: {
			summary:
				"Calibrated confidence scoring separates automatic receipts from human clarification holds.",
			ruleCodes: ["ground_columns", "ground_documents", "Alg A.9b"],
			whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
		},
	},
	{
		id: "comp-coordinator",
		index: 5,
		plainName: "5. Ontology Coordinator",
		modulePath: "src/opendv/agents/packs/ontology-first-mate/ + typed _AOps",
		layerBadge: "GRAPH COMPOSER",
		summary:
			"Think of a senior data architect writing typed change-ops (_AOps): it merges table + PDF facts and stops to ask you when keys tie.",
		responsibilities: [
			"Combines structured Concepts/Relationships with unstructured Policy rules (StewardshipEngagementCase from PDF p.4).",
			"Triggers ask_domain_clarification whenever two columns collide on name (cik) with 0% overlap so a human decides once.",
			"Emits clean typed JSON delta operations (_AOps: AddConcept, AddTableBinding, AddRelationship, AddSourceCitation).",
		],
		guardrail:
			"Guardrail: Proposes changes only via typed additive _AOps deltas paired with signed receipts and verbatim citations.",
		exBadge: "MERGE + HOLD",
		exInLabel: "INPUT: Ambiguous cik Flag + Matched cusip + PDF Rule",
		exInText:
			"cik is AMBIGUOUS (Filer vs Issuer 0% overlap)\nPDF p.4 defines StewardshipEngagementCase (ENG-YYYY-NNNN)",
		exAction: "↓ Pauses for 1 human answer, then emits _AOps",
		exOutLabel: "OUTPUT: Human Answer + Typed _AOps Delta",
		exOutText:
			"Hold Q1: 'Is 13f.cik Filer or Issuer?' -> Human: 'Filer!'\n_AOps: [\n  { op: 'AddConcept', name: 'InstitutionalFiler' },\n  { op: 'AddSourceCitation', concept: 'StewardshipCase' }\n]",
		outBadge: "READY TO SEAL",
		roleAndGuardrail:
			"Synthesizes typed OntologyDelta (_AOps) operations and raises clarification holds whenever keys collide.",
		exampleInput: "Matched candidates + cik overlap conflict",
		exampleAction: "Emits ask_domain_clarification & additive _AOps",
		exampleOutput: "Structured _AOps proposal queue",
		passPath:
			"Sends the typed _AOps delta batch to Server Commit Gate (Comp 6) for strict server validation and sealing.",
		problemPath:
			"While waiting for your answer on cik, the run checkpoints cleanly in Discovery Pause mode (HOLD_CHECKPOINTED).",
		techNote:
			"Under the hood: ontology-first-mate, ask_domain_clarification, _AOps deltas, HOLD_CHECKPOINTED (Layer 3).",
		formalSpec: {
			summary:
				"Coordinator cannot emit freeform DDL and resolves ties only via steward clarification.",
			ruleCodes: ["ontology-first-mate", "_AOps", "S6-05 Hold"],
			whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
		},
	},
	{
		id: "comp-commit-gate",
		index: 6,
		plainName: "6. Server Commit Gate",
		modulePath: "src/opendv/service/ + verifier/_v6b_ontology_ap.py",
		layerBadge: "SERVER SEAL",
		summary:
			"Think of a strict database commit hook + CI check: it re-verifies every receipt, quote hash, and modeling rule before locking Graph A.",
		responsibilities: [
			"Verifies every bound column owns a grounding_receipt_id and every quote passes unified Gate V4 (_citation_verify.py).",
			"Runs synchronous Stage-2 checks (Checks 1-5 contradictions, 100% column accountability, ONT-AP-001..005, --steward-control).",
			"Computes canonical JCS SHA-256 and hands citation-stripped _compact_ont() Graph A directly to Diagram 2 (Vault Builder).",
		],
		guardrail:
			"Guardrail: Never trusts agent prose—server code independently re-checks receipts, hashes, and ONT-AP rules before commit.",
		exBadge: "SEALED GRAPH A",
		exInLabel: "INPUT: Coordinator _AOps Batch + Signed Receipts",
		exInText:
			"4 Concepts, 2 Relationships, 1 Enum, 2 Doc Citations\nChecking: receipts + quote hashes + ONT-AP-001..005",
		exAction: "↓ Validates proofs & seals canonical JCS hash",
		exOutLabel: "OUTPUT: Verified Graph A (Immutable v1)",
		exOutText:
			"status: COMMITTED (sha256: jcs:4b91e7...)\nGraph A: InstitutionalFiler <-> SecurityHolding <-> Issuer\n         + StewardshipCase -> passed to Stage 3 Vault!",
		outBadge: "LOCKED CONTRACT",
		roleAndGuardrail:
			"Enforces optimistic base_sha256 concurrency, quote hashes, and ONT-AP checks before locking Graph A.",
		exampleInput: "Approved _AOps + expected base_sha256",
		exampleAction: "Canonicalizes JSON (JCS) and persists Graph A revision",
		exampleOutput: "Immutable GraphAOntology contract for CEGAR",
		passPath:
			"Publishes Verified Graph A as the single source of truth that locks down Diagram 2's Hubs, Links, and Satellites.",
		problemPath:
			"If a receipt is missing, a quote fails exact match (CITATION_SPAN_UNRESOLVED), or ONT-AP fails, commit rejects.",
		techNote:
			"Under the hood: GraphAOntology, sha256_jcs, ONT-AP-001..005, UNGROUNDED_CANDIDATE_QUARANTINED (Layers 1, 2 & 4).",
		formalSpec: {
			summary:
				"Commit gate guarantees Graph A is versioned, hash-addressed, and immutable downstream.",
			ruleCodes: ["sha256_jcs", "ONT-AP-001..005", "If-Match"],
			whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
		},
	},
];
