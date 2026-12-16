import type { PillarId } from "../api/openapi";
import type { TermKey } from "./termGlossary";

export const PILLAR_TERM_KEYS: Record<PillarId, TermKey> = {
	structural_purity: "pillar_structural_purity",
	evolution: "pillar_evolution",
	auditability: "pillar_auditability",
	volatility_privacy: "pillar_volatility_privacy",
	temporal_query: "pillar_temporal_query",
	verification: "pillar_verification",
};

export interface PillarExplainerCopy {
	whyItMatters: string;
	howItsScored: string;
}

export const PILLAR_EXPLAINERS: Record<PillarId, PillarExplainerCopy> = {
	structural_purity: {
		whyItMatters:
			"Keeping business IDs (Hubs), relationships (Links), and descriptions (Satellites) cleanly separated keeps analytics joins predictable and avoids costly table rewrites later.",
		howItsScored:
			"Starts at 100 across owned entities and deducts once per distinct structural issue (Blocker -25, High -15, Medium -8, Low -3). Contributes 25% of the overall score.",
	},
	evolution: {
		whyItMatters:
			"Durable natural keys and non-breaking extension tables let future systems plug into your warehouse without invalidating historical data or reports.",
		howItsScored:
			"Starts at 100 across Hubs, Links, and Satellites, deducting once per key-durability or evolution issue (Blocker -25, High -15, Medium -8, Low -3). Contributes 25% of the overall score.",
	},
	auditability: {
		whyItMatters:
			"Preserving full change history, source record tags, and load timestamps lets teams trace any number back to its origin for audits and debugging.",
		howItsScored:
			"Starts at 100 across Satellites and Reference tables, deducting once per missing lineage or audit-trail safeguard. Contributes 15% of the overall score.",
	},
	volatility_privacy: {
		whyItMatters:
			"Separating fast-changing fields and personal data (PII) from slow core attributes prevents table bloat and makes privacy masking or deletion straightforward.",
		howItsScored:
			"Starts at 100 across Satellites, deducting when mixed update speeds or unisolated PII columns raise storage churn or privacy risk. Contributes 15% of the overall score.",
	},
	temporal_query: {
		whyItMatters:
			'Point-in-Time (PIT) helpers and clean effective-date tracking keep "as-of" historical queries accurate and prevent slow multi-Satellite join fan-outs.',
		howItsScored:
			"Starts at 100 across time-tracked entities and mart views, deducting for bitemporal gaps or missing PIT query helpers. Contributes 10% of the overall score.",
	},
	verification: {
		whyItMatters:
			"Confirms the generated warehouse works on real SQL and data—not just on paper—before teams rely on it downstream.",
		howItsScored:
			"Vault-wide weighted pass rate (not per entity): symbolic rules 70%, DuckDB sample-row SQL proofs 20%, and Horizon V8 review 10%. Contributes 10% of the overall score.",
	},
};

export function VaultScoreHowItWorks() {
	return (
		<details className="card-subtle">
			<summary className="field-label" style={{ cursor: "pointer" }}>
				How is Model Quality Score calculated &amp; why does it matter?
			</summary>
			<div className="stack-xs text-sm" style={{ marginTop: 8 }}>
				<p style={{ margin: 0 }}>
					<strong>Why it matters:</strong> Think of this as a pre-release health
					check (0–100, Grades A–F) showing how easy your Data Vault will be to
					query, audit, and extend as new data arrives. It is{" "}
					<strong>advisory only</strong> and never blocks sealing a wave.
				</p>
				<p style={{ margin: 0 }}>
					<strong>How the score works:</strong> It combines six weighted pillars
					— Structural Purity (25%), Evolution (25%), Auditability (15%),
					Volatility &amp; Privacy (15%), Temporal &amp; Query (10%), and
					Verification (10%). Each entity-based pillar starts at 100 and
					subtracts points once per unique root cause (Blocker -25, High -15,
					Medium -8, Low -3).
				</p>
				<p style={{ margin: 0 }}>
					<strong>Grades, caps &amp; coverage:</strong> Grades map to A ≥ 90, B
					≥ 80, C ≥ 70, D ≥ 60, F &lt; 60. Any unwaived Blocker caps the overall
					score at <strong>74</strong>. Input Coverage weights Profiles (30%),
					Ontology (30%), Symbolic Verifier (25%), V6 Prover (10%), and V8
					Horizon (5%): below 80% marks the grade <code>PROVISIONAL</code>, and
					below 50% marks it <code>INCOMPLETE</code>. Waived or accepted items
					remove active deductions—use <strong>Compare Raw</strong> to view the
					unwaived score.
				</p>
			</div>
		</details>
	);
}

export function VaultPillarExplainer({ pillar }: { pillar: PillarId }) {
	const copy = PILLAR_EXPLAINERS[pillar];
	return (
		<details style={{ marginTop: 2 }}>
			<summary className="text-sm text-muted" style={{ cursor: "pointer" }}>
				Why this matters &amp; how it&apos;s scored
			</summary>
			<div className="stack-xs text-sm" style={{ marginTop: 6 }}>
				<p style={{ margin: 0 }}>
					<strong>Why it matters:</strong> {copy.whyItMatters}
				</p>
				<p style={{ margin: 0 }}>
					<strong>How it&apos;s scored:</strong> {copy.howItsScored}
				</p>
			</div>
		</details>
	);
}
