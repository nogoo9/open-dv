import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { TermHint } from "../src/components/TermHint";
import { TERM_GLOSSARY, type TermKey } from "../src/components/termGlossary";

describe("Open-DV Web Workbench TermHints", () => {
	test("every TERM_GLOSSARY entry has a concise non-empty title and hint", () => {
		const keys = Object.keys(TERM_GLOSSARY) as TermKey[];
		expect(keys.length).toBeGreaterThanOrEqual(30);
		for (const key of keys) {
			const entry = TERM_GLOSSARY[key];
			expect(entry.title.trim().length).toBeGreaterThan(2);
			expect(entry.hint.trim().length).toBeGreaterThan(15);
		}
	});

	test("TermHint renders accessible toggletip trigger and sibling hint popover", () => {
		const html = renderToStaticMarkup(
			createElement(TermHint, { term: "table_binding" }),
		);
		const lower = html.toLowerCase();
		expect(html).toContain('aria-label="Explain Table Binding"');
		expect(html).toContain('aria-expanded="false"');
		expect(lower).toContain('popovertarget="');
		expect(lower).toContain('interestfor="');
		expect(lower).toContain('popovertargetaction="show"');
		expect(html).toContain('role="tooltip"');
		expect(html).toContain('popover="hint"');
		expect(html).toContain(TERM_GLOSSARY.table_binding.hint);
	});
});
