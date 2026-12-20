import {
	CEGAR_POLICY_DEFAULTS,
	type CegarPolicy,
	type ExplainScopeResp,
	type ProblemDetails,
	type ProjectState,
} from "../api/openapi";
import { ExplainScopeToolbar } from "./ExplainScopePanel";
import { TermHint } from "./TermHint";

const POLICIES: readonly CegarPolicy[] = [
	"balanced",
	"symbolic_only",
	"fast",
	"strict",
];

export interface VaultModelHeaderProps {
	project: ProjectState;
	activeRunPolicy: CegarPolicy;
	fullRebuild: boolean;
	busy: boolean;
	isStale: boolean;
	onPolicyChange: (policy: CegarPolicy) => void;
	onOpenStrategy: () => void;
	onFullRebuildChange: (checked: boolean) => void;
	onBusyChange: (busy: boolean) => void;
	onScope: (scope: ExplainScopeResp | null) => void;
	onProblem: (problem: ProblemDetails | null) => void;
	onBuildVault: () => void;
	onContinueExport: () => void;
}

/** Stage 3 header bar with policy selector, Explain Scope controls, and build trigger (D16 split). */
export function VaultModelHeader({
	project,
	activeRunPolicy,
	fullRebuild,
	busy,
	isStale,
	onPolicyChange,
	onOpenStrategy,
	onFullRebuildChange,
	onBusyChange,
	onScope,
	onProblem,
	onBuildVault,
	onContinueExport,
}: VaultModelHeaderProps) {
	return (
		<div className="row-between" style={{ flexWrap: "wrap", gap: 10 }}>
			<div>
				<h1 className="h1-serif">Stage 3 · Vault Model &amp; Proof</h1>
				<p className="wb-sub term-label">
					<span>
						Wave:{" "}
						<span className="mono">
							{project.open_wave_id ??
								project.latest_sealed_wave_id ??
								"wave-1"}
						</span>
					</span>
					<TermHint term="wave" />
					<span>
						· Vault IR:{" "}
						<span className="mono">
							{project.active_vault_ir_rev_id ?? "Not built"}
						</span>
					</span>
					<TermHint term="vault_ir" />
				</p>
			</div>
			<div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
				<span className="term-label">
					<select
						className="select"
						style={{ maxWidth: 150 }}
						aria-label="Build Policy"
						value={activeRunPolicy}
						onChange={(e) => onPolicyChange(e.target.value as CegarPolicy)}
					>
						{POLICIES.map((pol) => (
							<option key={pol} value={pol}>
								{CEGAR_POLICY_DEFAULTS[pol].label}
							</option>
						))}
					</select>
					<TermHint term="build_policy" />
				</span>
				<button type="button" className="btn btn-sm" onClick={onOpenStrategy}>
					Modeling Strategies
				</button>
				<ExplainScopeToolbar
					projectId={project.project_id}
					waveId={project.open_wave_id ?? undefined}
					fullRebuild={fullRebuild}
					busy={busy}
					onFullRebuildChange={onFullRebuildChange}
					onBusyChange={onBusyChange}
					onScope={onScope}
					onProblem={onProblem}
				/>
				<button
					type="button"
					className="btn btn-primary btn-sm"
					disabled={busy}
					onClick={onBuildVault}
				>
					{busy ? "Building..." : isStale ? "Rebuild Vault" : "Build Vault"}
				</button>
				<button type="button" className="btn btn-sm" onClick={onContinueExport}>
					Continue to Compile &amp; Export →
				</button>
			</div>
		</div>
	);
}
