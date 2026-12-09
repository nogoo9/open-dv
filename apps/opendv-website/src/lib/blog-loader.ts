import { readFileSync } from "node:fs";
import { resolve, sep } from "node:path";
import { BLOG_POSTS, type BlogPostEntry } from "../data/blog-data";
import { type BlogDocAst, compileBlogMarkdown } from "./blog-compiler";
import { validateAndMeasurePublicImage } from "./image-meta";
import { PEP440_TAG_RE, resolveOpenDvVersion } from "./version";

const SLUG_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const COMMIT_HASH_RE = /^[0-9a-f]{7,40}$/;
const PEP440_CAPTURE_RE = /^v(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$/;
const ALLOWED_REPO_DOCS = new Set([
	"docs/guide/technical-whitepaper.md",
	"docs/DV2_AGENT_REFERENCE_GUIDE.md",
	"docs/ARCHITECTURE.md",
]);

export interface CompiledBlogPost {
	readonly entry: BlogPostEntry;
	readonly ast: BlogDocAst;
	readonly urlPath: string;
	readonly sourceRepoPath: string;
}

export interface LoadBlogPostsOptions {
	readonly repoRoot?: string | undefined;
	readonly publicDir?: string | undefined;
	readonly blogDir?: string | undefined;
	readonly posts?: readonly BlogPostEntry[] | undefined;
	readonly youtubeMap?: Readonly<Record<string, string>> | undefined;
	readonly pyprojectPath?: string | undefined;
	readonly envVersion?: string | undefined;
}

export type Pep440Tuple = readonly [number, number, number, number, number];

const STAGE_RANK: Readonly<Record<string, number>> = {
	a: 0,
	b: 1,
	rc: 2,
};

/** Parse PEP-440 release/prerelease tag with ordering a < b < rc < final. */
export function parsePep440Tuple(version: string): Pep440Tuple {
	const m = PEP440_CAPTURE_RE.exec(version);
	if (!m?.[1] || !m[2] || !m[3]) {
		throw new Error(`Invalid PEP-440 version tag: "${version}".`);
	}
	const major = Number(m[1]);
	const minor = Number(m[2]);
	const patch = Number(m[3]);
	if (!m[4]) return [major, minor, patch, 3, 0];
	const rank = STAGE_RANK[m[4]];
	const num = Number(m[5] ?? "0");
	if (rank === undefined) throw new Error(`Unknown prerelease stage: ${m[4]}`);
	return [major, minor, patch, rank, num];
}

export function comparePep440(a: string, b: string): number {
	const ta = parsePep440Tuple(a);
	const tb = parsePep440Tuple(b);
	for (let i = 0; i < 5; i++) {
		const diff = (ta[i] ?? 0) - (tb[i] ?? 0);
		if (diff !== 0) return diff;
	}
	return 0;
}

function assertValidCalendarDate(dateStr: string, slug: string): void {
	if (!DATE_RE.test(dateStr)) {
		throw new Error(`Invalid publishedAt "${dateStr}" on blog post "${slug}".`);
	}
	const d = new Date(`${dateStr}T00:00:00Z`);
	if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== dateStr) {
		throw new Error(
			`Calendar date rollover/invalid date "${dateStr}" on blog post "${slug}".`,
		);
	}
}

export function validateBlogEntry(entry: BlogPostEntry): void {
	if (!SLUG_RE.test(entry.slug)) {
		throw new Error(`Invalid blog slug "${entry.slug}".`);
	}
	assertValidCalendarDate(entry.publishedAt, entry.slug);
	if (!entry.title.trim() || !entry.summary.trim() || !entry.author.trim()) {
		throw new Error(
			`Blog entry "${entry.slug}" requires non-empty title/summary/author.`,
		);
	}
	if (entry.series) {
		if (entry.series.part < 1 || entry.series.part > entry.series.total) {
			throw new Error(`Invalid series part metadata on "${entry.slug}".`);
		}
	}
	if (entry.lifecycle === "point-in-time") {
		if (!entry.openDvVersion && !entry.commitHash) {
			throw new Error(
				`point-in-time post "${entry.slug}" requires openDvVersion or commitHash.`,
			);
		}
		if (entry.openDvVersion && !PEP440_TAG_RE.test(entry.openDvVersion)) {
			throw new Error(
				`Invalid PEP-440 openDvVersion "${entry.openDvVersion}" on "${entry.slug}".`,
			);
		}
		if (entry.commitHash && !COMMIT_HASH_RE.test(entry.commitHash)) {
			throw new Error(
				`Invalid commitHash "${entry.commitHash}" on "${entry.slug}".`,
			);
		}
	} else if (entry.category === "Releases") {
		throw new Error(
			`Releases post "${entry.slug}" must use lifecycle: "point-in-time".`,
		);
	}
	if (entry.category === "Releases") {
		if (entry.lifecycle !== "point-in-time" || !entry.openDvVersion) {
			throw new Error(
				`Releases post "${entry.slug}" requires PEP-440 openDvVersion.`,
			);
		}
	}
}

/**
 * Validate, read, compile, and deterministically sort published blog posts.
 */
export function loadPublishedBlogPosts(
	opts?: LoadBlogPostsOptions,
): CompiledBlogPost[] {
	const appRoot = resolve(import.meta.dir, "../..");
	const repoRoot = resolve(opts?.repoRoot ?? resolve(appRoot, "../.."));
	const publicDir = resolve(opts?.publicDir ?? resolve(appRoot, "public"));
	const blogDir = resolve(opts?.blogDir ?? resolve(appRoot, "content", "blog"));
	const entries = opts?.posts ?? BLOG_POSTS;

	const currentVersion = resolveOpenDvVersion({
		pyprojectPath: opts?.pyprojectPath ?? resolve(repoRoot, "pyproject.toml"),
		envVersion: opts?.envVersion,
	});

	const seenSlugs = new Set<string>();
	const releaseVersions = new Set<string>();
	const compiled: CompiledBlogPost[] = [];

	for (const entry of entries) {
		validateBlogEntry(entry);
		if (seenSlugs.has(entry.slug)) {
			throw new Error(`Duplicate blog slug: "${entry.slug}".`);
		}
		seenSlugs.add(entry.slug);

		if (entry.ogImage !== undefined) {
			validateAndMeasurePublicImage(publicDir, entry.ogImage, {
				allowSvg: false,
			});
		}

		if (entry.category === "Releases" && entry.lifecycle === "point-in-time") {
			const ver = entry.openDvVersion;
			if (!ver)
				throw new Error(`Releases post "${entry.slug}" missing openDvVersion.`);
			if (releaseVersions.has(ver)) {
				throw new Error(
					`Duplicate openDvVersion "${ver}" across Releases posts.`,
				);
			}
			releaseVersions.add(ver);
			if (comparePep440(ver, currentVersion) > 0) {
				throw new Error(
					`Releases post "${entry.slug}" version ${ver} exceeds pyproject.toml version ${currentVersion}.`,
				);
			}
		}

		let sourcePath: string;
		let sourceRepoPath: string;
		if (entry.source.kind === "repo-doc") {
			const rel = entry.source.repoRelPath;
			if (!ALLOWED_REPO_DOCS.has(rel)) {
				throw new Error(`Disallowed repo-doc path: "${rel}".`);
			}
			sourcePath = resolve(repoRoot, rel);
			if (!sourcePath.startsWith(`${repoRoot}${sep}`)) {
				throw new Error(`Resolved repo-doc escapes repository root: "${rel}".`);
			}
			sourceRepoPath = rel;
		} else {
			sourcePath = resolve(blogDir, `${entry.slug}.md`);
			if (!sourcePath.startsWith(`${blogDir}${sep}`)) {
				throw new Error(
					`Resolved blog Markdown escapes content/blog/: "${entry.slug}".`,
				);
			}
			sourceRepoPath = `apps/opendv-website/content/blog/${entry.slug}.md`;
		}

		const raw = readFileSync(sourcePath, "utf-8");
		const ast = compileBlogMarkdown(raw, {
			publicDir,
			sourceKind: entry.source.kind,
			...(entry.source.kind === "repo-doc"
				? { repoRelPath: entry.source.repoRelPath }
				: {}),
			youtubeMap: opts?.youtubeMap,
		});
		compiled.push({
			entry,
			ast,
			urlPath: `/blog/${entry.slug}/`,
			sourceRepoPath,
		});
	}

	compiled.sort((a, b) => {
		const feat =
			Number(Boolean(b.entry.featured)) - Number(Boolean(a.entry.featured));
		if (feat !== 0) return feat;
		const dateCmp = b.entry.publishedAt.localeCompare(a.entry.publishedAt);
		if (dateCmp !== 0) return dateCmp;
		const partA = a.entry.series?.part ?? 999;
		const partB = b.entry.series?.part ?? 999;
		if (partA !== partB) return partA - partB;
		return a.entry.slug.localeCompare(b.entry.slug);
	});

	return compiled;
}
