import type React from "react";
import { DocumentShell } from "../components/Layout";
import { resolveYoutubeMap } from "../lib/youtube";
import { Day2DiagramSection } from "../sections/Day2DiagramSection";
import { HeroSection } from "../sections/HeroSection";
import { OntologyDiagramSection } from "../sections/OntologyDiagramSection";
import { QuickStartSection } from "../sections/QuickStartSection";
import { RiskCompareSection } from "../sections/RiskCompareSection";
import { ScoreSimulatorSection } from "../sections/ScoreSimulatorSection";
import { TargetsSection } from "../sections/TargetsSection";
import { VaultDiagramSection } from "../sections/VaultDiagramSection";
import { WhatsNewSection } from "../sections/WhatsNewSection";
import { WhyOpenDvSection } from "../sections/WhyOpenDvSection";

export function HomePage({
	basePath,
	siteOrigin,
	bare,
}: {
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
	readonly bare?: boolean | undefined;
}): React.JSX.Element {
	const allowYoutube = Boolean(resolveYoutubeMap().intro);
	return (
		<DocumentShell
			title="open-dv — Agentic Data Vault 2.0 Compiler & Lifecycle Manager"
			description="Open-source Apache-2.0 agentic Data Vault 2.0 compiler and lifecycle manager: infer shared ontologies, synthesize 5-zone Data Vaults (Z0-Z4), prove rows in DuckDB, and evolve across waves without ALTER rewrites."
			canonicalPath="/"
			activeRoute="home"
			allowYoutubeCsp={allowYoutube}
			bare={bare}
			{...(basePath !== undefined ? { basePath } : {})}
			{...(siteOrigin !== undefined ? { siteOrigin } : {})}
		>
			<HeroSection {...(basePath !== undefined ? { basePath } : {})} />
			<WhatsNewSection {...(basePath !== undefined ? { basePath } : {})} />
			<WhyOpenDvSection />
			<RiskCompareSection />
			<OntologyDiagramSection
				{...(basePath !== undefined ? { basePath } : {})}
			/>
			<VaultDiagramSection {...(basePath !== undefined ? { basePath } : {})} />
			<ScoreSimulatorSection />
			<Day2DiagramSection {...(basePath !== undefined ? { basePath } : {})} />
			<TargetsSection />
			<QuickStartSection />
		</DocumentShell>
	);
}
