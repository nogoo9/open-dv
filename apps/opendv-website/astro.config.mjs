import react from "@astrojs/react";
import sitemap from "@astrojs/sitemap";
import starlight from "@astrojs/starlight";
import { defineConfig } from "astro/config";

const rawBase = (process.env.OPENDV_SITE_BASE_PATH ?? "").trim();
const normalizedBase =
	rawBase === "" || rawBase === "/"
		? ""
		: `/${rawBase.replace(/^\/+|\/+$/g, "")}`;
const siteOrigin = (
	process.env.OPENDV_SITE_ORIGIN ?? "https://opendv.nogoo9.xyz"
).replace(/\/+$/, "");

export default defineConfig({
	site: siteOrigin,
	...(normalizedBase ? { base: normalizedBase } : {}),
	output: "static",
	trailingSlash: "always",
	integrations: [
		react(),
		starlight({
			title: "open-dv",
			favicon: "/favicon.svg",
			disable404Route: true,
			description:
				"Open-source Apache-2.0 agentic Data Vault 2.0 compiler and lifecycle manager: infer shared ontologies, synthesize 5-zone Data Vaults (Z0-Z4), prove rows in DuckDB, and evolve across waves without ALTER rewrites.",
			customCss: ["./src/styles/theme.css"],
			components: {
				SocialIcons: "./src/components/StarlightSocialIcons.astro",
			},
			social: [
				{
					icon: "github",
					label: "GitHub",
					href: "https://github.com/nogoo9/open-dv",
				},
			],
			head: [
				{
					tag: "style",
					content: [
						`@font-face{font-family:"Instrument Serif";font-style:normal;font-weight:400;font-display:swap;src:url("${normalizedBase}/fonts/instrument-serif-latin.woff2") format("woff2");}`,
						`@font-face{font-family:"Instrument Serif";font-style:italic;font-weight:400;font-display:swap;src:url("${normalizedBase}/fonts/instrument-serif-italic-latin.woff2") format("woff2");}`,
						`@font-face{font-family:"DM Sans";font-style:normal;font-weight:400 700;font-display:swap;src:url("${normalizedBase}/fonts/dm-sans-latin.woff2") format("woff2");}`,
						`@font-face{font-family:"JetBrains Mono";font-style:normal;font-weight:400 700;font-display:swap;src:url("${normalizedBase}/fonts/jetbrains-mono-latin.woff2") format("woff2");}`,
					].join(""),
				},
				{
					tag: "link",
					attrs: {
						rel: "alternate",
						type: "application/rss+xml",
						title: "Open-DV Engineering Blog",
						href: `${normalizedBase}/blog/rss.xml`,
					},
				},
			],
			sidebar: [
				{
					label: "Guides",
					items: [
						{ label: "Introduction", slug: "guides/introduction" },
						{
							label: "Ontology Lifecycle & Glossary",
							slug: "guides/ontology-lifecycle-glossary",
						},
						{
							label: "Technical Whitepaper",
							slug: "guides/technical-whitepaper",
						},
						{
							label: "4-Stage Workbench UX & Scenarios",
							slug: "guides/workbench-ux",
						},
						{
							label: "Discovery, Grounding & Evolution",
							slug: "guides/discovery-and-evolution",
						},
						{
							label: "Enterprise DV 2.0 & CEGAR Loops",
							slug: "guides/enterprise-modeling",
						},
					],
				},
				{
					label: "Components",
					items: [
						{
							label: "Project Store",
							items: [
								{ label: "Overview", slug: "components/project" },
								{ label: "User Guide", slug: "components/project/user-guide" },
							],
						},
						{
							label: "Grounding",
							items: [
								{ label: "Overview", slug: "components/grounding" },
								{
									label: "User Guide",
									slug: "components/grounding/user-guide",
								},
							],
						},
						{
							label: "Parsing",
							items: [
								{ label: "Overview", slug: "components/parsing" },
								{ label: "User Guide", slug: "components/parsing/user-guide" },
							],
						},
						{
							label: "Modeling",
							items: [
								{ label: "Overview", slug: "components/modeling" },
								{
									label: "User Guide",
									slug: "components/modeling/user-guide",
								},
							],
						},
						{
							label: "Constraints",
							items: [
								{ label: "Overview", slug: "components/constraints" },
								{
									label: "User Guide",
									slug: "components/constraints/user-guide",
								},
							],
						},
						{
							label: "Scoring",
							items: [
								{ label: "Overview", slug: "components/scoring" },
								{ label: "User Guide", slug: "components/scoring/user-guide" },
							],
						},
						{
							label: "Conformance",
							items: [
								{ label: "Overview", slug: "components/conformance" },
								{
									label: "User Guide",
									slug: "components/conformance/user-guide",
								},
							],
						},
					],
				},
				{
					label: "Reference & Architecture",
					items: [
						{ label: "CLI & MCP Reference", slug: "reference/cli" },
						{
							label: "DV 2.0 Agent Reference Guide",
							slug: "reference/dv2-agent-guide",
						},
						{ label: "Architecture Overview", slug: "architecture/overview" },
						{ label: "Product Changelog", slug: "architecture/changelog" },
						{
							label: "Engineering Changelog",
							slug: "architecture/engineering-changelog",
						},
					],
				},
			],
		}),
		sitemap({
			filter: (page) =>
				!page.includes("/guide/") && !page.includes("/walkthrough/"),
		}),
	],
});
