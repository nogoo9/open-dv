import type { QuickStartModeTab } from "./diagram-schema";
import type { LocalGuaranteeCard } from "./types";

export const QUICKSTART_MODES: readonly QuickStartModeTab[] = [
	{
		id: "workbench",
		label: "Web Workbench :8420",
		summary:
			"Install open-dv-py from PyPI or run from source, inspect tables and PDFs locally, answer holds, and run DuckDB proofs.",
		commands: [
			"uv tool install open-dv-py && opendv --json doctor",
			"uv run opendv secrets set GEMINI_API_KEY --prompt",
			"uv run opendv serve --host 127.0.0.1 --port 8420",
		],
	},
	{
		id: "cli",
		label: "CLI Project & .opendv.zip",
		summary:
			"Script reproducible projects, switch domain modes, verify gates in CI, and export portable ZIP bundles.",
		commands: [
			"uv run opendv project init --project am_demo --namespace am_custody --domain-mode fibo",
			"uv run opendv --json vault verify --project am_demo",
			"uv run opendv --json score evaluate --project am_demo",
			"uv run opendv project export --project am_demo --out am_demo.opendv.zip",
		],
	},
	{
		id: "mcp",
		label: "MCP & Stateless CI",
		summary:
			"Run stateless Lock-In audits, parse documents locally, or expose scoped project state to agy, Claude, and Gemini agents via stdio MCP.",
		commands: [
			"uv run opendv mcp serve --profile analysis",
			"uv run opendv --json constraints analyze --project am_demo",
			"uv run opendv --json parse inspect data/public_am/am_custody_and_voting_guide.pdf",
		],
	},
	{
		id: "skills",
		label: "Standalone Skills",
		summary:
			"Export all 8 bundled skills — led by the guided opendv-copilot front door — into Claude Code, Antigravity, or Cursor with zero project DB required.",
		commands: [
			"opendv skills list",
			"opendv skills export --target claude",
			"opendv skills export --target agents",
		],
		starterPrompts: [
			"Help me get started with open-dv — walk me through the demo project step by step.",
			"Model the CSVs in ./data into a Data Vault and highlight any hard-to-undo decisions.",
			"Audit my existing Data Vault project and show the top risks to fix first.",
		],
	},
];

export const LOCAL_GUARANTEES: readonly LocalGuaranteeCard[] = [
	{
		id: "keyring",
		title: "OS Keyring Secret Isolation",
		detail:
			"API keys stay in KeyringSecretStore (Windows Credential Locker / macOS Keychain / SecretService), never SQLite or client bundles.",
	},
	{
		id: "harnesses",
		title: "Model-Agnostic Harnesses + CegarPolicy",
		detail:
			"Switch freely across agy, claude-cli, claude, and gemini harnesses while deterministic verification enforces identical quality gates.",
	},
	{
		id: "loopback",
		title: "Fail-Closed Loopback Security",
		detail:
			"opendv serve binds strictly to 127.0.0.1:8420 by default and exits 40 on unauthenticated non-loopback binds.",
	},
];
