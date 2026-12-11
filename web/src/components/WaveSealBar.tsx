import { useId, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ProjectState, WaveSealResp } from "../api/openapi";
import { TermHint } from "./TermHint";

export interface WaveSealBarProps {
	projectId: string;
	project: ProjectState | null;
	onSealed?: (resp: WaveSealResp) => Promise<void> | void;
}

export function WaveSealBar({
	projectId,
	project,
	onSealed,
}: WaveSealBarProps) {
	const [busy, setBusy] = useState(false);
	const [notice, setNotice] = useState<string | null>(null);
	const [errText, setErrText] = useState<string | null>(null);
	const dialogRef = useRef<HTMLDialogElement | null>(null);
	const headingId = useId();

	if (!project) return null;

	const openWaveId = project.open_wave_id ?? null;
	const sealedWaveId = project.latest_sealed_wave_id ?? null;
	const hasVault = Boolean(project.active_vault_ir_rev_id);

	const performSeal = async () => {
		if (!projectId || !openWaveId || busy) return;
		dialogRef.current?.close();
		setBusy(true);
		setErrText(null);
		setNotice(null);
		try {
			const resp = await api.sealWave(projectId, openWaveId);
			setNotice(
				`Wave ${resp.wave_id} sealed (${resp.pinned_count} revisions pinned). Attach new sources or commit ontology changes to open the next wave.`,
			);
			await onSealed?.(resp);
		} catch (err) {
			setErrText(parseProblemDetails(err).detail);
		} finally {
			setBusy(false);
		}
	};

	const openConfirm = () => {
		if (!projectId || !openWaveId || busy) return;
		if (typeof dialogRef.current?.showModal === "function") {
			dialogRef.current.showModal();
		} else {
			void performSeal();
		}
	};

	return (
		<div className="card-subtle stack-xs">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
					<span className="pill mono">
						Open Wave: {openWaveId ?? "None (all sealed)"}
					</span>
					<span className="pill pill-sal mono">
						Latest Sealed: {sealedWaveId ?? "None"}
					</span>
					<TermHint term="seal_wave" />
				</div>
				{openWaveId ? (
					<button
						type="button"
						className="btn btn-primary"
						disabled={busy || !hasVault}
						title={
							hasVault
								? `Seal ${openWaveId}`
								: "Certify a Vault IR revision before sealing this wave."
						}
						onClick={openConfirm}
					>
						{busy ? "Sealing..." : `Seal Wave (${openWaveId})`}
					</button>
				) : (
					<span className="text-sm text-muted">
						All waves sealed — attach new sources or update ontology to open
						Wave N+1.
					</span>
				)}
			</div>
			{notice && <div className="banner text-sm">{notice}</div>}
			{errText && <div className="banner banner-warn text-sm">{errText}</div>}
			<dialog
				ref={dialogRef}
				aria-labelledby={headingId}
				{...({ closedby: "any" } as Record<string, string>)}
			>
				<div className="dialog-panel stack-sm" style={{ maxWidth: 460 }}>
					<h3 id={headingId} className="h2-serif">
						Seal {openWaveId}?
					</h3>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Sealed waves become immutable snapshots. Attaching new sources or
						committing ontology changes later will automatically open Wave N+1.
					</p>
					<div className="row" style={{ justifyContent: "flex-end", gap: 8 }}>
						<button
							type="button"
							className="btn btn-secondary"
							// biome-ignore lint/a11y/noAutofocus: default focus on safe Cancel inside native modal dialog
							autoFocus
							disabled={busy}
							onClick={() => dialogRef.current?.close()}
						>
							Cancel
						</button>
						<button
							type="button"
							className="btn btn-primary"
							disabled={busy}
							onClick={() => void performSeal()}
						>
							{busy ? "Sealing..." : `Confirm Seal (${openWaveId})`}
						</button>
					</div>
				</div>
			</dialog>
		</div>
	);
}
