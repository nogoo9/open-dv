import fs from "node:fs";
import path from "node:path";

const WEBSITE_ROOT = path.resolve(import.meta.dirname, "..");
const DIST_DIR = path.resolve(WEBSITE_ROOT, "dist");
const RAW_BASE = (process.env.OPENDV_SITE_BASE_PATH ?? "").trim();
const BASE_PREFIX =
	RAW_BASE === "" || RAW_BASE === "/"
		? ""
		: `/${RAW_BASE.replace(/^\/+|\/+$/g, "")}`;
const ALLOWED_EXTERNAL_PREFIXES = ["http://", "https://", "mailto:", "data:"];

if (!fs.existsSync(DIST_DIR)) {
	throw new Error(`Missing built dist directory: ${DIST_DIR}`);
}

const HTML_ENTITY_MAP = {
	"&amp;": "&",
	"&lt;": "<",
	"&gt;": ">",
	"&quot;": '"',
	"&#39;": "'",
};

function decodeEntities(value) {
	return value.replace(
		/&(?:amp|lt|gt|quot|#39);/g,
		(entity) => HTML_ENTITY_MAP[entity] ?? entity,
	);
}

function safeDecodeURIComponent(value) {
	try {
		return { ok: true, value: decodeURIComponent(value) };
	} catch {
		return { ok: false, value };
	}
}

function collectHtmlFiles(dir) {
	const results = [];
	for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
		if (entry.name === "pagefind" || entry.name === "_pagefind") continue;
		const full = path.join(dir, entry.name);
		if (entry.isDirectory()) {
			results.push(...collectHtmlFiles(full));
		} else if (entry.name.endsWith(".html")) {
			results.push(full);
		}
	}
	return results;
}

const idCache = new Map();
function getHtmlIds(filePath) {
	if (idCache.has(filePath)) return idCache.get(filePath);
	const html = fs.readFileSync(filePath, "utf8");
	const ids = new Set();
	for (const m of html.matchAll(/\bid\s*=\s*(?:"([^"]+)"|'([^']+)')/g)) {
		const rawId = m[1] ?? m[2];
		if (rawId) ids.add(decodeEntities(rawId));
	}
	idCache.set(filePath, ids);
	return ids;
}

function isContainedInDist(resolvedPath) {
	return (
		resolvedPath === DIST_DIR ||
		resolvedPath.startsWith(`${DIST_DIR}${path.sep}`)
	);
}

function resolveDistTarget(urlPath) {
	const withoutQuery = urlPath.split("?")[0];
	const decoded = safeDecodeURIComponent(withoutQuery);
	if (!decoded.ok) {
		return { error: `malformed percent-encoding in path "${urlPath}"` };
	}
	let clean = decoded.value;
	if (BASE_PREFIX && clean === BASE_PREFIX) {
		clean = "/";
	} else if (BASE_PREFIX && clean.startsWith(`${BASE_PREFIX}/`)) {
		clean = clean.slice(BASE_PREFIX.length);
	}
	if (clean === "/" || clean === "") {
		const idx = path.join(DIST_DIR, "index.html");
		return fs.existsSync(idx) && fs.statSync(idx).isFile()
			? { file: idx }
			: { error: null };
	}
	const rel = clean.replace(/^\/+/, "");
	const exact = path.resolve(DIST_DIR, rel);
	if (!isContainedInDist(exact)) {
		return { error: `path traversal escapes dist/ for "${urlPath}"` };
	}
	if (fs.existsSync(exact) && fs.statSync(exact).isFile())
		return { file: exact };

	const dirIndex = path.resolve(DIST_DIR, rel, "index.html");
	if (
		isContainedInDist(dirIndex) &&
		fs.existsSync(dirIndex) &&
		fs.statSync(dirIndex).isFile()
	) {
		return { file: dirIndex };
	}

	const htmlExt = path.resolve(DIST_DIR, `${rel}.html`);
	if (
		isContainedInDist(htmlExt) &&
		fs.existsSync(htmlExt) &&
		fs.statSync(htmlExt).isFile()
	) {
		return { file: htmlExt };
	}
	return { error: null };
}

const htmlFiles = collectHtmlFiles(DIST_DIR);
const failures = [];

for (const file of htmlFiles) {
	const relSource = path.relative(DIST_DIR, file).replace(/\\/g, "/");
	const html = fs.readFileSync(file, "utf8");

	for (const m of html.matchAll(/\bhref\s*=\s*(?:"([^"]*)"|'([^']*)')/g)) {
		const rawHref = (m[1] ?? m[2] ?? "").trim();
		const href = decodeEntities(rawHref);
		if (href === "") {
			failures.push(`${relSource}: empty href attribute`);
			continue;
		}
		if (href.startsWith("//")) {
			failures.push(`${relSource}: ambiguous protocol-relative href "${href}"`);
			continue;
		}
		if (
			ALLOWED_EXTERNAL_PREFIXES.some((prefix) =>
				href.toLowerCase().startsWith(prefix),
			)
		) {
			continue;
		}
		if (href.startsWith("./") || href.startsWith("../")) {
			failures.push(`${relSource}: leaked relative href "${href}"`);
			continue;
		}
		if (href.startsWith("#")) {
			const frag = safeDecodeURIComponent(href.slice(1));
			if (!frag.ok) {
				failures.push(`${relSource}: malformed fragment encoding "${href}"`);
			} else if (frag.value && !getHtmlIds(file).has(frag.value)) {
				failures.push(`${relSource}: missing local anchor "${href}"`);
			}
			continue;
		}
		if (!href.startsWith("/")) continue;

		const [pathPart, rawFrag = ""] = href.split("#");
		const resolved = resolveDistTarget(pathPart);
		if (resolved.error) {
			failures.push(`${relSource}: ${resolved.error}`);
			continue;
		}
		if (!resolved.file) {
			failures.push(`${relSource}: broken internal link "${href}"`);
			continue;
		}
		if (rawFrag && path.extname(resolved.file) === ".html") {
			const frag = safeDecodeURIComponent(rawFrag);
			if (!frag.ok) {
				failures.push(`${relSource}: malformed fragment encoding "${href}"`);
			} else if (frag.value && !getHtmlIds(resolved.file).has(frag.value)) {
				failures.push(
					`${relSource}: broken fragment "${href}" (target ${path.relative(DIST_DIR, resolved.file).replace(/\\/g, "/")})`,
				);
			}
		}
	}
}

if (failures.length > 0) {
	console.error(
		`verify-dist-links found ${failures.length} issue(s):\n${failures
			.slice(0, 60)
			.map((f) => `  - ${f}`)
			.join("\n")}`,
	);
	process.exit(1);
}
console.log(
	`verify-dist-links OK: checked ${htmlFiles.length} HTML files (base="${BASE_PREFIX || "/"}")`,
);
