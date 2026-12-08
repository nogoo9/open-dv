import katex from "katex";

export interface MathElementNode {
	readonly tag: string;
	readonly attrs?: Readonly<Record<string, string>> | undefined;
	readonly children: readonly (MathElementNode | string)[];
}

export type BlogAlertKind =
	| "NOTE"
	| "TIP"
	| "IMPORTANT"
	| "WARNING"
	| "CAUTION";

export type BlogInline =
	| { readonly kind: "text"; readonly text: string }
	| { readonly kind: "strong"; readonly children: readonly BlogInline[] }
	| { readonly kind: "em"; readonly children: readonly BlogInline[] }
	| { readonly kind: "del"; readonly children: readonly BlogInline[] }
	| { readonly kind: "code"; readonly text: string }
	| {
			readonly kind: "link";
			readonly href: string;
			readonly children: readonly BlogInline[];
	  }
	| {
			readonly kind: "math";
			readonly tex: string;
			readonly tree: MathElementNode;
	  }
	| { readonly kind: "br" };

export interface BlogListItem {
	readonly blocks: readonly BlogBlock[];
}

export interface BlogImageBlock {
	readonly kind: "image";
	readonly src: string;
	readonly alt: string;
	readonly caption?: string | undefined;
	readonly width?: number | undefined;
	readonly height?: number | undefined;
}

export interface BlogYoutubeBlock {
	readonly kind: "youtube";
	readonly ytId: string;
	readonly posterPath: string;
	readonly posterAlt: string;
	readonly title: string;
}

export type BlogBlock =
	| {
			readonly kind: "heading";
			readonly level: 1 | 2 | 3 | 4 | 5 | 6;
			readonly id: string;
			readonly text: string;
			readonly children: readonly BlogInline[];
	  }
	| { readonly kind: "paragraph"; readonly children: readonly BlogInline[] }
	| { readonly kind: "hr" }
	| {
			readonly kind: "blockquote";
			readonly alertKind?: BlogAlertKind | undefined;
			readonly blocks: readonly BlogBlock[];
	  }
	| {
			readonly kind: "list";
			readonly ordered: boolean;
			readonly start?: number | undefined;
			readonly items: readonly BlogListItem[];
	  }
	| { readonly kind: "code"; readonly language: string; readonly text: string }
	| {
			readonly kind: "table";
			readonly headers: readonly (readonly BlogInline[])[];
			readonly rows: readonly (readonly (readonly BlogInline[])[])[];
	  }
	| {
			readonly kind: "math_block";
			readonly tex: string;
			readonly tree: MathElementNode;
	  }
	| { readonly kind: "diagram"; readonly id: string }
	| { readonly kind: "mermaid"; readonly code: string }
	| BlogImageBlock
	| BlogYoutubeBlock;

const ALLOWED_MATH_TAGS = new Set([
	"math",
	"semantics",
	"mrow",
	"mi",
	"mo",
	"mn",
	"msup",
	"msub",
	"msubsup",
	"mfrac",
	"msqrt",
	"mroot",
	"mtext",
	"mspace",
	"mover",
	"munder",
	"munderover",
	"mtable",
	"mtr",
	"mtd",
	"mstyle",
	"mpadded",
	"menclose",
	"mfenced",
	"mmultiscripts",
	"mprescripts",
	"none",
]);

const ALLOWED_MATH_ATTRS = new Set([
	"display",
	"mathvariant",
	"stretchy",
	"fence",
	"separator",
	"lspace",
	"rspace",
	"width",
	"height",
	"depth",
	"columnalign",
	"rowspacing",
	"columnspacing",
	"linethickness",
	"accent",
	"accentunder",
	"movablelimits",
	"scriptlevel",
	"displaystyle",
]);

/** Convert recursive inline nodes to plain text without formatting delimiters. */
export function inlinePlainText(nodes: readonly BlogInline[]): string {
	let out = "";
	for (const n of nodes) {
		switch (n.kind) {
			case "text":
			case "code":
				out += n.text;
				break;
			case "math":
				out += n.tex;
				break;
			case "br":
				out += " ";
				break;
			case "strong":
			case "em":
			case "del":
			case "link":
				out += inlinePlainText(n.children);
				break;
		}
	}
	return out;
}

/** Generate collision-safe heading IDs matching the shared Guide compiler slug rule. */
export function slugifyHeading(
	text: string,
	counts: Map<string, number>,
): string {
	const base =
		text
			.toLowerCase()
			.replace(/[`*_~[\]()]/g, "")
			.replace(/[^a-z0-9]+/g, "-")
			.replace(/^-+|-+$/g, "") || "section";
	const seen = counts.get(base) ?? 0;
	counts.set(base, seen + 1);
	return seen === 0 ? base : `${base}-${seen + 1}`;
}

function unescapeXmlEntities(input: string): string {
	return input
		.replace(/&#x([0-9a-fA-F]+);/g, (_, hex: string) =>
			String.fromCodePoint(Number.parseInt(hex, 16)),
		)
		.replace(/&#([0-9]+);/g, (_, dec: string) =>
			String.fromCodePoint(Number.parseInt(dec, 10)),
		)
		.replaceAll("&lt;", "<")
		.replaceAll("&gt;", ">")
		.replaceAll("&quot;", '"')
		.replaceAll("&apos;", "'")
		.replaceAll("&amp;", "&");
}

function parseMathAttrs(rawAttrs: string): Record<string, string> | undefined {
	const attrs: Record<string, string> = {};
	let count = 0;
	for (const m of rawAttrs.matchAll(/([a-zA-Z][\w-]*)\s*=\s*"([^"]*)"/g)) {
		const key = m[1]?.toLowerCase() ?? "";
		const val = m[2] ?? "";
		if (ALLOWED_MATH_ATTRS.has(key)) {
			attrs[key] = unescapeXmlEntities(val);
			count++;
		}
	}
	return count > 0 ? attrs : undefined;
}

/** Parse KaTeX MathML output into a static React-safe node tree without raw HTML injection. */
export function renderTexToMathTree(
	tex: string,
	displayMode: boolean,
): MathElementNode {
	const fallback: MathElementNode = {
		tag: "math",
		attrs: displayMode ? { display: "block" } : undefined,
		children: [{ tag: "mtext", children: [tex] }],
	};
	let xml: string;
	try {
		const raw = katex.renderToString(tex, {
			output: "mathml",
			displayMode,
			throwOnError: false,
			strict: "ignore",
		});
		const match = /<math\b[\s\S]*<\/math>/i.exec(raw);
		if (!match) return fallback;
		xml = match[0].replace(/<annotation\b[\s\S]*?<\/annotation>/gi, "");
	} catch {
		return fallback;
	}

	const root: {
		tag: string;
		attrs?: Record<string, string> | undefined;
		children: (MathElementNode | string)[];
	} = { tag: "__root__", children: [] };
	const stack = [root];
	const tokenRe = /<(\/?)([a-zA-Z][\w-]*)([^>]*?)(\/?)>/g;
	let lastIdx = 0;

	for (const m of xml.matchAll(tokenRe)) {
		const idx = m.index ?? 0;
		const top = stack[stack.length - 1];
		if (!top) return fallback;
		if (idx > lastIdx) {
			const txt = unescapeXmlEntities(xml.slice(lastIdx, idx));
			if (txt) top.children.push(txt);
		}
		lastIdx = idx + m[0].length;
		const isClose = m[1] === "/";
		const tag = (m[2] ?? "").toLowerCase();
		const isSelfClose = m[4] === "/";
		if (!ALLOWED_MATH_TAGS.has(tag)) continue;

		if (isClose) {
			if (stack.length > 1 && top.tag === tag) stack.pop();
			continue;
		}
		const attrs = parseMathAttrs(m[3] ?? "");
		const node = {
			tag,
			...(attrs ? { attrs } : {}),
			children: [] as (MathElementNode | string)[],
		};
		top.children.push(node);
		if (!isSelfClose) stack.push(node);
	}

	const parsed = root.children.find(
		(c): c is MathElementNode => typeof c !== "string" && c.tag === "math",
	);
	return parsed ?? fallback;
}
