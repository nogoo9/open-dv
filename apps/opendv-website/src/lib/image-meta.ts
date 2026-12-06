import { readFileSync, statSync } from "node:fs";
import { extname, resolve, sep } from "node:path";

const DEFAULT_MAX_RASTER_BYTES = 512 * 1024;
const DEFAULT_MAX_SVG_BYTES = 256 * 1024;
const ALLOWED_PREFIXES = ["/images/", "/screenshots/", "/video/"] as const;
const NUMERIC_DIM_RE = /^\d+(?:\.\d+)?$/;

export type PublicImageExt = ".webp" | ".png" | ".svg";

export interface ImageValidationOptions {
	readonly maxRasterBytes?: number | undefined;
	readonly maxSvgBytes?: number | undefined;
	readonly allowSvg?: boolean | undefined;
}

export interface ValidatedPublicImage {
	readonly webPath: string;
	readonly ext: PublicImageExt;
	readonly bytes: number;
	readonly width?: number | undefined;
	readonly height?: number | undefined;
}

function parseSvgDimensions(
	svgText: string,
	webPath: string,
): { readonly width: number; readonly height: number } {
	const tagMatch = /<svg\b([^>]*)>/i.exec(svgText);
	if (!tagMatch?.[1]) {
		throw new Error(`Invalid SVG image "${webPath}": missing <svg> element.`);
	}
	const attrs = tagMatch[1];
	const viewBoxMatch = /\bviewBox\s*=\s*["']([^"']+)["']/i.exec(attrs);
	if (
		!viewBoxMatch?.[1] ||
		viewBoxMatch[1].trim().split(/[\s,]+/).length !== 4
	) {
		throw new Error(
			`Invalid SVG image "${webPath}": missing 4-number viewBox.`,
		);
	}
	const widthMatch = /\bwidth\s*=\s*["']([^"']+)["']/i.exec(attrs);
	const heightMatch = /\bheight\s*=\s*["']([^"']+)["']/i.exec(attrs);
	const widthRaw = widthMatch?.[1]?.trim() ?? "";
	const heightRaw = heightMatch?.[1]?.trim() ?? "";
	if (!NUMERIC_DIM_RE.test(widthRaw) || !NUMERIC_DIM_RE.test(heightRaw)) {
		throw new Error(
			`Invalid SVG image "${webPath}": require explicit numeric width and height.`,
		);
	}
	const width = Number(widthRaw);
	const height = Number(heightRaw);
	if (
		!Number.isFinite(width) ||
		width <= 0 ||
		!Number.isFinite(height) ||
		height <= 0
	) {
		throw new Error(`Invalid SVG image "${webPath}": non-positive dimensions.`);
	}
	return { width, height };
}

/**
 * Validate a local public asset image path, root containment, size cap, and SVG dimensions.
 */
export function validateAndMeasurePublicImage(
	publicDir: string,
	webPath: string,
	opts?: ImageValidationOptions,
): ValidatedPublicImage {
	const trimmed = webPath.trim();
	if (
		!trimmed.startsWith("/") ||
		trimmed.startsWith("//") ||
		trimmed.includes("\\")
	) {
		throw new Error(`Image path must be site-root-relative: "${webPath}".`);
	}
	if (/^(?:https?:|data:|javascript:)/i.test(trimmed)) {
		throw new Error(`Remote or data image URLs are forbidden: "${webPath}".`);
	}
	const segments = trimmed.split("/");
	if (segments.some((s) => s === "." || s === "..")) {
		throw new Error(
			`Path traversal segment forbidden in image path: "${webPath}".`,
		);
	}
	if (!ALLOWED_PREFIXES.some((prefix) => trimmed.startsWith(prefix))) {
		throw new Error(
			`Image path "${webPath}" must start with /images/, /screenshots/, or /video/.`,
		);
	}

	const ext = extname(trimmed).toLowerCase();
	if (ext !== ".webp" && ext !== ".png" && ext !== ".svg") {
		throw new Error(`Unsupported image extension "${ext}" in "${webPath}".`);
	}
	if (opts?.allowSvg === false && ext === ".svg") {
		throw new Error(
			`Raster .webp or .png image required (got .svg): "${webPath}".`,
		);
	}

	const publicRoot = resolve(publicDir);
	const resolved = resolve(publicRoot, trimmed.slice(1));
	if (!resolved.startsWith(`${publicRoot}${sep}`)) {
		throw new Error(`Resolved image escapes public/ root: "${webPath}".`);
	}

	const stats = statSync(resolved);
	if (!stats.isFile() || stats.size <= 0) {
		throw new Error(`Public image file is missing or empty: "${webPath}".`);
	}

	const maxBytes =
		ext === ".svg"
			? (opts?.maxSvgBytes ?? DEFAULT_MAX_SVG_BYTES)
			: (opts?.maxRasterBytes ?? DEFAULT_MAX_RASTER_BYTES);
	if (stats.size > maxBytes) {
		throw new Error(
			`Public image "${webPath}" exceeds size ceiling (${stats.size} > ${maxBytes} bytes).`,
		);
	}

	if (ext === ".svg") {
		const svgText = readFileSync(resolved, "utf-8");
		const dims = parseSvgDimensions(svgText, trimmed);
		return {
			webPath: trimmed,
			ext,
			bytes: stats.size,
			width: dims.width,
			height: dims.height,
		};
	}

	return {
		webPath: trimmed,
		ext,
		bytes: stats.size,
	};
}
