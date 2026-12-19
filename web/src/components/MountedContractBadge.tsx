import type {
	MountEmissionMode,
	MountedContractSummaryResp,
} from "../api/openapi";

export function formatMountedBadgeLabel(
	upstreamProjectId: string,
	upstreamWaveNumber: number,
): string {
	return `Mounted · ${upstreamProjectId}@W${String(upstreamWaveNumber).padStart(3, "0")}`;
}

export interface MountedContractBadgeProps {
	upstreamProjectId: string;
	upstreamWaveNumber: number;
	mountRole?: MountEmissionMode | null;
}

export function MountedContractBadge({
	upstreamProjectId,
	upstreamWaveNumber,
	mountRole,
}: MountedContractBadgeProps) {
	const label = formatMountedBadgeLabel(upstreamProjectId, upstreamWaveNumber);
	const lockTooltip =
		mountRole === "HUB_FEEDER"
			? "Read-only upstream Hub contract (HUB_FEEDER: local feeder DML only; DDL owned upstream)."
			: "Read-only mounted upstream contract (EXTERNAL_READ_ONLY: edit-locked to upstream epoch).";
	return (
		<span className="row" style={{ gap: 4, display: "inline-flex" }}>
			<span
				role="note"
				className="pill pill-sal mono"
				title={lockTooltip}
				aria-label={`${label} (${lockTooltip})`}
			>
				{label}
				<span className="visually-hidden"> — {lockTooltip}</span>
			</span>
			{mountRole && (
				<span
					role="note"
					className="pill mono"
					title={lockTooltip}
					aria-label={`Mount role ${mountRole}`}
				>
					{mountRole}
				</span>
			)}
		</span>
	);
}

export interface UpstreamWaveBannerProps {
	mounts: MountedContractSummaryResp[];
	busy?: boolean;
	onUpgrade: (entityName?: string) => void;
}

export function UpstreamWaveBanner({
	mounts,
	busy = false,
	onUpgrade,
}: UpstreamWaveBannerProps) {
	const upgradable = mounts.filter(
		(m) =>
			m.advisories?.includes("UPSTREAM_WAVE_AVAILABLE") ||
			(m.available_epoch != null && m.available_epoch > m.contract_epoch),
	);
	if (upgradable.length === 0) return null;
	const hasBreaking = upgradable.some((m) => m.is_breaking_upgrade);
	return (
		<section
			aria-label="Upstream Wave Updates"
			className={
				hasBreaking
					? "banner banner-danger stack-xs"
					: "banner banner-warn stack-xs"
			}
		>
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<span role="status" aria-live="polite">
					<strong className="mono">UPSTREAM_WAVE_AVAILABLE:</strong>{" "}
					{upgradable.length} mounted upstream contract(s) have a newer epoch
					available.
				</span>
				<button
					type="button"
					className="btn btn-primary btn-sm"
					disabled={busy}
					onClick={() => onUpgrade()}
				>
					{busy ? "Upgrading..." : "Upgrade All Mounts"}
				</button>
			</div>
			<div className="stack-xs">
				{upgradable.map((m) => (
					<div
						key={`${m.upstream_project_id}:${m.entity_name}`}
						className="row-between text-xs mono"
						style={{ flexWrap: "wrap", gap: 6 }}
					>
						<span>
							{m.entity_name} ({m.upstream_project_id} · epoch{" "}
							{m.contract_epoch} → {m.available_epoch ?? "?"} · {m.mount_role})
							{m.is_breaking_upgrade ? " [BREAKING]" : ""}
						</span>
						<button
							type="button"
							className="btn btn-sm"
							disabled={busy}
							onClick={() => onUpgrade(m.entity_name)}
						>
							Upgrade {m.entity_name}
						</button>
					</div>
				))}
			</div>
		</section>
	);
}
