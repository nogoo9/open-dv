import {
	type FormEvent,
	useEffect,
	useId,
	useMemo,
	useRef,
	useState,
} from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	HorizonAssumptionSpec,
	ProblemDetails,
	PromotedConstraintFinding,
	V8HorizonSummary,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { RemediationList } from "./RemediationList";
import { TermHint } from "./TermHint";
import {
	entityModelHref,
	openEntityInModel,
	PILL_LINK_STYLE,
	sevPillClass,
} from "./vaultAnalysisHelpers";

export interface VaultHorizonAdvisoriesPanelProps {
	projectId: string;
	horizon?: V8HorizonSummary | null;
	entityOptions: string[];
	waveId?: string | null;
	onFocusEntity?: (entityName: string) => void;
	onRefresh?: () => void;
}

const DEFAULT_BRK_CODES = [
	"BRK-01",
	"BRK-02",
	"BRK-03",
	"BRK-04",
	"BRK-05",
	"BRK-06",
	"BRK-07",
	"BRK-08",
] as const;

export function VaultHorizonAdvisoriesPanel({
	projectId,
	horizon,
	entityOptions,
	waveId,
	onFocusEntity,
	onRefresh,
}: VaultHorizonAdvisoriesPanelProps) {
	const runControlAction = useProjectStore((s) => s.runControlAction);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const navigate = useProjectStore((s) => s.navigate);
	const announce = useProjectStore((s) => s.announce);

	const brkSelectId = useId();
	const notesInputId = useId();

	const [horizonBusy, setHorizonBusy] = useState(false);
	const [ratifyBusy, setRatifyBusy] = useState(false);
	const [selectedEntities, setSelectedEntities] = useState<string[]>([]);
	const [brkCode, setBrkCode] = useState<string>("BRK-01");
	const [notes, setNotes] = useState("");
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [ratifyResult, setRatifyResult] =
		useState<HorizonAssumptionSpec | null>(null);

	const abortRef = useRef<AbortController | null>(null);
	const contextEpochRef = useRef(0);
	const prevProjectRef = useRef(projectId);
	const prevWaveRef = useRef<string | null>(waveId || null);

	useEffect(() => {
		return () => {
			contextEpochRef.current += 1;
			abortRef.current?.abort();
			abortRef.current = null;
		};
	}, []);

	useEffect(() => {
		const curWave = waveId || null;
		const projectChanged = prevProjectRef.current !== projectId;
		const waveSwitched =
			prevWaveRef.current !== null && prevWaveRef.current !== curWave;
		prevProjectRef.current = projectId;
		prevWaveRef.current = curWave;

		if (!projectChanged && !waveSwitched) return;

		contextEpochRef.current += 1;
		abortRef.current?.abort();
		abortRef.current = null;
		setSelectedEntities([]);
		setBrkCode("BRK-01");
		setNotes("");
		setProblem(null);
		setRatifyResult(null);
		setHorizonBusy(false);
		setRatifyBusy(false);
	}, [projectId, waveId]);

	const verdict = horizon?.verdict ?? null;
	const promoted = horizon?.promoted_constraints ?? [];

	const allEntityChoices = useMemo(() => {
		const names = new Set<string>(entityOptions);
		for (const pc of promoted) {
			if (pc.entity_name) names.add(pc.entity_name);
		}
		for (const op of verdict?.bucket_a_ops ?? []) {
			if (op.target_hub) names.add(op.target_hub);
			if (op.sat_name) names.add(op.sat_name);
		}
		for (const bq of verdict?.bucket_b_questions ?? []) {
			for (const ent of bq.entity_names ?? []) {
				if (ent) names.add(ent);
			}
		}
		for (const sel of selectedEntities) names.add(sel);
		return Array.from(names).sort((a, b) => a.localeCompare(b));
	}, [
		entityOptions,
		promoted,
		verdict?.bucket_a_ops,
		verdict?.bucket_b_questions,
		selectedEntities,
	]);

	const brkOptions = useMemo(() => {
		const codes = new Set<string>(DEFAULT_BRK_CODES);
		for (const pc of promoted) {
			if (pc.brk_code?.trim()) codes.add(pc.brk_code.trim());
		}
		for (const bq of verdict?.bucket_b_questions ?? []) {
			if (bq.brk_code?.trim()) codes.add(bq.brk_code.trim());
		}
		if (brkCode.trim()) codes.add(brkCode.trim());
		return Array.from(codes);
	}, [promoted, verdict?.bucket_b_questions, brkCode]);

	const triggerHorizonReview = async () => {
		const runId = horizon?.run_id;
		if (!runId || horizonBusy) return;
		const epoch = contextEpochRef.current;
		setHorizonBusy(true);
		setProblem(null);
		try {
			await runControlAction("step6", runId, { action: "horizon-review" });
			if (contextEpochRef.current !== epoch) return;
			bumpVisibilityRefresh();
			onRefresh?.();
			announce("polite", "Completed Opt-In V8 Horizon Review.");
		} catch (err) {
			if (contextEpochRef.current !== epoch) return;
			setProblem(parseProblemDetails(err));
		} finally {
			if (contextEpochRef.current === epoch) {
				setHorizonBusy(false);
			}
		}
	};

	const prefillFromPromoted = (pc: PromotedConstraintFinding) => {
		if (pc.brk_code?.trim()) setBrkCode(pc.brk_code.trim());
		setSelectedEntities(pc.entity_name ? [pc.entity_name] : []);
		setProblem(null);
		setRatifyResult(null);
	};

	const toggleEntity = (entName: string) => {
		setSelectedEntities((prev) =>
			prev.includes(entName)
				? prev.filter((e) => e !== entName)
				: [...prev, entName],
		);
	};

	const submitRatification = async (e: FormEvent) => {
		e.preventDefault();
		if (!projectId || ratifyBusy) return;
		abortRef.current?.abort();
		const ac = new AbortController();
		abortRef.current = ac;
		const epoch = contextEpochRef.current;
		setRatifyBusy(true);
		setProblem(null);
		setRatifyResult(null);
		try {
			const created = await api.postHorizonRatify(
				projectId,
				{
					action: "accept",
					entity_names: selectedEntities,
					brk_code: brkCode.trim(),
					notes: notes.trim(),
					wave_id: waveId ?? undefined,
				},
				ac.signal,
			);
			if (ac.signal.aborted || contextEpochRef.current !== epoch) return;
			setRatifyResult(created);
			setNotes("");
			bumpVisibilityRefresh();
			onRefresh?.();
			announce("polite", `Ratified ${created.brk_code} accepted trade-off.`);
		} catch (err) {
			if (ac.signal.aborted || contextEpochRef.current !== epoch) return;
			setProblem(parseProblemDetails(err));
		} finally {
			if (abortRef.current === ac) {
				abortRef.current = null;
			}
			if (!ac.signal.aborted && contextEpochRef.current === epoch) {
				setRatifyBusy(false);
			}
		}
	};

	return (
		<section
			className="panel stack-sm"
			aria-label="AI Advisory Opt-In Horizon Review"
		>
			<div className="row-between" style={{ gap: 10 }}>
				<div className="stack-xs">
					<h3 className="h2-serif term-label">
						AI Advisory (Opt-In) · Horizon Review (V8)
						<TermHint term="horizon_review" />
					</h3>
					<div className="row" style={{ gap: 6 }}>
						<span className="pill mono">{horizon?.status ?? "NOT_RUN"}</span>
						<span className="pill">
							Opt-In AI Advisory · Never blocks wave seal
						</span>
					</div>
				</div>
				<div className="row">
					{horizon?.status === "NOT_RUN" && horizon.run_id && (
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={horizonBusy}
							onClick={() => void triggerHorizonReview()}
						>
							{horizonBusy ? "Evaluating..." : "Run Horizon Review (V8)"}
						</button>
					)}
					{horizon?.status === "EXPIRED_RUNTIME" && (
						<span className="pill pill-warn">
							Runtime log pruned — Rebuild Vault to inspect V8
						</span>
					)}
					{horizon?.status === "STALE" && (
						<span className="pill pill-warn">
							{horizon.stale_reason || "Vault IR changed since last V8 run"}
						</span>
					)}
					{horizon?.status === "LOCKED_SEALED" && (
						<span className="pill">Wave sealed — Horizon review locked</span>
					)}
				</div>
			</div>

			{problem && (
				<div className="banner banner-danger stack-xs" role="alert">
					<div>
						<strong>{problem.error_code}</strong>
						{problem.status ? ` (${problem.status})` : ""}: {problem.detail}
					</div>
					<RemediationList problem={problem} />
				</div>
			)}

			{ratifyResult && (
				<output className="banner banner-ok row-between">
					<span>
						Ratified <strong className="mono">{ratifyResult.brk_code}</strong>{" "}
						trade-off ({ratifyResult.steward_decision})
						{ratifyResult.entity_names?.length
							? ` for ${ratifyResult.entity_names.join(", ")}`
							: ""}
						.
					</span>
				</output>
			)}

			{verdict && (
				<div className="card-subtle stack-xs">
					<div className="row-between">
						<strong className="text-sm">V8 Horizon Verdict</strong>
						<span className="pill mono">
							{verdict.classification} ({verdict.score}/100)
						</span>
					</div>
					<div className="text-sm">
						{`${verdict.absorbed_natively?.length ?? 0} absorbed natively · ${verdict.bucket_a_ops?.length ?? 0} Bucket A ops · ${verdict.bucket_b_questions?.length ?? 0} Bucket B questions`}
					</div>
					{(verdict.bucket_a_ops?.length ?? 0) > 0 && (
						<div className="row" style={{ gap: 6 }}>
							{(() => {
								const seen = new Map<string, number>();
								return verdict.bucket_a_ops?.map((op) => {
									const targetEnt = op.target_hub ?? op.sat_name ?? null;
									const base = `${op.operator}-${targetEnt ?? "none"}-${op.table_id ?? ""}-${op.source_column ?? ""}-${JSON.stringify(op.params ?? {})}`;
									const n = seen.get(base) ?? 0;
									seen.set(base, n + 1);
									return (
										<span key={`${base}#${n}`} className="pill mono">
											{op.operator}
											{targetEnt && (
												<>
													{" "}
													<a
														href={entityModelHref(projectId, targetEnt)}
														style={PILL_LINK_STYLE}
														onClick={(e) =>
															openEntityInModel(
																e,
																projectId,
																targetEnt,
																navigate,
																onFocusEntity,
															)
														}
													>
														{targetEnt}
													</a>
												</>
											)}
										</span>
									);
								});
							})()}
						</div>
					)}
					{(verdict.bucket_b_questions?.length ?? 0) > 0 && (
						<ul className="text-sm" style={{ margin: 0 }}>
							{verdict.bucket_b_questions?.map((bq) => (
								<li key={bq.question_id}>
									<strong className="mono">{bq.brk_code}</strong> {bq.title}:{" "}
									<span className="text-muted">{bq.impact_summary}</span>
								</li>
							))}
						</ul>
					)}
					{(verdict.bucket_c_watchlist?.length ?? 0) > 0 && (
						<ul className="text-sm text-muted" style={{ margin: 0 }}>
							{(() => {
								const seen = new Map<string, number>();
								return verdict.bucket_c_watchlist?.map((w) => {
									const n = seen.get(w) ?? 0;
									seen.set(w, n + 1);
									return <li key={`${w}#${n}`}>{w}</li>;
								});
							})()}
						</ul>
					)}
				</div>
			)}

			{promoted.length > 0 && (
				<div className="stack-xs">
					<strong className="text-sm">
						Anchor-Verified Promoted Advisories ({promoted.length})
					</strong>
					{(() => {
						const seen = new Map<string, number>();
						return promoted.map((pc) => {
							const base = `${pc.finding_id}-${pc.brk_code}-${pc.entity_name ?? "vault"}-${pc.attribute_name ?? ""}-${pc.citation_doc_id ?? ""}`;
							const n = seen.get(base) ?? 0;
							seen.set(base, n + 1);
							return (
								<article key={`${base}#${n}`} className="card-subtle stack-xs">
									<div
										className="row-between"
										style={{ flexWrap: "wrap", gap: 8 }}
									>
										<div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
											<strong className="text-sm">{pc.title}</strong>
											<span className={`pill ${sevPillClass(pc.severity)}`}>
												{pc.severity}
											</span>
											<span className="pill mono">{pc.blast_radius}</span>
											<span className="pill mono">{pc.brk_code}</span>
											<span className="pill mono">{pc.anchor_kind}</span>
											{(pc.citation_doc_id || pc.citation_page != null) && (
												<span
													className="pill mono"
													title={pc.citation_quote ?? undefined}
												>
													Citation: {pc.citation_doc_id ?? "doc"}
													{pc.citation_page != null
														? ` p.${pc.citation_page}`
														: ""}
												</span>
											)}
											{pc.entity_name ? (
												<a
													className="pill mono"
													style={PILL_LINK_STYLE}
													href={entityModelHref(projectId, pc.entity_name)}
													onClick={(e) =>
														openEntityInModel(
															e,
															projectId,
															pc.entity_name ?? "",
															navigate,
															onFocusEntity,
														)
													}
												>
													{pc.entity_name}
												</a>
											) : (
												<>
													{pc.attribute_name && (
														<span className="pill mono">
															{pc.attribute_name}
														</span>
													)}
													{pc.concept_uri && (
														<span className="pill mono">{pc.concept_uri}</span>
													)}
													{pc.relationship_uri && (
														<span className="pill mono">
															{pc.relationship_uri}
														</span>
													)}
												</>
											)}
										</div>
										<button
											type="button"
											className="btn btn-sm"
											onClick={() => prefillFromPromoted(pc)}
										>
											Ratify Trade-Off
										</button>
									</div>
									<p className="text-sm text-muted" style={{ margin: 0 }}>
										{pc.rationale}
									</p>
								</article>
							);
						});
					})()}
				</div>
			)}

			<form
				className="card-subtle stack-sm"
				aria-label="Ratify Accepted Trade-Off"
				onSubmit={(e) => void submitRatification(e)}
			>
				<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
					<strong className="text-sm">Ratify Accepted Trade-Off</strong>
					<span className="text-sm text-muted">
						Records explicit steward acceptance for deterministic scoring on
						future waves.
					</span>
				</div>

				<div className="row" style={{ flexWrap: "wrap", gap: 12 }}>
					<div className="stack-xs" style={{ minWidth: 180 }}>
						<label htmlFor={brkSelectId} className="text-sm font-semibold">
							Breaking Change Code
						</label>
						<select
							id={brkSelectId}
							className="select"
							aria-label="Breaking change code"
							value={brkCode}
							onChange={(e) => setBrkCode(e.target.value)}
						>
							{brkOptions.map((code) => (
								<option key={code} value={code}>
									{code}
								</option>
							))}
						</select>
					</div>

					<fieldset
						className="stack-xs"
						style={{ border: 0, padding: 0, margin: 0, flex: 1 }}
					>
						<legend className="text-sm font-semibold">
							Affected Entities (
							{selectedEntities.length === 0
								? "0 selected — applies at wave scope"
								: `${selectedEntities.length} selected`}
							)
						</legend>
						{allEntityChoices.length === 0 ? (
							<span className="text-sm text-muted">
								No entities listed — applies at wave scope.
							</span>
						) : (
							<div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
								{allEntityChoices.map((entName) => {
									const checked = selectedEntities.includes(entName);
									return (
										<label
											key={entName}
											className={`pill mono ${checked ? "pill-sal" : ""}`}
											style={{ cursor: "pointer", gap: 6 }}
										>
											<input
												type="checkbox"
												checked={checked}
												onChange={() => toggleEntity(entName)}
											/>
											<span>{entName}</span>
										</label>
									);
								})}
							</div>
						)}
					</fieldset>
				</div>

				<div className="stack-xs">
					<label htmlFor={notesInputId} className="text-sm font-semibold">
						Ratification Notes
					</label>
					<textarea
						id={notesInputId}
						className="textarea"
						rows={2}
						aria-label="Ratification notes"
						placeholder="Document why this trade-off is accepted for the current wave..."
						value={notes}
						onChange={(e) => setNotes(e.target.value)}
					/>
				</div>

				<div className="row">
					<button
						type="submit"
						className="btn btn-primary btn-sm"
						disabled={ratifyBusy || !projectId}
						aria-busy={ratifyBusy}
					>
						{ratifyBusy ? "Ratifying..." : "Ratify Accepted Trade-Off"}
					</button>
				</div>
			</form>
		</section>
	);
}
