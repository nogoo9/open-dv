import { readFileSync } from "node:fs";
import { resolve } from "node:path";

export const PEP440_TAG_RE = /^v\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$/;
const BARE_PEP440_RE = /^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$/;

export interface VersionLookupOptions {
	readonly pyprojectPath?: string | undefined;
	readonly envVersion?: string | undefined;
}

function normalizeBareVersion(raw: string, source: string): string {
	const trimmed = raw.trim();
	const bare = trimmed.startsWith("v") ? trimmed.slice(1) : trimmed;
	if (!BARE_PEP440_RE.test(bare)) {
		throw new Error(
			`Invalid Open-DV PEP-440 version "${raw}" from ${source}; expected X.Y.Z[a|b|rcN].`,
		);
	}
	return `v${bare}`;
}

/**
 * Resolve canonical `vX.Y.Z[a|b|rcN]` Open-DV version from `OPENDV_VERSION` or `pyproject.toml`.
 */
export function resolveOpenDvVersion(opts?: VersionLookupOptions): string {
	const envRaw =
		opts?.envVersion !== undefined
			? opts.envVersion
			: typeof process !== "undefined"
				? process.env.OPENDV_VERSION
				: undefined;
	if (envRaw !== undefined && envRaw.trim() !== "") {
		return normalizeBareVersion(envRaw, "OPENDV_VERSION");
	}

	const pyprojectPath =
		opts?.pyprojectPath ??
		resolve(import.meta.dir, "../../../..", "pyproject.toml");
	const rawToml = readFileSync(pyprojectPath, "utf-8");
	const parsed = Bun.TOML.parse(rawToml) as {
		readonly project?: { readonly version?: unknown } | undefined;
	};
	const projectVersion = parsed.project?.version;
	if (typeof projectVersion !== "string" || projectVersion.trim() === "") {
		throw new Error(`Missing [project].version string in ${pyprojectPath}.`);
	}
	return normalizeBareVersion(projectVersion, pyprojectPath);
}

/**
 * Resolve exact leaf CLI subcommand count from `schemas/v2/cli-spec.json`.
 */
export function resolveCliSubcommandCount(opts?: {
	readonly cliSpecPath?: string | undefined;
}): number {
	const cliSpecPath =
		opts?.cliSpecPath ??
		resolve(import.meta.dir, "../../../..", "schemas", "v2", "cli-spec.json");
	const parsed = JSON.parse(readFileSync(cliSpecPath, "utf-8")) as {
		readonly subcommands?: readonly unknown[] | undefined;
	};
	if (!Array.isArray(parsed.subcommands) || parsed.subcommands.length === 0) {
		throw new Error(`Missing subcommands array in ${cliSpecPath}.`);
	}
	return parsed.subcommands.length;
}

/**
 * Resolve distinct top-level CLI entry count from `schemas/v2/cli-spec.json`.
 */
export function resolveCliEntryCount(opts?: {
	readonly cliSpecPath?: string | undefined;
}): number {
	const cliSpecPath =
		opts?.cliSpecPath ??
		resolve(import.meta.dir, "../../../..", "schemas", "v2", "cli-spec.json");
	const parsed = JSON.parse(readFileSync(cliSpecPath, "utf-8")) as {
		readonly subcommands?:
			| readonly { readonly path?: readonly string[] | undefined }[]
			| undefined;
	};
	if (!Array.isArray(parsed.subcommands) || parsed.subcommands.length === 0) {
		throw new Error(`Missing subcommands array in ${cliSpecPath}.`);
	}
	const entries = new Set(
		parsed.subcommands
			.map((cmd) => cmd.path?.[0])
			.filter((name): name is string => Boolean(name)),
	);
	if (entries.size === 0) {
		throw new Error(`Missing top-level CLI entries in ${cliSpecPath}.`);
	}
	return entries.size;
}
