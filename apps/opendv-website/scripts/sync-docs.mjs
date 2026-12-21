import fs from "node:fs";
import path from "node:path";

const WEBSITE_ROOT = path.resolve(import.meta.dirname, "..");
const REPO_ROOT = path.resolve(WEBSITE_ROOT, "../..");
const GITHUB_REPO = "https://github.com/nogoo9/open-dv";
const RAW_BASE = (process.env.OPENDV_SITE_BASE_PATH ?? "").trim();
const BASE_PREFIX =
	RAW_BASE === "" || RAW_BASE === "/"
		? ""
		: `/${RAW_BASE.replace(/^\/+|\/+$/g, "")}`;

const FAVICON_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none">
  <rect x="1" y="1" width="30" height="30" rx="8" fill="#faf9f5" stroke="#e6dfd8" stroke-width="1.5"/>
  <g transform="translate(4 4)" fill="#141413">
    <ellipse cx="4.8" cy="10.4" rx="2.05" ry="2.75" transform="rotate(-24 4.8 10.4)"/>
    <ellipse cx="9.3" cy="6.4" rx="2.15" ry="2.95" transform="rotate(-10 9.3 6.4)"/>
    <ellipse cx="14.7" cy="6.4" rx="2.15" ry="2.95" transform="rotate(10 14.7 6.4)"/>
    <ellipse cx="19.2" cy="10.4" rx="2.05" ry="2.75" transform="rotate(24 19.2 10.4)"/>
    <path d="M12 11.2c-2.65 0-4.95 1.95-5.75 4.45-.58 1.8.65 3.65 2.55 3.65 1.15 0 2.08-.45 3.2-.45s2.05.45 3.2.45c1.9 0 3.13-1.85 2.55-3.65-.8-2.5-3.1-4.45-5.75-4.45Z"/>
  </g>
</svg>
`;

function normalizeLf(text) {
	return text
		.replace(/^\uFEFF/, "")
		.replace(/\r\n/g, "\n")
		.replace(/\r/g, "\n");
}

function readRepoVersion() {
	const pyprojectPath = path.join(REPO_ROOT, "pyproject.toml");
	const raw = normalizeLf(fs.readFileSync(pyprojectPath, "utf8"));
	const sections = raw.split(/\n(?=\[)/);
	const projectSection = sections.find((s) =>
		/^\[project\]\s*(?:\n|$)/.test(s),
	);
	const m = projectSection?.match(/^version\s*=\s*"([^"]+)"/m);
	if (!m) {
		throw new Error(`Could not find [project].version in ${pyprojectPath}`);
	}
	return m[1];
}

const COMPONENTS = [
	["project", "Project Store"],
	["grounding", "Grounding"],
	["parsing", "Parsing"],
	["modeling", "Modeling"],
	["constraints", "Constraints"],
	["scoring", "Scoring"],
	["conformance", "Conformance"],
];

const SYNC_TARGETS = [
	{
		src: "docs/guide/introduction.md",
		dest: "guides/introduction.md",
		title: "Introduction",
		description:
			"Introduction to Open-DV V2: neuro-symbolic Data Vault 2.0 modeling, 4-Stage Workbench, and verification guarantees.",
	},
	{
		src: "docs/guide/ontology-lifecycle-glossary.md",
		dest: "guides/ontology-lifecycle-glossary.md",
		title: "Ontology Lifecycle & Glossary",
		description:
			"Graph A ontology lifecycle, glossary bootstrapping, grounded enrichment, and steward review gates.",
	},
	{
		src: "docs/guide/technical-whitepaper.md",
		dest: "guides/technical-whitepaper.md",
		title: "Technical Whitepaper",
		description:
			"Architectural specification of Three-Graph Separation, 5-Layer DAG, BKCC, 3-Loop CEGAR, Day-2 evolution, and 11 targets.",
	},
	{
		src: "docs/32-v2-user-experience-and-scenario-guide.md",
		dest: "guides/workbench-ux.md",
		title: "4-Stage Workbench UX & Scenarios",
		description:
			"4-Stage Workbench UX guide, split SQLite stores, and 20-scenario playbook.",
	},
	{
		src: "docs/29-discovery-grounding-and-evolution-scenarios.md",
		dest: "guides/discovery-and-evolution.md",
		title: "Discovery, Grounding & Evolution",
		description:
			"Discovery, FIBO Path A/B grounding, BKCC, and multi-wave evolution scenarios (SCEN-01..09).",
	},
	{
		src: "docs/30-enterprise-dv2-modeling-and-loop-engineering.md",
		dest: "guides/enterprise-modeling.md",
		title: "Enterprise DV 2.0 & CEGAR Loops",
		description:
			"TRAP-01..12 benchmarks, 3-Loop CEGAR, Horizon Critic V8, and portable .opendv.zip archives.",
	},
	...COMPONENTS.flatMap(([id, label]) => [
		{
			src: `docs/components/${id}/README.md`,
			dest: `components/${id}/index.md`,
			title: `${label} Overview`,
			description: `Component architecture and scope for ${label} (opendv.${id}).`,
		},
		{
			src: `docs/components/${id}/user-guide.md`,
			dest: `components/${id}/user-guide.md`,
			title: `${label} User Guide`,
			description: `End-user CLI, API, and workflow guide for ${label}.`,
		},
	]),
	{
		src: "docs/16-cli-reference.md",
		dest: "reference/cli.md",
		title: "CLI & MCP Reference",
		description:
			"Auto-generated reference for the unified opendv CLI and stdio MCP server.",
	},
	{
		src: "docs/DV2_AGENT_REFERENCE_GUIDE.md",
		dest: "reference/dv2-agent-guide.md",
		title: "DV 2.0 Agent Reference Guide",
		description:
			"Canonical Data Vault 2.0 invariants, patterns, and anti-patterns reference for modeling agents.",
	},
	{
		src: "docs/ARCHITECTURE.md",
		dest: "architecture/overview.md",
		title: "Architecture Overview",
		description:
			"Open-DV V2 5-layer DAG architecture, system snapshot, and contract boundaries.",
	},
	{
		src: "CHANGELOG.md",
		dest: "architecture/changelog.md",
		title: "Product Changelog",
		description:
			"Release notes for open-dv-py (src/opendv, web, schemas/v2, packaging).",
	},
	{
		src: "docs/ENGINEERING_CHANGELOG.md",
		dest: "architecture/engineering-changelog.md",
		title: "Engineering Changelog",
		description:
			"Non-product engineering milestones (website, tests, docs, CI, and agent rules).",
	},
];

const INTERNAL_MAP = Object.fromEntries(
	SYNC_TARGETS.map((t) => {
		const slug = t.dest.replace(/\.md$/, "").replace(/\/index$/, "");
		return [t.src, `${BASE_PREFIX}/${slug}/`];
	}),
);

const ALERT_TO_ASIDE = {
	NOTE: "note",
	TIP: "tip",
	IMPORTANT: "note",
	WARNING: "caution",
	CAUTION: "danger",
};

const ANCHOR_REMAP = {
	"#6-querying-excluded-mas_-and-sat_pii-satellites":
		"#6-querying-excluded-mas_--sat__pii-satellites",
	"#13-platform-mvp-monorepo-agnostic-agent-harness-decoupled-ui-workbench--worker-implementation-plan-docs08docs11":
		"#13-platform-mvp-monorepo-agnostic-agent-harness--worker-implementation-plan-docs08docs11",
};

function rewriteLineLinks(line, srcDirRelative) {
	const tokenRegex =
		/(`+)([^\r\n]*?)\1|(!?)\[((?:[^[\]`]|`[^`]*`)+)\]\(([^)\s]+)(\s+"[^"]*")?\)/g;

	return line.replace(
		tokenRegex,
		(full, codeTicks, _codeBody, bang, label, target, titlePart = "") => {
			if (codeTicks !== undefined) return full;
			if (!bang && ANCHOR_REMAP[target]) {
				return `[${label}](${ANCHOR_REMAP[target]}${titlePart})`;
			}
			if (
				target.startsWith("http://") ||
				target.startsWith("https://") ||
				target.startsWith("mailto:") ||
				target.startsWith("tel:") ||
				target.startsWith("#") ||
				target.startsWith("/")
			) {
				return full;
			}
			const hashIdx = target.indexOf("#");
			const relPath = hashIdx === -1 ? target : target.slice(0, hashIdx);
			const hash = hashIdx === -1 ? "" : target.slice(hashIdx + 1);
			const baseDir = srcDirRelative.replace(/\\/g, "/");
			const joined = path.posix.normalize(
				baseDir ? `${baseDir}/${relPath}` : relPath,
			);
			if (joined === ".." || joined.startsWith("../")) return full;
			const hashSuffix = hash ? `#${hash}` : "";

			if (!bang && INTERNAL_MAP[joined]) {
				return `[${label}](${INTERNAL_MAP[joined]}${hashSuffix}${titlePart})`;
			}
			const kind = bang ? "raw" : relPath.endsWith("/") ? "tree" : "blob";
			return `${bang}[${label}](${GITHUB_REPO}/${kind}/main/${joined}${hashSuffix}${titlePart})`;
		},
	);
}

function convertMarkdownForStarlight(markdown, srcDirRelative) {
	const lines = markdown.split("\n");
	const out = [];
	let inFence = false;
	let fenceChar = "";
	let fenceLen = 0;
	let skippedH1 = false;
	let inAside = false;

	for (const line of lines) {
		const fenceMatch = line.match(/^\s*(`{3,}|~{3,})/);
		if (fenceMatch) {
			const marker = fenceMatch[1];
			if (!inFence) {
				inFence = true;
				fenceChar = marker[0];
				fenceLen = marker.length;
			} else if (
				line.trim().startsWith(fenceChar.repeat(fenceLen)) &&
				line.trim().replaceAll(fenceChar, "") === ""
			) {
				inFence = false;
				fenceChar = "";
				fenceLen = 0;
			}
			out.push(line);
			continue;
		}
		if (inFence) {
			out.push(line);
			continue;
		}
		if (!skippedH1 && /^#\s+/.test(line)) {
			skippedH1 = true;
			continue;
		}
		const alertMatch = line.match(
			/^>\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/,
		);
		if (alertMatch) {
			if (inAside) out.push(":::");
			const kind = ALERT_TO_ASIDE[alertMatch[1]] ?? "note";
			const rest = alertMatch[2].trim();
			out.push(`:::${kind}`);
			if (rest) out.push(rewriteLineLinks(rest, srcDirRelative));
			inAside = true;
			continue;
		}
		if (inAside) {
			if (/^>\s?/.test(line)) {
				out.push(rewriteLineLinks(line.replace(/^>\s?/, ""), srcDirRelative));
				continue;
			}
			out.push(":::");
			inAside = false;
		}
		out.push(rewriteLineLinks(line, srcDirRelative));
	}
	if (inAside) out.push(":::");
	return out.join("\n").trimStart();
}

function cleanMarkdownInline(text) {
	return text
		.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
		.replace(/`([^`]+)`/g, "$1")
		.replace(/\*\*([^*]+)\*\*/g, "$1")
		.replace(/\*([^*]+)\*/g, "$1")
		.replace(/\s+/g, " ")
		.trim();
}

function truncateAtWord(text, maxLen = 130) {
	if (text.length <= maxLen) return text;
	const slice = text.slice(0, maxLen - 1);
	const lastSpace = slice.lastIndexOf(" ");
	const trimmed = (
		lastSpace > maxLen * 0.6 ? slice.slice(0, lastSpace) : slice
	).replace(/[\s.,;:—-]+$/, "");
	return `${trimmed}…`;
}

function syncReleaseHighlights(repoVersion) {
	const changelogPath = path.join(REPO_ROOT, "CHANGELOG.md");
	const lines = normalizeLf(fs.readFileSync(changelogPath, "utf8")).split("\n");
	const releaseHeadingRe =
		/^## \[(\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.-]+)?)\]\s*-\s*(\d{4}-\d{2}-\d{2})\s*$/;
	const unreleasedRe = /^## \[Unreleased\]/i;
	const sectionRe = /^###\s+(.+?)\s*$/;
	const releases = [];
	let current = null;
	let currentSection = "";

	for (const line of lines) {
		const rm = line.match(releaseHeadingRe);
		if (rm) {
			if (current) releases.push(current);
			const version = rm[1];
			const date = rm[2];
			const slug = `${version.toLowerCase().replace(/[^a-z0-9-]/g, "")}---${date}`;
			current = {
				version,
				date,
				slug,
				changelogHref: `${BASE_PREFIX}/architecture/changelog/#${slug}`,
				releaseUrl: `${GITHUB_REPO}/releases/tag/v${version}`,
				sections: [],
				bullets: [],
			};
			currentSection = "";
			continue;
		}
		if (unreleasedRe.test(line)) {
			if (current) releases.push(current);
			current = null;
			currentSection = "";
			continue;
		}
		if (!current) continue;
		const sm = line.match(sectionRe);
		if (sm) {
			currentSection = sm[1].trim();
			if (!current.sections.includes(currentSection)) {
				current.sections.push(currentSection);
			}
			continue;
		}
		if (line.startsWith("- ")) {
			const text = line.slice(2).trim();
			const boldMatch = text.match(/^\*\*([^*]+)\*\*\s*(?::|—|--|-)?\s*(.*)$/);
			current.bullets.push(
				boldMatch
					? {
							section: currentSection || "Changes",
							title: cleanMarkdownInline(boldMatch[1]).replace(/[:\s]+$/, ""),
							summary: truncateAtWord(cleanMarkdownInline(boldMatch[2]), 130),
						}
					: {
							section: currentSection || "Changes",
							title: "",
							summary: truncateAtWord(cleanMarkdownInline(text), 130),
						},
			);
		}
	}
	if (current) releases.push(current);

	const outPath = path.join(WEBSITE_ROOT, "src", "data", "releases.json");
	fs.mkdirSync(path.dirname(outPath), { recursive: true });
	const payload = {
		latestVersion: repoVersion,
		releases: releases.slice(0, 3).map((r) => ({
			version: r.version,
			date: r.date,
			slug: r.slug,
			changelogHref: r.changelogHref,
			releaseUrl: r.releaseUrl,
			sections: r.sections,
			highlights: r.bullets.slice(0, 4),
		})),
	};
	fs.writeFileSync(outPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
}

function escapeYaml(str) {
	return `"${str.replaceAll("\\", "\\\\").replaceAll('"', '\\"')}"`;
}

const repoVersion = readRepoVersion();
const docsOutRoot = path.join(WEBSITE_ROOT, "src", "content", "docs");
fs.rmSync(docsOutRoot, { recursive: true, force: true });

for (const target of SYNC_TARGETS) {
	const srcPath = path.join(REPO_ROOT, target.src);
	if (!fs.existsSync(srcPath)) {
		throw new Error(`Missing sync source doc: ${srcPath}`);
	}
	const raw = normalizeLf(fs.readFileSync(srcPath, "utf8"));
	const srcDirRel = path.posix.dirname(target.src.replace(/\\/g, "/"));
	const body = convertMarkdownForStarlight(
		raw,
		srcDirRel === "." ? "" : srcDirRel,
	);
	const editUrl = `${GITHUB_REPO}/blob/main/${target.src}`;
	const frontmatter = [
		"---",
		`title: ${escapeYaml(target.title)}`,
		`description: ${escapeYaml(target.description)}`,
		`editUrl: ${escapeYaml(editUrl)}`,
		"---",
		"",
	].join("\n");
	const destPath = path.join(docsOutRoot, target.dest);
	fs.mkdirSync(path.dirname(destPath), { recursive: true });
	fs.writeFileSync(destPath, `${frontmatter}\n${body}\n`, "utf8");
}

const publicDir = path.join(WEBSITE_ROOT, "public");
fs.mkdirSync(publicDir, { recursive: true });
fs.writeFileSync(path.join(publicDir, "favicon.svg"), FAVICON_SVG, "utf8");
fs.writeFileSync(path.join(publicDir, ".nojekyll"), "", "utf8");

const mermaidSrc = path.join(
	WEBSITE_ROOT,
	"node_modules",
	"mermaid",
	"dist",
	"mermaid.min.js",
);
if (fs.existsSync(mermaidSrc)) {
	const assetsOut = path.join(publicDir, "assets");
	fs.mkdirSync(assetsOut, { recursive: true });
	fs.copyFileSync(mermaidSrc, path.join(assetsOut, "mermaid.min.js"));
}

syncReleaseHighlights(repoVersion);
console.log(
	`Synced ${SYNC_TARGETS.length} docs + releases.json (v${repoVersion}, base="${BASE_PREFIX || "/"}")`,
);
