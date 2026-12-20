import {
	type EstateTestsResp,
	type MigrationApplyResp,
	type ProblemDetails,
	STATIC_11_TARGETS,
	type TargetManifest,
} from "../api/openapi";
import { EstateTestsControls } from "./EstateTestsControls";
import { TargetDdlPanel } from "./TargetDdlPanel";
import { TermHint } from "./TermHint";

export type CompileTargetId = (typeof STATIC_11_TARGETS)[number]["target_id"];

export interface CompileTargetDetailCardProps {
	projectId: string;
	targetId: CompileTargetId;
	manifests: TargetManifest[];
	defects: Record<string, { target_id: string }>;
	locked: boolean;
	busy: boolean;
	migration: MigrationApplyResp | null;
	includeEstate: boolean;
	executeEstate: boolean;
	estateRes: EstateTestsResp | null;
	estateErr: ProblemDetails | null;
	onSelectTarget: (targetId: CompileTargetId) => void;
	onCompile: (targetId: string) => void;
	onMigrate: (regen: boolean) => void;
	onIncludeEstateChange: (checked: boolean) => void;
	onExecuteEstateChange: (checked: boolean) => void;
	onRunEstateTests: () => void;
}

/** 11-target selector grid, estate-tests controls, and scoped DDL viewer (D16 split). */
export function CompileTargetDetailCard({
	projectId,
	targetId,
	manifests,
	defects,
	locked,
	busy,
	migration,
	includeEstate,
	executeEstate,
	estateRes,
	estateErr,
	onSelectTarget,
	onCompile,
	onMigrate,
	onIncludeEstateChange,
	onExecuteEstateChange,
	onRunEstateTests,
}: CompileTargetDetailCardProps) {
	const manMap = new Map(manifests.map((m) => [m.target_id, m]));
	const selMeta =
		STATIC_11_TARGETS.find((t) => t.target_id === targetId) ??
		STATIC_11_TARGETS[0];
	const selMetaLabel = selMeta?.display_name ?? targetId;
	const selMetaId = selMeta?.target_id ?? targetId;
	const selMan = manMap.get(targetId) ?? null;

	return (
		<div className="card stack-sm">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<h2 className="h2-serif term-label">
					11 Storage &amp; Format Targets (
					{manifests.filter((m) => m.last_compiled_wave != null).length}/11
					compiled)
					<TermHint term="verification_tier" />
				</h2>
				<div className="row">
					<button
						type="button"
						className="btn btn-secondary"
						disabled={locked}
						onClick={() => onCompile(targetId)}
					>
						Compile Selected ({selMetaId})
					</button>
					<button
						type="button"
						className="btn btn-primary"
						disabled={locked}
						onClick={() => onCompile("all")}
					>
						Compile All 11 Targets
					</button>
				</div>
			</div>

			<div
				style={{
					display: "grid",
					gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))",
					gap: 8,
				}}
			>
				{STATIC_11_TARGETS.map((t) => {
					const m = manMap.get(t.target_id);
					const active = targetId === t.target_id;
					const bad = Boolean(defects[t.target_id]);
					return (
						<button
							key={t.target_id}
							type="button"
							className={
								active ? "card-selected stack-xs" : "card-subtle stack-xs"
							}
							style={{
								textAlign: "left",
								cursor: "pointer",
								borderColor: active
									? "var(--color-accent)"
									: bad
										? "var(--color-danger)"
										: undefined,
							}}
							onClick={() => onSelectTarget(t.target_id)}
						>
							<div className="row-between">
								<strong className="text-sm">{t.display_name}</strong>
								<span
									role="note"
									className="pill mono"
									title={t.verification_tier}
									aria-label={t.verification_tier}
								>
									{t.verification_tier === "RUNTIME_VERIFIED"
										? "RUNTIME"
										: "CONTRACT"}
								</span>
							</div>
							<span className="mono text-xs text-muted">
								{bad
									? "Defect"
									: m?.last_compiled_wave
										? `wave ${m.last_compiled_wave}`
										: "Pending"}
							</span>
						</button>
					);
				})}
			</div>

			<div className="card-subtle stack-sm">
				<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
					<div>
						<strong className="h2-serif">{selMetaLabel}</strong>{" "}
						<span className="pill mono">{selMetaId}</span>
					</div>
					<div className="row">
						<div className="term-label">
							<button
								type="button"
								className="btn btn-secondary"
								disabled={locked || !selMeta?.supports_migrate}
								onClick={() => onMigrate(false)}
							>
								Materialize Target
							</button>
							<TermHint term="materialize_target" />
						</div>
						<button
							type="button"
							className="btn btn-secondary"
							disabled={locked}
							onClick={() => onMigrate(true)}
						>
							Regenerate Local DuckDB
						</button>
					</div>
				</div>
				{migration && (
					<div className="banner text-sm mono">
						Loaded {migration.rows_loaded} rows into {migration.target_id} (wave{" "}
						{migration.wave_number}
						{migration.verified ? ", verified" : ""})
					</div>
				)}
				<EstateTestsControls
					targetId={targetId}
					selectedManifest={selMan}
					includeEstateTests={includeEstate}
					executeEstateTests={executeEstate}
					busy={busy}
					runDisabled={locked}
					estateResult={estateRes}
					estateProblem={estateErr}
					onIncludeChange={onIncludeEstateChange}
					onExecuteChange={onExecuteEstateChange}
					onRunEstateTests={onRunEstateTests}
				/>
				<TargetDdlPanel
					projectId={projectId}
					targetId={targetId}
					compiledWaveKey={selMan?.last_compiled_wave ?? null}
					fallbackFiles={selMan?.generated_files ?? []}
				/>
			</div>
		</div>
	);
}
