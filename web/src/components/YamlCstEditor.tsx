import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import { useProjectStore } from "../store/projectStore";
import { YamlCodeEditor } from "./YamlCodeEditor";
import {
	checkYamlCstSyntax,
	enterConflictRebaseState,
} from "./ontologyYamlHelpers";

export {
	applyOntologyPreviewOp,
	applyOntologyPreviewOps,
	buildEffectiveOps,
	checkYamlCstSyntax,
	enterConflictRebaseState,
	fetchEffectiveOntology,
	hasPendingStagedCandidates,
	pendingStagedCandidateIds,
} from "./ontologyYamlHelpers";
export type { YamlCstCheckResult } from "./ontologyYamlHelpers";

export function ConflictRebaseBanner({
	projectId,
	onRebase,
}: {
	projectId: string;
	onRebase: (overwriteYaml: boolean) => void;
}) {
	const st = useProjectStore((s) => s.ontologyState);
	if (!st.conflictHeadRevisionId) return null;
	const isYaml = st.draftChannel === "yaml_text";
	return (
		<section
			className="callout-coral stack-md"
			aria-label="Revision Conflict Rebase"
		>
			<div className="row-between">
				<strong>
					409 REVISION_CONFLICT: Server advanced to {st.conflictHeadRevisionId}
				</strong>
				<div className="row">
					<button
						type="button"
						className="btn btn-primary btn-sm"
						onClick={() => onRebase(false)}
					>
						{isYaml
							? "Confirm YAML Rebase & Re-validate"
							: "Promote Server Head & Keep Queued Ops"}
					</button>
					{isYaml && (
						<button
							type="button"
							className="btn btn-danger btn-sm"
							onClick={() => onRebase(true)}
						>
							Overwrite Local YAML with Server Head
						</button>
					)}
				</div>
			</div>
			{isYaml && (
				<div className="split-grid">
					<div className="stack-sm">
						<div className="field-label">
							Server Head YAML (Read-Only · {st.conflictHeadRevisionId})
						</div>
						<YamlCodeEditor
							readOnly
							value={st.conflictServerYaml ?? ""}
							ariaLabel={`Server Head YAML (${st.conflictHeadRevisionId})`}
							minHeight="380px"
						/>
					</div>
					<div className="stack-sm">
						<div className="field-label">Local Merged YAML</div>
						<YamlCstEditor projectId={projectId} showHeader={false} />
					</div>
				</div>
			)}
		</section>
	);
}

export interface YamlCstEditorProps {
	projectId: string;
	readOnly?: boolean;
	showHeader?: boolean;
	onReviewInMode4?: () => void;
}

export function YamlCstEditor({
	projectId,
	readOnly = false,
	showHeader = true,
	onReviewInMode4,
}: YamlCstEditorProps) {
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const activeProject = useProjectStore((s) => s.activeProject);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const setLastProblem = useProjectStore((s) => s.setLastProblem);

	const [validating, setValidating] = useState(false);
	const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
	const acRef = useRef<AbortController | null>(null);
	const editorWrapRef = useRef<HTMLDivElement>(null);

	const lockedByOps = ontologyState.pendingOps.length > 0;
	const isReadOnly = readOnly || lockedByOps;
	const cst = useMemo(
		() => checkYamlCstSyntax(ontologyState.yamlText),
		[ontologyState.yamlText],
	);

	const cancelPending = useCallback(() => {
		if (timerRef.current !== null) {
			clearTimeout(timerRef.current);
			timerRef.current = null;
		}
		acRef.current?.abort();
		acRef.current = null;
	}, []);

	useEffect(() => {
		const el = editorWrapRef.current;
		if (!el) return;
		const onNativeKeyDown = (e: KeyboardEvent) => {
			if (e.key === "Escape") e.stopPropagation();
		};
		el.addEventListener("keydown", onNativeKeyDown);
		return () => el.removeEventListener("keydown", onNativeKeyDown);
	}, []);

	useEffect(() => () => cancelPending(), [cancelPending]);

	const runServerValidate = async (textToValidate: string) => {
		cancelPending();
		if (!checkYamlCstSyntax(textToValidate).valid) return;
		const ac = new AbortController();
		acRef.current = ac;
		setValidating(true);
		const baseRev =
			activeProject?.active_ontology_rev_id ??
			ontologyState.base_revision_id ??
			"genesis";
		try {
			const resp = await api.validateOntology(
				projectId,
				{ yaml_text: textToValidate, base_revision_id: baseRev },
				ac.signal,
			);
			if (!ac.signal.aborted) updateOntologyState({ validationResp: resp });
		} catch (err) {
			if (ac.signal.aborted) return;
			const p = parseProblemDetails(err);
			if (p.status === 409 || p.error_code === "REVISION_CONFLICT") {
				await enterConflictRebaseState(projectId).catch(() =>
					setLastProblem(p),
				);
			} else {
				setLastProblem(p);
			}
		} finally {
			if (!ac.signal.aborted) setValidating(false);
		}
	};

	const onTextChange = (next: string) => {
		if (isReadOnly) return;
		const isDirty = next !== ontologyState.baseYamlText;
		updateOntologyState({
			yamlText: next,
			draftChannel: isDirty ? "yaml_text" : "clean",
			dirty: isDirty,
			validationResp: null,
		});
		cancelPending();
		if (isDirty && checkYamlCstSyntax(next).valid) {
			timerRef.current = setTimeout(() => void runServerValidate(next), 800);
		}
	};

	const valResp = ontologyState.validationResp;
	const bump = valResp?.proposed_bump;
	const [pillClass, pillText] = !cst.valid
		? ["pill pill-err", `Invalid Line ${cst.line ?? 1}, Col ${cst.col ?? 1}`]
		: valResp && !valResp.valid
			? ["pill pill-err", `Invalid (${valResp.diagnostics.length} issues)`]
			: ontologyState.draftChannel === "yaml_text"
				? [
						"pill pill-warn",
						validating
							? "Validating..."
							: bump
								? `Unsaved Valid · ${bump.bump_kind} v${bump.current_version} -> v${bump.next_version}`
								: "Unsaved Valid",
					]
				: ["pill pill-ok", "Saved"];

	return (
		<div className="stack-md">
			{showHeader && (
				<div className="row-between">
					<div className="row">
						<span className={pillClass} data-testid="yaml-validity-pill">
							{pillText}
						</span>
						<span className="pill mono">
							Base:{" "}
							{ontologyState.base_revision_id ??
								activeProject?.active_ontology_rev_id ??
								"Genesis v0.0.0"}
						</span>
					</div>
					<div className="row">
						<button
							type="button"
							className="btn btn-sm"
							disabled={isReadOnly || !cst.valid || validating}
							onClick={() => void runServerValidate(ontologyState.yamlText)}
						>
							Validate YAML
						</button>
						{onReviewInMode4 && (
							<button
								type="button"
								className="btn btn-primary btn-sm"
								onClick={() => {
									cancelPending();
									onReviewInMode4();
								}}
							>
								Review in Mode 4 →
							</button>
						)}
					</div>
				</div>
			)}

			{lockedByOps && (
				<output className="callout-amber">
					<strong>Mode 3 Read-Only:</strong> {ontologyState.pendingOps.length}{" "}
					structured operation(s) are staged in Modes 1–2. Review and commit or
					discard them before editing raw YAML.
				</output>
			)}

			{!cst.valid && cst.error && (
				<div className="banner banner-danger" role="alert">
					YAML Syntax Error (Line {cst.line}, Col {cst.col}): {cst.error}
				</div>
			)}

			<div
				ref={editorWrapRef}
				onBlurCapture={() => {
					if (
						!isReadOnly &&
						ontologyState.draftChannel === "yaml_text" &&
						cst.valid &&
						!ontologyState.validationResp
					) {
						void runServerValidate(ontologyState.yamlText);
					}
				}}
			>
				<YamlCodeEditor
					value={ontologyState.yamlText}
					readOnly={isReadOnly}
					onChange={onTextChange}
					errorLine={cst.valid ? null : (cst.line ?? 1)}
					ariaLabel="Graph A Ontology YAML Editor"
					onSave={() => {
						if (!isReadOnly) void runServerValidate(ontologyState.yamlText);
					}}
					minHeight="380px"
				/>
			</div>
		</div>
	);
}
