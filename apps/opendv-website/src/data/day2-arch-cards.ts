import type { EngineComponentCard } from "./diagram-schema";

export const DAY2_COMPONENTS_A: readonly EngineComponentCard[] = [
	{
		id: "d2-sealer",
		index: 1,
		plainName: "1. Wave Sealer",
		modulePath: "src/opendv/service/ + models/project.py",
		layerBadge: "WAVE CONTRACT",
		summary:
			"Think of taking a cryptographic lockfile snapshot when Wave 1 ships so later teams can only evolve safely.",
		responsibilities: [
			"Records every Hub business key list, Link signature, and Satellite column list in LOCK-W001.",
			"Pins Iceberg column field_id high-water marks and Satellite epochs (epoch=1) so IDs never collide on upgrade.",
			"Freezes Wave 1 behind an immutable revision so Stage 4 Export writes repeatable incremental migrations.",
		],
		guardrail:
			"Guardrail: Once sealed, no agent or user can unlock Wave 1 retroactively or wipe it with cold-start while locks exist.",
		exBadge: "SEAL WAVE 1",
		exInLabel: "INPUT: Certified Wave 1 Vault (Holdings & Securities)",
		exInText:
			"hub_issuer (cusip) | lnk_holding | sat_holding_position\nCols: shares, market_value_usd | High field_id: 14",
		exAction: "↓ Snapshots keys, columns & field IDs",
		exOutLabel: "OUTPUT: Immutable LOCK-W001 Manifest",
		exOutText:
			"locked_hub_bks: { hub_issuer: ['cusip'] }\nlocked_sat_cols: { sat_holding_position: ['shares','val'] }\nhigh_water_mark: { sat_holding_position: 14 }",
		outBadge: "BASELINE SEALED",
		roleAndGuardrail:
			"Locks certified revisions and mints immutable EvolutionLockSpec baselines.",
		exampleInput: "Certified Wave 1 IR",
		exampleAction: "Freezes schema digests and opens Wave 2 delta sandbox.",
		exampleOutput: "Locked LOCK-W001 pin inside project.sqlite.",
		passPath:
			"Establishes the protected contract that every Wave 2 and Wave 3 build must respect.",
		problemPath:
			"Any attempt to compile --cold-start while active locks exist fails immediately (DV-EVO-002 + WAVE_SEALED).",
		techNote:
			"Under the hood: EvolutionLockSpec, LOCK-W001..W00N, iceberg_high_water_marks (Layers 1 & 4).",
		formalSpec: {
			summary: "Computes FreshnessEnvelope via compute_wave_input_provenance.",
			ruleCodes: ["LOCK-W001", "FreshnessEnvelope"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "d2-watch",
		index: 2,
		plainName: "2. Drift Detector",
		modulePath: "src/opendv/service/ + src/opendv/sources/",
		layerBadge: "CHANGE WATCHER",
		summary:
			"Think of git status for your warehouse: it detects new files, new columns in existing CSVs, or edited policy PDFs.",
		responsibilities: [
			"Re-profiles attached files locally (Graph B fingerprints) whenever you add Wave 2 ESG Parquet or Wave 3 EU LEI data.",
			"Flags exact upstream drift reasons ('new column detected', 'custody guide updated') without forcing a full rebuild.",
			"Opens Wave W+1 inheriting Wave W's EvolutionLockSpec and prior certified blueprint automatically.",
		],
		guardrail:
			"Guardrail: Never deletes sealed Wave 1 state—opening Wave 2 preserves LOCK-W001 untouched.",
		exBadge: "DETECT DRIFT",
		exInLabel: "INPUT: Wave 1 Sealed Project + Wave 2 EU/ESG Files",
		exInText:
			"Added: am_esg_stewardship_proxy.parquet\nUpdated: sec_13f_holdings.csv (+sub_advisor_code col)",
		exAction: "↓ Computes Graph B fingerprints & opens Wave 2",
		exOutLabel: "OUTPUT: Drift Summary -> Open Wave 2 Context",
		exOutText:
			"prior_lock: LOCK-W001 | wave_number: 2\ndrift: [NEW_FILE: esg_proxy, NEW_COL: sub_advisor_code]\nstatus: 'Open wave ready for additive synthesis'",
		outBadge: "WAVE 2 OPENED",
		roleAndGuardrail:
			"Detects source schema changes and flags drifted freshness axes cleanly.",
		exampleInput: "wave2_eu_custody_lei_and_drift.parquet attached",
		exampleAction: "Compares live columns against Wave 1 source profiles.",
		exampleOutput: "Flags drifted source_profile axis until reconciled.",
		passPath:
			"Passes both the prior Wave 1 lockfile and the new Wave 2 diff into Component 3 (Additive Planner).",
		problemPath:
			"Surfaces an 'Open wave is stale' banner and rejects stale inline waivers (422 VERIFICATION_GATE_FAILED).",
		techNote:
			"Under the hood: Freshness check, WaveRecord, prior_certified_ir handoff (Layers 2 & 4).",
		formalSpec: {
			summary:
				"Tracks ontology, source_profile, glossary, preferences, settings axes.",
			ruleCodes: ["422 VERIFICATION_GATE_FAILED"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "d2-planner",
		index: 3,
		plainName: "3. Additive Planner",
		modulePath: "src/opendv/modeling/horizon.py",
		layerBadge: "DAY-2 PLANNER",
		summary:
			"Think of a senior engineer designing a zero-downtime DB migration: extend with new tables or EXT Satellites, never break callers.",
		responsibilities: [
			"Instructs the modeling engine with Wave 1's locked entities so existing Hubs, Links, and Satellites stay untouched.",
			"Routes new columns on old tables to companion EXT Satellites (sat_holding_ext_w2, epoch=2) and new IDs to sal_* Links.",
			"Runs V8 Horizon foresight checks (horizon.py) to spot bi-temporal or multi-wave coupling edge cases early.",
		],
		guardrail:
			"Guardrail: Can propose additive extensions and lossless widenings only—never emits DROP or destructive rewrites.",
		exBadge: "ADDITIVE PLAN",
		exInLabel: "INPUT: LOCK-W001 + New sub_advisor_code Column",
		exInText:
			"Locked: sat_holding_position\nNew col: sub_advisor_code on sec_13f_holdings",
		exAction: "↓ Plans companion EXT Satellite instead of ALTER",
		exOutLabel: "OUTPUT: Wave 2 Draft JSON (+W002 Only)",
		exOutText:
			"retained_w1: [hub_filer, hub_issuer, sat_holding_position]\nnew_ext_sat: sat_holding_ext_w2 (extends=sat_holding_position,\n  companion_epoch=2, cols=['sub_advisor_code'])",
		outBadge: "TO LOCK GUARD",
		roleAndGuardrail:
			"Plans new Extensions, Same-As Links, and optional V8 Horizon reviews cleanly.",
		exampleInput: "New Wave 2/3 requirements + LOCK-W001 constraints",
		exampleAction:
			"Suggests EXT companion tables or optional temporal structural upgrades.",
		exampleOutput: "Additive Wave delta IR (+W002 / +W003).",
		passPath:
			"Hands the additive Wave 2 draft to Component 4 (Lock Guard) to verify Wave 1 parity.",
		problemPath:
			"If V8 Horizon finds an ambiguous key bridge or temporal grain choice, raises a confirmation card.",
		techNote:
			"Under the hood: DraftVaultIR wave extension, extends_sat_name, companion_epoch, V8 Horizon (Layer 3).",
		formalSpec: {
			summary:
				"Implements Horizon review (V8) without altering sealed Hub surrogate keys.",
			ruleCodes: ["V8", "EVO-01..08"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
];
