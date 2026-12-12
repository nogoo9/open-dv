# Open-DV v2.1.1 Changelog

**Released:** `2026-12-12` · Soundness, grounding isolation, sharded merge, critic verification, and supply-chain hardening release on the `2.1.x` line.

```bash
pip install -U open-dv-py && opendv serve
# Or with uv:
uv tool upgrade open-dv-py
```

## Fixed

- **Cold-Start Glossary Isolation (`_ontology_knowledge_ctx.py`, `GlossaryKnowledgeSource.empty()`):** Unpinned `"arbitrary"` and `"glossary"` projects now initialize an empty zero-term glossary source instead of silently loading the bundled SaaS `example_glossary.yaml` during pre-Phase-A `document_scan` and grounding.
- **Semantic Scan Query-Term Tokenization (`_semantic_scan_helpers.py`):** Multi-word anchor labels are tokenized via `_extract_subtokens()` before calling `expand_query_terms()`, preventing single-character slicing during deterministic table decode.
- **Critic IR Visibility (`_prompt_helpers.py`):** Extended `_compact_ir()` to surface Hub `bkcc_*` and `survivorship_priority`, Link `participant_details`, `driving_hub`, `degenerate_keys`, and `attributes`, plus `reference_tables` and `pit_bridges` (with `hops`) to Gates `V7` and `V8`.
- **Sharded Merge & Frozen Shared-Hub Integrity (`_l1_shard_triage.py`, `_sharding_helpers.py`, `_sharding.py`):** Preserved per-table composite business-key `pk_ord` ordering in `merge_draft_shards()`, established a strict total order in `_SAT_KIND_PRIORITY`, wired `boundary_neighbors_by_shard` halo filtering, and enforced frozen shared-Hub keys via `validate_frozen_shared_hub_keys()`.
- **Post-Steer Gate `V7` Ratchet (`horizon.py`, `_horizon_helpers.py`, `engine.py`, `review.py`):** Re-runs Gate `V7` (`evaluate_v7_and_v6b()`) after `Bucket A` structural rewrites pass deterministic `V1–V6b` checks, tripping `hq-v8-regression` if semantic scores drop below `v7_floor` and propagating updated `v7_verdict` results back to `DVModelingResult`.

## Security & Supply Chain

- Added root [`SECURITY.md`](https://github.com/nogoo9/open-dv/blob/main/SECURITY.md) vulnerability disclosure policy covering the `2.1.x` release line and GitHub Security Advisories reporting.
- Added root [`CONTRIBUTING.md`](https://github.com/nogoo9/open-dv/blob/main/CONTRIBUTING.md) (documenting automated test & CI requirements for new features/fixes) and `.github/ISSUE_TEMPLATE/` bug report & feature request templates.
- Added SHA-pinned [`.github/workflows/scorecard.yml`](https://github.com/nogoo9/open-dv/blob/main/.github/workflows/scorecard.yml) running `ossf/scorecard-action` `v2.6.0` on pushes to `main`, branch-protection updates, and weekly schedules.
- Added live `README.md` shields for PyPI (`open-dv-py`), OpenSSF Scorecard, OpenSSF Best Practices (`#18040`), and CI Semgrep SAST status.
- Added OpenSSF Silver/Gold governance and security posture docs: [`GOVERNANCE.md`](https://github.com/nogoo9/open-dv/blob/main/GOVERNANCE.md), [`CODE_OF_CONDUCT.md`](https://github.com/nogoo9/open-dv/blob/main/CODE_OF_CONDUCT.md), 1-year [`ROADMAP.md`](https://github.com/nogoo9/open-dv/blob/main/ROADMAP.md), [`docs/SECURITY_ASSURANCE.md`](https://github.com/nogoo9/open-dv/blob/main/docs/SECURITY_ASSURANCE.md), SLSA/`SHA256SUMS.txt` release verification in `SECURITY.md`, and Code Review Standards in `CONTRIBUTING.md`.

## Related References

- [Open-DV v2.1.0 Changelog](/blog/v2-1-0-release/)
- [Open-DV v2.0.0 Changelog](/blog/v2-0-0-release/)
- [Open-DV Current System Architecture](/blog/architecture/)
- [Agentic Data Vault 2.0 Modeling (Part 3): Critics & Evolution](/blog/agentic-modeling-critics-and-evolution/)
