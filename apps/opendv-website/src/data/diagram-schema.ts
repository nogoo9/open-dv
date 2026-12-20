export type StepTrack = "tables" | "docs" | "merged";

export interface FormalSpecDisclosure {
	readonly summary: string;
	readonly ruleCodes: readonly string[];
	readonly whitepaperAnchor: string;
}

export interface DiagramViewTab {
	readonly id: string;
	readonly label: string;
}

export interface DiagramArtifactTab {
	readonly id: string;
	readonly label: string;
	readonly badge: string;
	readonly title: string;
	readonly code: string;
}

export interface ColumnTraceOption {
	readonly id: string;
	readonly label: string;
	readonly summary: string;
}

export interface DiagramStep {
	readonly id: string;
	readonly index: number;
	readonly title: string;
	readonly shortDesc: string;
	readonly plainSummary: string;
	readonly track?: StepTrack | undefined;
	readonly activeNodeIds: readonly string[];
	readonly activeEdgeIds: readonly string[];
	readonly codeTag?: string | undefined;
	readonly codeTitle?: string | undefined;
	readonly codeSnippet?: string | undefined;
	readonly defaultArtifact?: string | undefined;
	readonly badges?: readonly string[] | undefined;
	readonly tablePills?: readonly string[] | undefined;
	readonly sampleRows: readonly Record<
		string,
		string | number | boolean | null
	>[];
	readonly formalSpec: FormalSpecDisclosure;
}

export interface DiagramNodeTrace {
	readonly id: string;
	readonly label: string;
	readonly subtitle: string;
	readonly inputFragment: string;
	readonly logicRule: string;
	readonly outputHandoff: string;
	readonly inputBadge?: string | undefined;
	readonly inputTitle?: string | undefined;
	readonly inputCode?: string | undefined;
	readonly inputNote?: string | undefined;
	readonly logicBadge?: string | undefined;
	readonly logicTitle?: string | undefined;
	readonly logicSteps?: readonly string[] | undefined;
	readonly outputBadge?: string | undefined;
	readonly outputTitle?: string | undefined;
	readonly outputCode?: string | undefined;
	readonly gateNote?: string | undefined;
	readonly formalSpec: FormalSpecDisclosure;
}

export interface EngineComponentCard {
	readonly id: string;
	readonly index: number;
	readonly plainName: string;
	readonly modulePath: string;
	readonly roleAndGuardrail: string;
	readonly exampleInput: string;
	readonly exampleAction: string;
	readonly exampleOutput: string;
	readonly passPath: string;
	readonly problemPath: string;
	readonly layerBadge?: string | undefined;
	readonly summary?: string | undefined;
	readonly responsibilities?: readonly string[] | undefined;
	readonly guardrail?: string | undefined;
	readonly exBadge?: string | undefined;
	readonly exInLabel?: string | undefined;
	readonly exInText?: string | undefined;
	readonly exAction?: string | undefined;
	readonly exOutLabel?: string | undefined;
	readonly exOutText?: string | undefined;
	readonly outBadge?: string | undefined;
	readonly techNote?: string | undefined;
	readonly formalSpec: FormalSpecDisclosure;
}

export interface FaultToggleSpec {
	readonly id: string;
	readonly label: string;
	readonly ruleCode: string;
	readonly targetOverlayId: string;
	readonly symptom: string;
	readonly repaired: string;
	readonly proofNote: string;
}

export interface DiagramSectionData {
	readonly id: "ontology" | "vault" | "day2";
	readonly queryKey: "ontology" | "zones" | "wave";
	readonly views: readonly DiagramViewTab[];
	readonly steps: readonly DiagramStep[];
	readonly traces: readonly DiagramNodeTrace[];
	readonly components: readonly EngineComponentCard[];
	readonly faults?: readonly FaultToggleSpec[] | undefined;
	readonly artifacts?: readonly DiagramArtifactTab[] | undefined;
	readonly colTraces?: readonly ColumnTraceOption[] | undefined;
	readonly cleanFaultStatus?: string | undefined;
}

export interface DomainModeSpec {
	readonly id: "fibo" | "glossary" | "arbitrary";
	readonly label: string;
	readonly cliFlag: string;
	readonly summary: string;
}

export interface StorageTargetSpec {
	readonly id: string;
	readonly label: string;
	readonly kind: "sql" | "format";
}

export interface QuickStartModeTab {
	readonly id: "workbench" | "cli" | "mcp" | "skills";
	readonly label: string;
	readonly summary: string;
	readonly commands: readonly string[];
	readonly starterPrompts?: readonly string[] | undefined;
}

export interface WhatsNewCard {
	readonly id: string;
	readonly badge: string;
	readonly title: string;
	readonly summary: string;
	readonly href: string;
	readonly ctaLabel: string;
}

export interface VideoChapterCue {
	readonly id: string;
	readonly number: number;
	readonly timestamp: string;
	readonly startSec: number;
	readonly endSec: number;
	readonly title: string;
	readonly summary: string;
	readonly transcript: string;
}

export interface VideoChaptersManifest {
	readonly intro: readonly VideoChapterCue[];
	readonly walkthrough: readonly VideoChapterCue[];
}

export interface WalkthroughHighlight {
	readonly id: string;
	readonly stage: string;
	readonly title: string;
	readonly webpPath: string;
	readonly width: number;
	readonly height: number;
	readonly alt: string;
	readonly summary: string;
}

export interface TutorialBeat {
	readonly id: string;
	readonly label: string;
	readonly timestamp: string;
	readonly startSec: number;
	readonly endSec: number;
	readonly narration: string;
	readonly zoomTitle: string | null;
}

export interface TutorialItem {
	readonly id: string;
	readonly number: number;
	readonly stageLabel: string;
	readonly title: string;
	readonly summary: string;
	readonly durationLabel: string;
	readonly durationSec: number;
	readonly keyMetric: string;
	readonly routeHint: string;
	readonly videoPath: string;
	readonly posterPath: string;
	readonly vttPath: string;
	readonly srtPath: string;
	readonly interactions: readonly string[];
	readonly outputAnalysis: readonly string[];
	readonly beats: readonly TutorialBeat[];
}
