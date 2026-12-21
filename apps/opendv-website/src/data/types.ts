export interface SiteMeta {
	readonly name: string;
	readonly version: string;
	readonly license: string;
	readonly repoUrl: string;
	readonly docsBaseUrl: string;
	readonly heroInstallCmd: string;
	readonly tourDurationSec: number;
}

export interface DocRef {
	readonly id: string;
	readonly label: string;
	readonly path: string;
	readonly topic: string;
}

export type PrimaryRouteKey = "home" | "docs" | "tutorials" | "blog" | "about";

export interface NavLinkSpec {
	readonly label: string;
	readonly target: string;
	readonly routeKey: PrimaryRouteKey;
}

export interface FailureModeCard {
	readonly id: string;
	readonly title: string;
	readonly symptom: string;
	readonly impact: string;
}

export interface LifecyclePillar {
	readonly id: string;
	readonly title: string;
	readonly summary: string;
	readonly href: string;
}

export interface VaultPrimitiveCard {
	readonly id: string;
	readonly roleBadge?: string | undefined;
	readonly title: string;
	readonly plainRole: string;
	readonly sqlPattern: string;
}

export interface DialectTabSample {
	readonly id: string;
	readonly label: string;
	readonly language: string;
	readonly sql: string;
}

export interface LocalGuaranteeCard {
	readonly id: string;
	readonly title: string;
	readonly detail: string;
}
