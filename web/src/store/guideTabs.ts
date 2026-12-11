export const GUIDE_TABS = [
	{
		id: "intro",
		label: "Introduction",
		mdFile: "introduction.md",
		jsonFile: "intro.json",
		path: "/guide/intro",
	},
	{
		id: "whitepaper",
		label: "Technical Whitepaper",
		mdFile: "technical-whitepaper.md",
		jsonFile: "whitepaper.json",
		path: "/guide/whitepaper",
	},
	{
		id: "glossary",
		label: "Ontology Glossary",
		mdFile: "ontology-lifecycle-glossary.md",
		jsonFile: "glossary.json",
		path: "/guide/glossary",
	},
] as const;

export type GuideTab = (typeof GUIDE_TABS)[number]["id"];

export const GUIDE_TAB_BY_ID: Readonly<
	Record<GuideTab, (typeof GUIDE_TABS)[number]>
> = {
	intro: GUIDE_TABS[0],
	whitepaper: GUIDE_TABS[1],
	glossary: GUIDE_TABS[2],
};

export function resolveGuideTabFromRoute(
	cleanPath: string,
	queryTab: string | null,
): GuideTab {
	for (const tab of GUIDE_TABS) {
		if (cleanPath === tab.path || queryTab === tab.id) {
			return tab.id;
		}
	}
	return "intro";
}
