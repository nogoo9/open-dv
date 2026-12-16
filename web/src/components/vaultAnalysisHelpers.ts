import type { CSSProperties, MouseEvent } from "react";
import type { ConstraintSeverity, PillarId, ScoreGrade } from "../api/openapi";

export const PILL_LINK_STYLE: CSSProperties = {
	color: "var(--primary-ink)",
};

export const PILLAR_LABELS: Record<PillarId, string> = {
	structural_purity: "Structural Purity",
	evolution: "Evolution",
	auditability: "Auditability",
	volatility_privacy: "Volatility & Privacy",
	temporal_query: "Temporal & Query",
	verification: "Verification",
};

export const ENTITY_PILLARS: readonly PillarId[] = [
	"structural_purity",
	"evolution",
	"auditability",
	"volatility_privacy",
	"temporal_query",
];

export function fmtScore(val: number): string {
	const rounded = Math.round(val * 10) / 10;
	return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

export function gradePillClass(grade: ScoreGrade): string {
	if (grade === "A" || grade === "B") return "pill-ok";
	if (
		grade === "D" ||
		grade === "F" ||
		grade === "PROVISIONAL_D" ||
		grade === "PROVISIONAL_F" ||
		grade === "INCOMPLETE"
	) {
		return "pill-err";
	}
	return "pill-warn";
}

export function sevPillClass(sev: ConstraintSeverity): string {
	if (sev === "BLOCKER" || sev === "HIGH") return "pill-err";
	if (sev === "MEDIUM") return "pill-warn";
	return "pill-sal";
}

export function entityModelHref(projectId: string, entityName: string): string {
	return `/projects/${encodeURIComponent(projectId)}/vault?tab=model&focus_entity=${encodeURIComponent(entityName)}`;
}

export function readWaveIdFromUrl(urlStr: string): string | undefined {
	return (
		new URL(urlStr || "/", "http://localhost").searchParams.get("wave_id") ||
		undefined
	);
}

export function openEntityInModel(
	e: MouseEvent<HTMLAnchorElement>,
	projectId: string,
	entityName: string,
	navigate: (
		to: string,
		opts?: { replace?: boolean; bypassDirtyGuard?: boolean },
	) => boolean,
	onFocusEntity?: (entityName: string) => void,
): void {
	e.preventDefault();
	if (onFocusEntity) {
		onFocusEntity(entityName);
		return;
	}
	navigate(entityModelHref(projectId, entityName), { bypassDirtyGuard: true });
}
