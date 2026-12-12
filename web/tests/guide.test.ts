import { afterEach, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { Window } from "happy-dom";

const win = new Window({ url: "http://127.0.0.1:8420/" });
Object.assign(globalThis, {
	window: win,
	document: win.document,
	navigator: win.navigator,
	location: win.location,
	history: win.history,
	HTMLElement: win.HTMLElement,
	Element: win.Element,
	Node: win.Node,
	Event: win.Event,
});

const { createElement } = await import("react");
const { flushSync } = await import("react-dom");
const { createRoot } = await import("react-dom/client");
const { compileGuideMarkdown } = await import("../src/build-static");
const { GUIDE_TABS } = await import("../src/store/guideTabs");
const { useProjectStore } = await import("../src/store/projectStore");
const { GuidePage } = await import("../src/pages/GuidePage");

const origFetch = globalThis.fetch;
const repoRoot = resolve(import.meta.dir, "..", "..");

afterEach(() => {
	globalThis.fetch = origFetch;
	useProjectStore.setState({
		currentUrl: "/",
		pendingNav: null,
	});
	win.document.body.innerHTML = "";
});

function collectInlineText(spans: readonly { kind: string; text: string }[]) {
	return spans.filter((s) => s.kind !== "code").map((s) => s.text);
}

describe("Offline Workbench /guide?tab=glossary", () => {
	test("compiles ontology-lifecycle-glossary.md cleanly under strict local subset", () => {
		const mdPath = resolve(
			repoRoot,
			"docs",
			"guide",
			"ontology-lifecycle-glossary.md",
		);
		const ast = compileGuideMarkdown(readFileSync(mdPath, "utf-8"), {
			strictDiagrams: true,
			strictLocalAssets: true,
		});
		const h2Toc = ast.toc.filter((item) => item.level === 2);
		expect(h2Toc.length).toBe(8);
		expect(ast.blocks.some((b) => b.kind === "table")).toBe(true);

		for (const block of ast.blocks) {
			const texts: string[] = [];
			if (block.kind === "paragraph" || block.kind === "blockquote") {
				texts.push(...collectInlineText(block.spans));
			} else if (block.kind === "list") {
				for (const item of block.items) {
					texts.push(...collectInlineText(item));
				}
			} else if (block.kind === "table") {
				for (const cell of block.headers)
					texts.push(...collectInlineText(cell));
				for (const row of block.rows) {
					for (const cell of row) texts.push(...collectInlineText(cell));
				}
			}
			for (const t of texts) {
				expect(t).not.toContain("`");
				expect(t).not.toContain("**");
			}
			if (block.kind === "paragraph") {
				expect(
					block.spans
						.map((s) => s.text)
						.join("")
						.trim(),
				).not.toBe("---");
			}
		}

		expect(() =>
			compileGuideMarkdown("# T\n\nSee [blog](/blog/x/).\n", {
				strictLocalAssets: true,
			}),
		).toThrow(/Disallowed internal route link/);
		expect(() =>
			compileGuideMarkdown("# T\n\nSee [guide](/guide?tab=intro).\n", {
				strictLocalAssets: true,
			}),
		).toThrow(/Disallowed internal route link/);
	});

	test("GuidePage renders all 3 tabs and fetches /assets/guide/glossary.json", async () => {
		const mdPath = resolve(
			repoRoot,
			"docs",
			"guide",
			"ontology-lifecycle-glossary.md",
		);
		const glossaryAst = compileGuideMarkdown(readFileSync(mdPath, "utf-8"), {
			strictDiagrams: true,
			strictLocalAssets: true,
		});
		const fetchedUrls: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			fetchedUrls.push(String(input));
			return new Response(JSON.stringify(glossaryAst), {
				status: 200,
				headers: { "content-type": "application/json" },
			});
		}) as unknown as typeof fetch;

		useProjectStore.setState({ currentUrl: "/guide?tab=glossary" });
		const container = win.document.createElement("div");
		win.document.body.appendChild(container);
		const root = createRoot(container as unknown as HTMLElement);
		flushSync(() => {
			root.render(createElement(GuidePage));
		});
		for (let i = 0; i < 20; i++) {
			if (container.textContent?.includes("Lifecycle Vocabulary")) break;
			await new Promise((r) => setTimeout(r, 10));
		}

		const tabs = Array.from(container.querySelectorAll('[role="tab"]'));
		expect(tabs.map((el) => el.textContent?.trim())).toEqual(
			GUIDE_TABS.map((t) => t.label),
		);
		expect(tabs[2]?.getAttribute("aria-selected")).toBe("true");
		expect(fetchedUrls).toContain("/assets/guide/glossary.json");
		expect(container.textContent).toContain("GraphAOntology");

		flushSync(() => root.unmount());
		container.remove();
	});
});
