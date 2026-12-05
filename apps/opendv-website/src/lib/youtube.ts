import defaultIds from "../data/youtube-ids.json";

const SAFE_YT_ID_RE = /^[A-Za-z0-9_-]{11}$/;

/** Resolve validated 11-character YouTube video IDs with optional env overrides. */
export function resolveYoutubeMap(): Record<string, string> {
	const out: Record<string, string> = {};
	for (const [k, v] of Object.entries(defaultIds)) {
		if (typeof v === "string" && SAFE_YT_ID_RE.test(v)) out[k] = v;
	}
	const raw =
		typeof process !== "undefined"
			? process.env.OPENDV_TUTORIAL_YOUTUBE_IDS?.trim()
			: undefined;
	if (!raw) return out;
	try {
		const parsed = JSON.parse(raw) as Record<string, unknown>;
		for (const [k, v] of Object.entries(parsed)) {
			if (typeof v === "string" && SAFE_YT_ID_RE.test(v)) out[k] = v;
		}
	} catch {
		return out;
	}
	return out;
}
