import { useEffect, useId, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	CegarPolicy,
	ModelingPreferences,
	ProblemDetails,
	ProjectState,
} from "../api/openapi";
import { RemediationList } from "./RemediationList";
import { TermHint } from "./TermHint";

export interface ModelingStrategyDialogProps {
	open: boolean;
	projectId: string;
	policy: CegarPolicy;
	preferences: ModelingPreferences | undefined;
	realRowProving: boolean;
	provingSampleRows: number;
	onClose: () => void;
	onSaved: (updated: ProjectState) => void;
}

const DEFAULT_PREFS: ModelingPreferences = {
	multi_source_hub_strategy: "unified_canonical_when_same_arity",
	low_cardinality_strategy: "auto_ref_table",
	link_cardinality_strategy: "prefer_standard_or_mas",
	esat_on_mutable_links: "auto_when_turnover_known",
	surrogate_key_strategy: "reject_when_natural_exists",
	clarify_mode: "auto",
	max_interrupt_rounds: 2,
	max_survey_questions: 5,
	disabled_v6b_blocks: [],
	cross_provider_critics: "auto",
};

const V6B_RULE_OPTIONS = [
	"DV-AP-001",
	"DV-AP-002",
	"DV-AP-003",
	"DV-AP-004",
	"DV-AP-005",
	"DV-AP-006",
	"DV-AP-007",
] as const;

export function ModelingStrategyDialog({
	open,
	projectId,
	policy,
	preferences,
	realRowProving,
	provingSampleRows,
	onClose,
	onSaved,
}: ModelingStrategyDialogProps) {
	const dlgRef = useRef<HTMLDialogElement>(null);
	const titleId = useId();
	const [prefs, setPrefs] = useState<ModelingPreferences>({
		...DEFAULT_PREFS,
		...preferences,
	});
	const [realProving, setRealProving] = useState(realRowProving);
	const [sampleRows, setSampleRows] = useState(provingSampleRows);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	useEffect(() => {
		if (open) {
			setPrefs({ ...DEFAULT_PREFS, ...preferences });
			setRealProving(realRowProving);
			setSampleRows(provingSampleRows);
			setProblem(null);
		}
	}, [open, preferences, realRowProving, provingSampleRows]);

	useEffect(() => {
		const el = dlgRef.current;
		if (!el) return;
		if (open && !el.open) el.showModal();
		else if (!open && el.open) el.close();
	}, [open]);

	const strictLock = policy === "strict";
	const disabledList = prefs.disabled_v6b_blocks ?? [];

	const toggleRule = (ruleId: string) => {
		if (strictLock) return;
		const next = disabledList.includes(ruleId)
			? disabledList.filter((r) => r !== ruleId)
			: [...disabledList, ruleId];
		setPrefs((p) => ({ ...p, disabled_v6b_blocks: next }));
	};

	const save = async (e: React.FormEvent) => {
		e.preventDefault();
		if (busy) return;
		setBusy(true);
		setProblem(null);
		try {
			const updated = await api.patchProjectSettings(projectId, {
				modeling_preferences: strictLock
					? { ...prefs, disabled_v6b_blocks: [] }
					: prefs,
				real_row_proving: realProving,
				proving_sample_rows: sampleRows,
			});
			onSaved(updated);
			onClose();
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	return (
		<dialog
			ref={dlgRef}
			aria-labelledby={titleId}
			onCancel={(e) => {
				e.preventDefault();
				onClose();
			}}
		>
			<form className="stack-md" onSubmit={(e) => void save(e)}>
				<div className="row-between">
					<h1 id={titleId} className="h2-serif">
						Modeling Strategies & V6 Proving
					</h1>
					<span className="pill mono">{policy}</span>
				</div>

				{problem && (
					<div className="banner banner-danger stack-sm" role="alert">
						<div>{problem.detail}</div>
						<RemediationList problem={problem} />
					</div>
				)}

				<div className="grid-2">
					<div className="field-col">
						<span className="term-label">
							<span className="field-label">Multi-Source Hub Strategy</span>
							<TermHint term="multi_source_hub" />
						</span>
						<select
							className="select"
							aria-label="Multi-Source Hub Strategy"
							value={prefs.multi_source_hub_strategy}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									multi_source_hub_strategy: e.target
										.value as ModelingPreferences["multi_source_hub_strategy"],
								}))
							}
						>
							<option value="unified_canonical_when_same_arity">
								Unified canonical Hub (same arity)
							</option>
							<option value="companion_hub_with_sal">
								Companion Hub + Same-As Link
							</option>
						</select>
					</div>

					<div className="field-col">
						<span className="term-label">
							<span className="field-label">Low-Cardinality Strategy</span>
							<TermHint term="low_cardinality" />
						</span>
						<select
							className="select"
							aria-label="Low-Cardinality Strategy"
							value={prefs.low_cardinality_strategy}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									low_cardinality_strategy: e.target
										.value as ModelingPreferences["low_cardinality_strategy"],
								}))
							}
						>
							<option value="auto_ref_table">
								Promote codes to Z0 Reference Table
							</option>
							<option value="keep_in_satellite">Keep inside Satellite</option>
						</select>
					</div>

					<div className="field-col">
						<span className="term-label">
							<span className="field-label">Link Cardinality</span>
							<TermHint term="link_cardinality" />
						</span>
						<select
							className="select"
							aria-label="Link Cardinality"
							value={prefs.link_cardinality_strategy}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									link_cardinality_strategy: e.target
										.value as ModelingPreferences["link_cardinality_strategy"],
								}))
							}
						>
							<option value="prefer_standard_or_mas">
								Standard Link + MAS
							</option>
							<option value="allow_transactional_links">
								Allow Transactional Links
							</option>
						</select>
					</div>

					<div className="field-col">
						<span className="term-label">
							<span className="field-label">Effectivity Satellite (ESAT)</span>
							<TermHint term="esat" />
						</span>
						<select
							className="select"
							aria-label="Effectivity Satellite (ESAT)"
							value={prefs.esat_on_mutable_links}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									esat_on_mutable_links: e.target
										.value as ModelingPreferences["esat_on_mutable_links"],
								}))
							}
						>
							<option value="auto_when_turnover_known">
								Auto when turnover known
							</option>
							<option value="always_on_driving_hub">
								Always attach on driving hub
							</option>
							<option value="off">Off</option>
						</select>
					</div>

					<div className="field-col">
						<span className="term-label">
							<span className="field-label">Surrogate Key Policy</span>
							<TermHint term="surrogate_key_policy" />
						</span>
						<select
							className="select"
							aria-label="Surrogate Key Policy"
							value={prefs.surrogate_key_strategy}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									surrogate_key_strategy: e.target
										.value as ModelingPreferences["surrogate_key_strategy"],
								}))
							}
						>
							<option value="reject_when_natural_exists">
								Reject surrogate when natural BK exists
							</option>
							<option value="allow_with_bkcc_note">
								Allow with BKCC annotation
							</option>
						</select>
					</div>

					<label className="field-col">
						<span className="field-label">Ambiguity Clarification</span>
						<select
							className="select"
							value={prefs.clarify_mode}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									clarify_mode: e.target
										.value as ModelingPreferences["clarify_mode"],
								}))
							}
						>
							<option value="auto">Auto-resolve where safe</option>
							<option value="ask_on_ambiguity">
								Pause for Hold clarification
							</option>
						</select>
					</label>

					<label className="field-col">
						<span className="field-label">Max Interrupt Rounds (0–4)</span>
						<select
							className="select"
							aria-label="Max Interrupt Rounds"
							value={String(prefs.max_interrupt_rounds ?? 2)}
							onChange={(e) =>
								setPrefs((p) => ({
									...p,
									max_interrupt_rounds: Number.parseInt(e.target.value, 10),
								}))
							}
						>
							<option value="0">0 — Advisory only (never pause)</option>
							<option value="1">1 — Shared synthesis/critic round</option>
							<option value="2">2 — Balanced (reserves 1 V7 round)</option>
							<option value="3">3 — Extended (2 synthesis + 1 V7)</option>
							<option value="4">4 — Thorough (3 synthesis + 1 V7)</option>
						</select>
					</label>
				</div>

				<div className="card-subtle stack-xs">
					<div className="row-between">
						<strong className="text-sm term-label">
							Downgraded V6b Anti-Patterns
							<TermHint term="v6b_blocks" />
						</strong>
						{strictLock && (
							<span className="pill pill-warn">Locked under Strict policy</span>
						)}
					</div>
					<div className="row">
						{V6B_RULE_OPTIONS.map((rule) => (
							<label key={rule} className="radio-row text-sm mono">
								<input
									type="checkbox"
									disabled={strictLock}
									checked={!strictLock && disabledList.includes(rule)}
									onChange={() => toggleRule(rule)}
								/>
								<span>{rule}</span>
							</label>
						))}
					</div>
				</div>

				<div className="card-subtle row-between">
					<label className="radio-row text-sm">
						<input
							type="checkbox"
							checked={realProving}
							onChange={(e) => setRealProving(e.target.checked)}
						/>
						<span>V6 Real Masked Source Row Proving</span>
					</label>
					<label className="row text-sm">
						<span>Rows/table:</span>
						<input
							type="number"
							min={5}
							max={1000}
							className="input mono"
							style={{ width: 90 }}
							value={sampleRows}
							onChange={(e) =>
								setSampleRows(
									Math.max(5, Number.parseInt(e.target.value || "200", 10)),
								)
							}
						/>
					</label>
				</div>

				<div className="row-end">
					<button type="button" className="btn" onClick={onClose}>
						Cancel
					</button>
					<button type="submit" className="btn btn-primary" disabled={busy}>
						{busy ? "Saving..." : "Save Strategies"}
					</button>
				</div>
			</form>
		</dialog>
	);
}
