# Open-DV Security Assurance Case

This document provides the security assurance case for `open-dv`, detailing its security requirements, threat model, trust boundaries, secure design principles, and mitigations against common implementation weaknesses.

---

## 1. Security Requirements & Scope

`open-dv` is a local-first Data Vault 2.0 Workbench, CLI, MCP server, and multi-target SQL compiler. Its core security requirements are:

1. **Loopback-Only Default Exposure:** `opendv serve` binds strictly to loopback (`127.0.0.1:8420`) and fails closed (exit code `40`) on non-loopback hosts unless the operator explicitly opts in via `--allow-remote-unauthenticated`.
2. **Credential Isolation:** External LLM provider API keys reside exclusively in the OS keyring (`KeyringSecretStore`) or scoped runtime environment variables—never in SQLite project databases, YAML ontologies, logs, or exported `.opendv.zip` bundles.
3. **Zero Unverified LLM SQL:** LLM harnesses only propose structured `OntologyDelta` / `VaultSchemaIR` JSON specifications validated by Pydantic `StrictModel` schemas, deterministic Python gates (`L1`, `V1–V8`), in-memory DuckDB probing, and SQLGlot AST emitters.
4. **Pre-LLM PII Isolation:** Potentially sensitive PII spans in structured samples and unstructured documents are detected and masked prior to model prompts, and agent attempts to silently downgrade flagged PII are hard-blocked (`PII_DISMISSAL`).
5. **Bounded & Confined File/Archive Ingestion:** All uploaded files, `.opendv.zip` imports, PDF documents, and workspace pack overrides enforce path confinement, zip-slip protection, MIME allowlists, and strict size/timeout caps.
6. **Verifiable Supply Chain:** Tagged releases publish solely from CI via OIDC Trusted Publishing (PyPI PEP 740) with SHA-256 checksum manifests (`SHA256SUMS.txt`) and SLSA build provenance attestations.

---

## 2. Threat Model

| Threat Actor / Vector | Untrusted Input | Potential Impact |
| :--- | :--- | :--- |
| **Malicious Local Process / Browser Tab** | Forged `Host`, `Origin`, proxy forwarding headers (`X-Forwarded-*`), or CSRF requests to `127.0.0.1:8420` | Unauthorized project creation, secret tampering, or local SSRF/DNS rebinding |
| **Malformed Data / Archives** | CSV, Parquet, Excel, PDF, `.docx`, Markdown, or `.opendv.zip` bundles with path traversal (`../`), zip bombs, or disguised MIME types | Arbitrary file overwrite (zip-slip), memory/disk DoS, or XSS in Workbench |
| **Adversarial / Prompt-Injected Documents or Hallucinating LLM** | Prompt injection embedded in business PDFs/spreadsheets, malformed IR payloads, or attempted raw SQL / PII dismissal | SQL injection in emitted warehouse SQL, unauthorized PII exfiltration to remote LLMs, or broken DV 2.0 invariants |
| **Compromised Dependency or CI Action** | Vulnerable PyPI/Bun packages, mutable third-party GitHub Action tags, or partial release failures | Supply-chain code execution or mismatched GitHub vs. PyPI release artifacts |

---

## 3. Trust Boundaries

```mermaid
flowchart LR
    Browser["Browser / External HTTP Client"] -->|"TB1: Loopback Guard, Host/Origin, CSP, 250 MB Cap"| API["Layer 5 FastAPI (:8420)<br/>src/opendv/api/_security.py"]
    UserFiles["Uploaded Docs / .opendv.zip / Workspace Packs"] -->|"TB2: realpath + startswith, MIME Allowlist, Zip-Slip Check"| Service["Layer 4 Orchestration & Stores<br/>src/opendv/service/, project/"]
    Service -->|"TB3: KeyringSecretStore"| Keyring["OS Keyring (Secrets Isolated)"]
    Service -->|"TB4: find_pii_spans() Redaction"| LLM["External / Local LLM Harness<br/>src/opendv/agents/"]
    LLM -->|"TB5: StrictModel + L1 + V1-V8 + DuckDB + SQLGlot"| Compiler["Verified IR & SQL Emitters<br/>src/opendv/verifier/, storage/"]
```

- **TB1 (Network -> Loopback FastAPI):** Enforced by `LoopbackAndContentTypeMiddleware` in [`src/opendv/api/_security.py`](../src/opendv/api/_security.py). Rejects non-loopback peers when `allow_remote_unauthenticated=False`, rejects proxy forwarding headers, validates `Host` and `Origin` authorities against the bound loopback port, enforces `415` media-type allowlists and `413` `250 MB` (`262_144_000` bytes) body caps, and attaches strict `Content-Security-Policy` headers on HTML responses.
- **TB2 (Untrusted Filesystem / Archive Inputs -> Domain Engines):** Enforced by canonical `os.path.realpath` + `startswith(base_dir + os.sep)` confinement, server filesystem path blocks on remote HTTP requests, safe zip member extraction, and SHA-256 trust digests (`verify_workspace_override_trust()` in [`src/opendv/agents/pack_loader.py`](../src/opendv/agents/pack_loader.py)).
- **TB3 (Application -> OS Keyring):** Secrets are stored outside project state via [`src/opendv/service/secrets.py`](../src/opendv/service/secrets.py) and masked before diagnostic or API responses.
- **TB4 (Local Evidence -> LLM Prompt Context):** Bounded evidence extraction (`<= 48 KiB` blocks) paired with deterministic PII detection (`find_pii_spans()`) prevents raw table dumps and masked PII leakage.
- **TB5 (Probabilistic Agent Output -> Deterministically Emitted SQL):** `StrictModel` validation (`extra="forbid"`), deterministic `L1` / `V1–V8` verification, in-memory `:memory:` DuckDB execution proof, and pure SQLGlot AST construction prevent raw LLM SQL generation.

---

## 4. Argument That Secure Design Principles Are Applied

- **Fail-Safe Defaults & Least Privilege:** `opendv serve` binds to `127.0.0.1` and exits `40` on non-loopback exposure without explicit opt-in; MCP server profiles support `--capability read_only`; GitHub Actions workflows default to `permissions: {}` and grant minimal per-job permissions (`contents: read` except release publication).
- **Complete Mediation & Input Validation:** Every FastAPI route passes through `LoopbackAndContentTypeMiddleware`; every boundary DTO inherits `StrictModel` rejecting unknown fields; every remote HTTP outbound call (`httpx`, provider SDKs) uses system TLS 1.2+ certificate verification by default (zero `verify=False` or `CERT_NONE` occurrences in `src/opendv/`).
- **Defense in Depth:** Even if an agent output passes JSON schema parsing, it must pass deterministic `L1` structural checks, ontology/grounding `V4` gates, adversarial `DuckDBProver` batch tests, and `V1–V8` invariants before emission—where SQLGlot builds parameterized ASTs rather than string-interpolating untrusted values.
- **Economy of Mechanism & DAG Separation:** A CI-enforced 5-layer downward import DAG (`tests/architecture/`) isolates Layer 1 pure contracts/security from Layer 4 orchestration and Layer 5 transport.

---

## 5. Mitigation of Common Implementation Weaknesses

| CWE Category | Concrete Mitigation in `open-dv` | Primary Automated Verification |
| :--- | :--- | :--- |
| **CWE-22 (Path Traversal / Zip-Slip)** | Canonical `os.path.realpath` + `normpath` + `startswith(base_dir + os.sep)` confinement in `pack_loader.py`, `_source_docs.py`, `_discovery_source_ops.py`, bundle importer, and remote filesystem path blocks (`_route_helpers.py`) | CodeQL `py/path-injection` (`0` alerts), Semgrep, `tests/architecture/test_hardening_t14.py` |
| **CWE-79 (XSS) & Missing Headers** | Strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'`) injected by `_security.py`; React JSX auto-escaping | Semgrep `p/typescript`, Playwright E2E CSP tests (`apps/opendv-website/e2e/blog-series.pw.ts`) |
| **CWE-89 (SQL Injection)** | Zero unverified LLM SQL; SQL targets emit deterministically from validated `VaultSchemaIR` via `sqlglot` AST builders | Architecture import gates, `DuckDBProver`, Semgrep `p/python` & `p/security-audit` |
| **CWE-352 / CWE-918 (CSRF / DNS Rebinding / Proxy Spoofing)** | Loopback peer check, strict `Host` & `Origin` host/port matching, proxy forwarding header rejection (`X-Forwarded-*`, `Forwarded`) | `tests/api/` security tests, `tests/architecture/test_hardening_t14.py` |
| **CWE-400 (Unbounded Resource Consumption)** | `MAX_REQUEST_BODY_BYTES = 262_144_000` streaming cap (`413`), `Stage1JobManager` bounded worker queue, `<= 4` MCP `browse_documents` call budget, Windows Job Object subprocess termination | `tests/api/` upload cap tests, `cli_subprocess_base.py` tests |
| **CWE-798 (Credential Exposure)** | `KeyringSecretStore` isolates API keys in OS keyring; exports exclude credentials; pre-LLM PII sanitization (`find_pii_spans()`) | Semgrep secret rules, bundle export tests, CodeQL |
| **CWE-1395 (Vulnerable Dependencies & Unpinned CI)** | Weekly grouped Dependabot (`uv`, `bun`, `github-actions`), CI `pip-audit --no-deps --strict`, `bun audit --prod --audit-level=high`, 40-char SHA-pinned GitHub Actions, OpenSSF Scorecard, SLSA provenance | `.github/workflows/ci.yml`, `scorecard.yml`, `tests/architecture/test_ci_and_wheel_packaging.py` |
