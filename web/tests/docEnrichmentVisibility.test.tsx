import { afterEach, describe, expect, test } from "bun:test";
import { Window } from "happy-dom";

const win = new Window({ url: "http://127.0.0.1:8420/" });
Object.assign(globalThis, {
	window: win,
	document: win.document,
	navigator: win.navigator,
	location: win.location,
	HTMLElement: win.HTMLElement,
	HTMLButtonElement: win.HTMLButtonElement,
	Element: win.Element,
	Node: win.Node,
	Event: win.Event,
	MouseEvent: win.MouseEvent,
});

const React = await import("react");
const { createElement } = React;
const { flushSync } = await import("react-dom");
const { createRoot } = await import("react-dom/client");
const { DocumentScanSummaryCard } = await import(
	"../src/components/DocumentScanSummaryCard"
);
const { ContradictionCards } = await import(
	"../src/components/ContradictionCards"
);
const { formatReviewFlagLabel } = await import(
	"../src/components/ontologyQueueHelpers"
);
const { isDiscoveryProgressPayload, reduceDiscoveryProgress } = await import(
	"../src/store/visibilitySelectors"
);

const roots: Array<{ unmount: () => void; el: HTMLElement }> = [];

function renderEl(el: React.ReactElement): HTMLElement {
	const host = win.document.createElement("div");
	win.document.body.appendChild(host);
	const domHost = host as unknown as HTMLElement;
	const root = createRoot(domHost);
	flushSync(() => root.render(el));
	roots.push({ unmount: () => root.unmount(), el: domHost });
	return domHost;
}

afterEach(() => {
	while (roots.length > 0) {
		const item = roots.pop();
		if (item) {
			flushSync(() => item.unmount());
			item.el.remove();
		}
	}
});

describe("Phase 2 doc enrichment UI & selectors", () => {
	test("recognizes document_scan and phase_b_doc_enrichment with metrics", () => {
		const p1 = {
			phase: "document_scan" as const,
			stage: "Scanning 2 docs",
			item_kind: "document" as const,
			item_label: "2 docs",
			completed: 1,
			total: 2,
			extracted_terms_count: 0,
			staged_concepts_count: 0,
			recent_items: ["Scanned clinic_visit_hdr"],
			turns_used: 1,
			tokens_used: 180,
			refresh_explorer: false,
		};
		expect(isDiscoveryProgressPayload(p1)).toBe(true);
		const s1 = reduceDiscoveryProgress(null, "run-1", p1);
		expect(s1.activePhase).toBe("document_scan");
		expect(s1.enrichmentRetrievalMetrics).toBeNull();

		const p2 = {
			...p1,
			phase: "phase_b_doc_enrichment" as const,
			enrichment_retrieval_metrics: {
				blocks_stripped_boilerplate: 4,
				blocks_shrunk_pii: 1,
			},
		};
		expect(isDiscoveryProgressPayload(p2)).toBe(true);
		const s2 = reduceDiscoveryProgress(s1, "run-1", p2);
		expect(s2.activePhase).toBe("phase_b_doc_enrichment");
		expect(s2.enrichmentRetrievalMetrics?.blocks_stripped_boilerplate).toBe(4);
	});

	test("maps PROSE_SCHEMA_CONTRADICTION to plain label", () => {
		expect(formatReviewFlagLabel("PROSE_SCHEMA_CONTRADICTION")).toBe(
			"Prose / Schema Contradiction",
		);
	});

	test("renders expandable DocumentScanSummaryCard", () => {
		const host = renderEl(
			createElement(DocumentScanSummaryCard, {
				summary: {
					decoded_guesses: [
						{
							table_id: "clinic_visit_hdr",
							plain_english_meaning: "Clinic intake visit header.",
							query_terms: ["triage_lvl", "pat_id"],
							cross_cutting_topics: ["Intake Policy"],
							confidence: 0.9,
						},
					],
					table_doc_groups: { cluster_001: ["blk-1", "blk-2"] },
					global_policy_sections: ["doc-clinic:sec-1"],
					gating_counts: { ontology_resolved: 0, llm_decode: 1 },
				},
			}),
		);
		expect(host.textContent).toContain("Document & Table Scan");
		expect(host.textContent).toContain("1 decoded tables");
		const btn = host.querySelector("button") as HTMLButtonElement | null;
		expect(btn?.getAttribute("aria-expanded")).toBe("false");
		flushSync(() => btn?.click());
		expect(btn?.getAttribute("aria-expanded")).toBe("true");
		expect(host.textContent).toContain("Clinic intake visit header.");
		expect(host.textContent).toContain("doc-clinic:sec-1");
	});

	test("renders ContradictionCards and triggers citation callback", () => {
		let pickedDoc = "";
		const host = renderEl(
			createElement(ContradictionCards, {
				contradictions: [
					{
						op_index: 0,
						check_id: "ENUM_DOMAIN_MISMATCH",
						disposition: "STAGED_HIGH_STRUCTURAL",
						table_id: "orders",
						column_name: "status",
						schema_fact: "observed_enum_values=['OPEN','CLOSED','PENDING']",
						prose_claim: "Status is OPEN or CLOSED.",
						citation: {
							doc_id: "doc-ord",
							page_number: 2,
							verbatim_quote: "Status is OPEN or CLOSED.",
							occurrence: 1,
						},
					},
				],
				onSelectCitation: (cit) => {
					pickedDoc = cit.doc_id;
				},
			}),
		);
		expect(host.textContent).toContain("Prose / Schema Contradiction");
		expect(host.textContent).toContain("orders.status");
		const citeBtn = host.querySelector("button");
		expect(citeBtn?.textContent).toContain("doc-ord p.2");
		flushSync(() => citeBtn?.click());
		expect(pickedDoc).toBe("doc-ord");
	});
});
