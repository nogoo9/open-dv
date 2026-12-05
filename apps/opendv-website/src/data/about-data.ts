export interface TeamMember {
	readonly id: string;
	readonly name: string;
	readonly role: string;
	readonly description: string;
	readonly avatarPath: string;
	readonly avatarAlt: string;
	readonly isOfficialLogo?: boolean | undefined;
	readonly isMemorial?: boolean | undefined;
}

export interface TeamDivision {
	readonly id: string;
	readonly title: string;
	readonly subtitle: string;
	readonly members: readonly TeamMember[];
}

export const ABOUT_HERO = {
	eyebrow: "About · The Open-DV Collective",
	title: "The team behind open-dv",
	lede: "13 cats. 2 humans. 3 AI agents. One mission: cryptographic lineage and mathematically proven Data Vault 2.0 across every wave.",
} as const;

export const TEAM_DIVISIONS: readonly TeamDivision[] = [
	{
		id: "feline-division",
		title: "Feline Division",
		subtitle:
			"Executive oversight, key-discipline morale, and zero-tolerance snack and litterbox auditing.",
		members: [
			{
				id: "bibi",
				name: "BIBI",
				role: "Chief Toilet Officer",
				description:
					"A plump tuxedo gentleman who treats the litterbox like a Michelin-starred restroom. Inspects every grain. Curious about everything, suspicious of nothing.",
				avatarPath: "/images/team/bibi.webp",
				avatarAlt: "BIBI portrait",
			},
			{
				id: "doidoi",
				name: "DOIDOI",
				role: "Chief Food Officer",
				description:
					"An absolute unit of a ginger tuxedo. Believes every meeting should be catered. Universally adored — hard to say no to a face that wide. Brother to Bibi.",
				avatarPath: "/images/team/doidoi.webp",
				avatarAlt: "DOIDOI portrait",
			},
			{
				id: "meimei",
				name: "MEIMEI",
				role: "Head of Security",
				description:
					"Elegant white calico with mismatched ear patches — one black, one brown. Vanishes at the first sign of strangers. Married the CFO; unclear how.",
				avatarPath: "/images/team/meimei.webp",
				avatarAlt: "MEIMEI portrait",
			},
			{
				id: "luilui",
				name: "LUILUI",
				role: "Head of Public Relations",
				description:
					"Dark grey tabby with British Shorthair vibes. The eldest, but you'd never know — still acts like it's her first day. Will headbutt any human within range.",
				avatarPath: "/images/team/luilui.webp",
				avatarAlt: "LUILUI portrait",
			},
			{
				id: "momo",
				name: "MOMO",
				role: "FX Specialist (Food Xpert)",
				description:
					"Brown tabby with eyes that could launch a thousand ships. Certified gorgeous. Certified round. Reports directly to the CFO on all snack-related policy.",
				avatarPath: "/images/team/momo.webp",
				avatarAlt: "MOMO portrait",
			},
			{
				id: "fatfat",
				name: "FATFAT",
				role: "Intern (Emeritus)",
				description:
					"Tiny grey tabby in an oversized orange hoodie. Once attached, could not be removed without professional assistance. Now velcroed to a star.",
				avatarPath: "/images/team/fatfat.webp",
				avatarAlt: "FATFAT portrait",
				isMemorial: true,
			},
			{
				id: "feowmei",
				name: "FEOWMEI",
				role: "Founding Intern (Emeritus)",
				description:
					"The very first hire — a tiny grey tabby with a red ribbon and a heart ten sizes too big. Started the whole thing. Now running QA from above.",
				avatarPath: "/images/team/feowmei.webp",
				avatarAlt: "FEOWMEI portrait",
				isMemorial: true,
			},
			{
				id: "heibai",
				name: "HEIBAI",
				role: "Head of Binary Operations",
				description:
					"Fluffy black-and-white philosopher. Everything was a yes or a no, a zero or a one. No grey areas — ironic, given the fur.",
				avatarPath: "/images/team/heibai.webp",
				avatarAlt: "HEIBAI portrait",
				isMemorial: true,
			},
			{
				id: "keaton",
				name: "KEATON",
				role: "QA Tester",
				description:
					"Small, round, and aerodynamically questionable. Brown tabby who found every bug by literally rolling onto it. Spherical, thorough, legendary.",
				avatarPath: "/images/team/keaton.webp",
				avatarAlt: "KEATON portrait",
				isMemorial: true,
			},
			{
				id: "greedy",
				name: "GREEDY",
				role: "Head of Acquisitions",
				description:
					"Big dark grey tabby with a name that was also a mission statement. If it fit in a bowl, it was his. If it didn't, he'd try anyway.",
				avatarPath: "/images/team/greedy.webp",
				avatarAlt: "GREEDY portrait",
				isMemorial: true,
			},
			{
				id: "tonton",
				name: "TONTON",
				role: "Head of Diplomacy",
				description:
					"Big dark grey tabby. Zero teeth, maximum charisma. Tongue permanently deployed. Resolved every conflict through weaponized bleps.",
				avatarPath: "/images/team/tonton.webp",
				avatarAlt: "TONTON portrait",
				isMemorial: true,
			},
		],
	},
	{
		id: "human-division",
		title: "Human Division",
		subtitle:
			"Trusted operators keeping kibble bowls full, keys rotated in the OS keyring, and tests green.",
		members: [
			{
				id: "fatdoi",
				name: "FATDOI",
				role: "Corporate Slave Driver",
				description:
					"The manager. Delegates all critical decisions to the cats, then takes credit. Cracks the whip so the felines don't have to lift a paw.",
				avatarPath: "/images/team/fatdoi.webp",
				avatarAlt: "FATDOI portrait",
			},
			{
				id: "eterna2",
				name: "ETERNA2",
				role: "Corporate Slave",
				description:
					"Opens cans. Cleans boxes. Occasionally writes code between feeding schedules. The cats tolerate his presence.",
				avatarPath: "/images/team/eterna2.webp",
				avatarAlt: "ETERNA2 portrait",
			},
		],
	},
	{
		id: "ai-agents-division",
		title: "AI Agents Division",
		subtitle:
			"The model harnesses powering Graph A ontology grounding, 3-Loop CEGAR proposals, and Horizon Critic reasoning.",
		members: [
			{
				id: "gemini",
				name: "GEMINI",
				role: "Four-Pointed Sparkle Engine",
				description:
					"Google's four-pointed star model family. Processes high-context schemas, voice synthesis, and test-driven Data Vault synthesis.",
				avatarPath: "/images/team/gemini-logo.svg",
				avatarAlt: "Google Gemini official logo",
				isOfficialLogo: true,
			},
			{
				id: "claude",
				name: "CLAUDE",
				role: "Radiant Pinwheel Synthesizer",
				description:
					"Anthropic's organic starburst architect. Grounds domain glossaries, verifies subtle semantic edge cases, and drafts typed Vault IR.",
				avatarPath: "/images/team/claude-logo.svg",
				avatarAlt: "Anthropic Claude official logo",
				isOfficialLogo: true,
			},
			{
				id: "antigravity",
				name: "ANTI-GRAVITY",
				role: "The Zero-G Monolith",
				description:
					"Google Antigravity's agentic workspace engine. Orchestrates multi-agent builds, browser validation, and automated verification harnesses.",
				avatarPath: "/images/team/antigravity-logo.svg",
				avatarAlt: "Google Antigravity official logo",
				isOfficialLogo: true,
			},
		],
	},
	{
		id: "alumni-network",
		title: "Alumni Network",
		subtitle:
			"Former feline fellows now overseeing distributed households across other territories.",
		members: [
			{
				id: "whisky",
				name: "WHISKY",
				role: "Travelling Consultant",
				description:
					"Stocky pure white cat. Did a brief stint with the collective before his new purrant whisked him off to see the world. Sends postcards. Probably.",
				avatarPath: "/images/team/whisky.webp",
				avatarAlt: "WHISKY portrait",
			},
			{
				id: "tangyuan",
				name: "TANGYUAN",
				role: "Former Kitten-in-Residence",
				description:
					"Young white kitten with black ears and three distinct spots on his flank. A tiny fluffball who melted hearts before growing into his territorial duties elsewhere.",
				avatarPath: "/images/team/tangyuan.webp",
				avatarAlt: "TANGYUAN portrait",
			},
		],
	},
];
