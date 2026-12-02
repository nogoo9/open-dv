import { useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ProjectState, WaveSealResp } from "../api/openapi";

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

	if (!project) return null;

	const openWaveId = project.open_wave_id ?? null;
	const sealedWaveId = project.latest_sealed_wave_id ?? null;
	const hasVault = Boolean(project.active_vault_ir_rev_id);

	const handleSeal = async () => {
		if (!projectId || !openWaveId || busy) return;
		if (
			typeof window !== "undefined" &&
			typeof window.confirm === "function" &&
			!window.confirm(
				`Seal ${openWaveId}? Sealed waves become immutable; adding new sources or updating ontology will open the next wave.`,
			)
		) {
			return;
		}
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
						onClick={() => void handleSeal()}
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
		</div>
	);
}
