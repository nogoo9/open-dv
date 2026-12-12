import { useEffect, useId, useRef, useState } from "react";
import type {
	GuidedDecisionCard as GuidedDecisionCardDTO,
	GuidedWaiverTargetSpec,
	HorizonActionReq,
	RunStateResp,
	WaiverSubmitReq,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export interface GuidedDecisionCardProps {
	card: GuidedDecisionCardDTO;
	run: RunStateResp | null;
	v6bTarget?: GuidedWaiverTargetSpec | null;
	waveNumber: number;
	step4RunId?: string | null;
	projectId?: string;
	isMobile?: boolean;
	busy?: boolean;
	batchedHoldMode?: boolean;
	onHoldValueChange?: (cardId: string, value: string) => void;
	onNavigateDecision?: (decisionId: string) => void;
	onSubmitDecision: (answers: Record<string, string>) => Promise<void>;
	onSubmitHorizon: (req: HorizonActionReq) => Promise<void>;
	onSubmitWaiver: (req: WaiverSubmitReq) => Promise<void>;
	onAskAiRefactor: (card: GuidedDecisionCardDTO) => Promise<void>;
	onNavigateStep4: (step4RunId: string | null) => void;
}

function decisionHref(
	projectId: string | undefined,
	decisionId?: string,
): string {
	const base = projectId
		? `/projects/${encodeURIComponent(projectId)}/vault?tab=decisions`
		: "?tab=decisions";
	return decisionId
		? `${base}&decision=${encodeURIComponent(decisionId)}`
		: base;
}

export function GuidedDecisionCard({
	card,
	run,
	v6bTarget,
	waveNumber,
	step4RunId = null,
	projectId,
	isMobile = false,
	busy = false,
	batchedHoldMode = false,
	onHoldValueChange,
	onNavigateDecision,
	onSubmitDecision,
	onSubmitHorizon,
	onSubmitWaiver,
	onAskAiRefactor,
	onNavigateStep4,
}: GuidedDecisionCardProps) {
	const setDirtyFlag = useProjectStore((s) => s.setDirtyFlag);
	const titleId = useId();
	const dlgRef = useRef<HTMLDialogElement>(null);

	const [selectedOpt, setSelectedOpt] = useState(
		card.recommended_option_id || card.options[0]?.option_id || "",
	);
	const [customHoldAnswer, setCustomHoldAnswer] = useState("");
	const [guidanceOpen, setGuidanceOpen] = useState(false);
	const [notes, setNotes] = useState("");
	const [addedFieldsRaw, setAddedFieldsRaw] = useState("");
	const [waiverOpen, setWaiverOpen] = useState(false);
	const [waiverRationale, setWaiverRationale] = useState("");

	useEffect(() => {
		void card.card_id;
		setSelectedOpt(
			card.recommended_option_id || card.options[0]?.option_id || "",
		);
		setCustomHoldAnswer("");
	}, [card.card_id, card.recommended_option_id, card.options]);

	useEffect(() => {
		const el = dlgRef.current;
		if (!el) return;
		if (waiverOpen && !el.open) el.showModal();
		else if (!waiverOpen && el.open) {
			el.returnValue = "";
			el.close();
		}
		const onClick = (e: MouseEvent) => {
			if (e.target === el && !waiverRationale.trim()) setWaiverOpen(false);
		};
		el.addEventListener("click", onClick);
		return () => el.removeEventListener("click", onClick);
	}, [waiverOpen, waiverRationale]);

	const isDraining = run?.status === "HOLD_REQUESTED";

	const markDirtyIfEdited = (
		nextCustom: string,
		nextNotes: string,
		nextFields: string,
		nextWaiverRat: string,
	) => {
		setDirtyFlag(
			"step6Decisions",
			Boolean(
				nextCustom.trim() ||
					nextNotes.trim() ||
					nextFields.trim() ||
					nextWaiverRat.trim(),
			),
		);
	};

	const submitHold = async () => {
		const val = customHoldAnswer.trim() || selectedOpt;
		if (!val || busy || isDraining) return;
		await onSubmitDecision({ [card.card_id]: val });
		setCustomHoldAnswer("");
		setDirtyFlag("step6Decisions", false);
	};

	const submitHorizon = async () => {
		if (!selectedOpt || busy || isDraining) return;
		const added_fields = addedFieldsRaw
			.split(",")
			.map((s) => s.trim())
			.filter(Boolean);
		const isAccept =
			selectedOpt === card.recommended_option_id &&
			notes.trim().length === 0 &&
			added_fields.length === 0;
		await onSubmitHorizon({
			action: isAccept ? "accept" : "steer",
			answers: { [card.card_id]: selectedOpt },
			notes: notes.trim(),
			added_fields,
		});
		setNotes("");
		setAddedFieldsRaw("");
		setDirtyFlag("step6Decisions", false);
	};

	const submitWaiver = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!v6bTarget || waiverRationale.trim().length < 20 || busy) return;
		const conflicts = card.conflicting_decision_ids ?? [];
		await onSubmitWaiver({
			waiver_id: v6bTarget.waiver_id,
			rule_id: v6bTarget.rule_id,
			entity_name: v6bTarget.entity_name,
			rationale: waiverRationale.trim(),
			...(conflicts.length > 0 ? { linked_decision_ids: conflicts } : {}),
		});
		setWaiverRationale("");
		setWaiverOpen(false);
		setDirtyFlag("step6Decisions", false);
	};

	const conflictIds = card.conflicting_decision_ids ?? [];
	const techEntries = Object.entries(card.technical_details ?? {});
	const renderConflictLinks = (ids: string[]) => (
		<div className="stack-xs">
			{ids.length > 0 ? (
				ids.map((did) => {
					const href = decisionHref(projectId, did);
					const go = (e: React.MouseEvent<HTMLAnchorElement>) => {
						if (!onNavigateDecision) return;
						e.preventDefault();
						onNavigateDecision(did);
					};
					return (
						<div key={did} className="row" style={{ gap: 8 }}>
							<span className="pill pill-err mono">{did}</span>
							<a className="btn btn-sm btn-secondary" href={href} onClick={go}>
								Revise Decision
							</a>
							<a className="btn btn-sm" href={href} onClick={go}>
								Revoke Decision
							</a>
						</div>
					);
				})
			) : (
				<div className="row">
					<a
						className="btn btn-sm btn-secondary"
						href={decisionHref(projectId)}
						onClick={(e) => {
							if (!onNavigateDecision) return;
							e.preventDefault();
							onNavigateDecision("");
						}}
					>
						Review in Decisions Tab
					</a>
				</div>
			)}
		</div>
	);

	return (
		<article className="card-selected stack-sm" aria-labelledby={titleId}>
			<div className="row-between">
				<h3 id={titleId} className="h2-serif">
					{card.title}
				</h3>
				<div className="row" style={{ gap: 6 }}>
					{card.source_agent && (
						<span className="pill mono">{card.source_agent}</span>
					)}
					{conflictIds.map((did) => (
						<span key={did} className="pill pill-err mono">
							Conflict: {did}
						</span>
					))}
					{card.lock_in_option_label && (
						<span className="pill pill-warn">{card.lock_in_option_label}</span>
					)}
					{card.flexible_option_label && (
						<span className="pill pill-sal">{card.flexible_option_label}</span>
					)}
				</div>
			</div>

			<p>{card.plain_summary}</p>
			<div className="callout-amber text-sm">
				<strong>Why It Matters:</strong> {card.why_it_matters}
			</div>

			{(card.sample_evidence ?? []).length > 0 && (
				<div className="card-subtle stack-sm">
					<div className="field-label">Sample Evidence</div>
					{(() => {
						const seenRows = new Map<string, number>();
						return (card.sample_evidence ?? []).map((row) => {
							const occ = (seenRows.get(row) ?? 0) + 1;
							seenRows.set(row, occ);
							const rowKey = `${card.card_id}-ev-${row}#${occ}`;
							return (
								<div key={rowKey} className="card-cream text-sm">
									{row}
								</div>
							);
						});
					})()}
				</div>
			)}

			{card.source_step === "step4" && (
				<div className="row-end">
					<button
						type="button"
						className="btn btn-primary"
						onClick={() => onNavigateStep4(step4RunId)}
					>
						Return to Step 4{step4RunId ? ` (${step4RunId})` : ""}
					</button>
				</div>
			)}

			{(card.source_step === "step6_hold" ||
				card.source_step === "step6_horizon") &&
				!card.is_non_waivable_conflict && (
					<div className="stack-sm">
						<fieldset className="radio-group" disabled={busy || isDraining}>
							<legend className="field-label">Choose Business Direction</legend>
							{card.options.map((opt) => {
								const isRec = opt.option_id === card.recommended_option_id;
								return (
									<label key={opt.option_id} className="radio-row">
										<input
											type="radio"
											name={`card-${card.card_id}`}
											value={opt.option_id}
											checked={selectedOpt === opt.option_id}
											onChange={() => {
												setSelectedOpt(opt.option_id);
												if (
													card.source_step === "step6_hold" &&
													!customHoldAnswer.trim()
												) {
													onHoldValueChange?.(card.card_id, opt.option_id);
												}
											}}
										/>
										<div className="stack-sm" style={{ gap: 2 }}>
											<div className="row">
												<strong>{opt.label}</strong>
												<span
													className={isRec ? "pill pill-ok" : "pill pill-warn"}
												>
													{isRec ? "Recommended" : "High Lock-In Risk"}
												</span>
											</div>
											<span className="text-sm">{opt.description}</span>
											<span className="text-sm text-muted">
												{opt.implications}
											</span>
										</div>
									</label>
								);
							})}
						</fieldset>

						{card.source_step === "step6_hold" && (
							<div className="stack-sm">
								<label className="field-col">
									<span className="field-label">
										Optional Custom Business Clarification
									</span>
									<input
										type="text"
										className="input"
										disabled={busy || isDraining}
										placeholder="Or write a custom answer..."
										value={customHoldAnswer}
										onChange={(e) => {
											const nextCustom = e.target.value;
											setCustomHoldAnswer(nextCustom);
											onHoldValueChange?.(
												card.card_id,
												nextCustom.trim() || selectedOpt,
											);
											markDirtyIfEdited(
												nextCustom,
												notes,
												addedFieldsRaw,
												waiverRationale,
											);
										}}
									/>
								</label>
								{!batchedHoldMode && (
									<div className="row-end">
										<button
											type="button"
											className="btn btn-primary"
											disabled={
												busy ||
												isDraining ||
												(!selectedOpt && !customHoldAnswer.trim())
											}
											onClick={() => void submitHold()}
										>
											Submit Choice &amp; Resume →
										</button>
									</div>
								)}
							</div>
						)}

						{card.source_step === "step6_horizon" && (
							<div className="stack-sm">
								<div>
									<button
										type="button"
										className="btn btn-sm btn-secondary"
										aria-expanded={guidanceOpen}
										onClick={() => setGuidanceOpen((v) => !v)}
									>
										{guidanceOpen
											? "Hide Optional Business Guidance Note"
											: "Optional Business Guidance Note"}
									</button>
								</div>
								{guidanceOpen && (
									<div className="card-subtle stack-sm">
										<label className="field-col">
											<span className="field-label">
												Business Guidance Note
											</span>
											<textarea
												rows={2}
												className="textarea"
												disabled={busy || isDraining}
												placeholder="Optional plain-English note for future waves..."
												value={notes}
												onChange={(e) => {
													setNotes(e.target.value);
													markDirtyIfEdited(
														customHoldAnswer,
														e.target.value,
														addedFieldsRaw,
														waiverRationale,
													);
												}}
											/>
										</label>
										<label className="field-col">
											<span className="field-label">
												Additional Fields to Track (comma-separated)
											</span>
											<input
												type="text"
												className="input"
												disabled={busy || isDraining}
												placeholder="e.g. custodian_bic, effective_date"
												value={addedFieldsRaw}
												onChange={(e) => {
													setAddedFieldsRaw(e.target.value);
													markDirtyIfEdited(
														customHoldAnswer,
														notes,
														e.target.value,
														waiverRationale,
													);
												}}
											/>
										</label>
									</div>
								)}
								<div className="row-end">
									<button
										type="button"
										className="btn btn-primary"
										disabled={busy || isDraining || !selectedOpt}
										onClick={() => void submitHorizon()}
									>
										{isMobile
											? "Confirm Business Choice →"
											: `Confirm Business Choice & Certify Wave ${waveNumber} →`}
									</button>
								</div>
							</div>
						)}
					</div>
				)}

			{card.is_non_waivable_conflict && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>Non-waivable structural rule conflict:</strong> This check
						cannot be waived. Revise or revoke the conflicting decision below to
						unblock certification.
					</div>
					{renderConflictLinks(conflictIds)}
				</div>
			)}

			{card.source_step === "step6_v6b" && !card.is_non_waivable_conflict && (
				<div className="stack-sm">
					{conflictIds.length > 0 && renderConflictLinks(conflictIds)}
					<div className="row-end">
						<button
							type="button"
							className="btn btn-secondary"
							disabled={busy || isDraining}
							onClick={() => void onAskAiRefactor(card)}
						>
							Ask AI to Refactor Instead
						</button>
						<button
							type="button"
							className="btn btn-primary"
							disabled={busy || isDraining || !v6bTarget}
							onClick={() => setWaiverOpen(true)}
						>
							Review &amp; Sign Business Waiver
						</button>
					</div>
				</div>
			)}

			{techEntries.length > 0 && (
				<details className="card-subtle">
					<summary className="field-label" style={{ cursor: "pointer" }}>
						Technical Details
					</summary>
					<dl
						className="stack-xs text-sm"
						style={{ marginTop: 8, marginBottom: 0 }}
					>
						{techEntries.map(([k, v]) => (
							<div
								key={k}
								className="row"
								style={{ alignItems: "baseline", gap: 8 }}
							>
								<dt className="mono text-muted">{k}:</dt>
								<dd className="mono" style={{ margin: 0 }}>
									{Array.isArray(v) ? v.join(", ") : String(v)}
								</dd>
							</div>
						))}
					</dl>
				</details>
			)}

			{card.source_step === "step6_v6b" && !card.is_non_waivable_conflict && (
				<dialog
					ref={dlgRef}
					className="dialog-panel"
					aria-labelledby={`${titleId}-waiver`}
					{...({ closedby: "closerequest" } as Record<string, string>)}
					onCancel={(e) => {
						e.preventDefault();
						setWaiverOpen(false);
					}}
				>
					<form className="stack-md" onSubmit={submitWaiver}>
						<div className="row-between">
							<h3 id={`${titleId}-waiver`} className="dialog-title">
								Sign Business Exception Waiver
							</h3>
							<button
								type="button"
								className="btn btn-ghost btn-sm"
								onClick={() => setWaiverOpen(false)}
							>
								Close
							</button>
						</div>
						{v6bTarget && (
							<div className="card-cream text-sm stack-sm">
								<div>
									<strong>Target Entity:</strong> {v6bTarget.entity_name}
								</div>
								<div>
									<strong>Server Reference:</strong> {v6bTarget.waiver_id}
								</div>
							</div>
						)}
						<label className="field-col">
							<span className="field-label">
								Business Rationale (&ge; 20 characters required)
							</span>
							<textarea
								rows={3}
								className="textarea"
								value={waiverRationale}
								placeholder="Explain why this business design choice is intentional..."
								onChange={(e) => {
									setWaiverRationale(e.target.value);
									markDirtyIfEdited(
										customHoldAnswer,
										notes,
										addedFieldsRaw,
										e.target.value,
									);
								}}
							/>
						</label>
						<div className="row-end">
							<button
								type="button"
								className="btn btn-secondary"
								onClick={() => setWaiverOpen(false)}
							>
								Cancel
							</button>
							<button
								type="submit"
								className="btn btn-primary"
								disabled={
									busy || !v6bTarget || waiverRationale.trim().length < 20
								}
							>
								Submit Signed Waiver
							</button>
						</div>
					</form>
				</dialog>
			)}
		</article>
	);
}
