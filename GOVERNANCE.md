# Project Governance

`nogoo9/open-dv` operates under a transparent, repository-first governance model designed to keep architectural invariants consistent while welcoming external contributors.

## Governance Model

`open-dv` currently uses a **Single-Maintainer Benevolent Dictator** governance model. All technical proposals, design records (`docs/designs/`), bug reports, and pull requests are discussed openly on GitHub (`nogoo9/open-dv`) so decisions and trade-offs remain auditable.

## Roles and Responsibilities

| Role | Current Assignment | Responsibilities |
| :--- | :--- | :--- |
| **Project Lead & Maintainer** | `Eterna2` (`@nogoo9`) | Owns architectural direction (`AGENTS.md`, `DESIGN.md`), PR review and merge authority on `main`, release tagging, manual `pypi` Trusted Publishing deployment approval, and private security advisory triage (`SECURITY.md`). |
| **Contributors** | Open community | Propose improvements via [GitHub Issues](https://github.com/nogoo9/open-dv/issues) and pull requests following [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md), licensed under [Apache License 2.0](LICENSE). |

## Decision-Making & Dispute Resolution

1. **Public Proposal & Consensus First:** Design changes and non-trivial enhancements start with a GitHub Issue or design specification under `docs/designs/` and aim for consensus during open PR/issue review.
2. **Final Arbitration:** When reviewers or contributors disagree and consensus is not reached, the **Project Lead (`Eterna2`)** makes the final documented decision on the thread, referencing the platform's invariants (`AGENTS.md`, `DESIGN.md`, deterministic verifier guarantees, and security boundaries).

## Path to Co-Maintainers & Continuity

Sustained contributors with multiple merged pull requests who demonstrate strong alignment with the 5-layer DAG architecture, test discipline, and security boundaries may be invited by the Project Lead to become **Co-Maintainers** with merge and triage responsibilities, expanding project continuity and bus factor over time.
