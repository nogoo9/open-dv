import { useId, useRef, useState } from "react";
import {
	api,
	buildSourceInspectReq,
	createProblemDetails,
	parseProblemDetails,
} from "../api/client";
import type {
	ConnectorConfigPayload,
	ProblemDetails,
	SecretSummary,
	WorkspaceSettings,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { RemediationList } from "./RemediationList";

export const KNOWN_PROVIDER_SECRET_KEYS = [
	"ANTHROPIC_API_KEY",
	"GEMINI_API_KEY",
	"GOOGLE_API_KEY",
] as const;

const KNOWN_SECRET_HINTS: Record<string, string> = {
	ANTHROPIC_API_KEY: "Claude SDK key (when stored, overrides claude-cli login)",
	GEMINI_API_KEY: "Gemini SDK primary API key",
	GOOGLE_API_KEY: "Gemini SDK fallback API key",
};

export interface SettingsSecretsTabProps {
	draft: WorkspaceSettings;
	secrets: SecretSummary[];
	onRefreshSecrets: () => Promise<void>;
	onChangeDraft: (next: WorkspaceSettings) => void;
}

export function SettingsSecretsTab({
	draft,
	secrets,
	onRefreshSecrets,
	onChangeDraft,
}: SettingsSecretsTabProps) {
	const setLastProblem = useProjectStore((s) => s.setLastProblem);
	const announce = useProjectStore((s) => s.announce);
	const secretKeyListId = useId();
	const valInputRef = useRef<HTMLInputElement>(null);

	const [secretKey, setSecretKey] = useState("");
	const [secretVal, setSecretVal] = useState("");
	const [secretNotice, setSecretNotice] = useState<string | null>(null);
	const [profName, setProfName] = useState("");
	const [profAdapter, setProfAdapter] = useState("databricks_uc");
	const [profUri, setProfUri] = useState("");
	const [profSecretRef, setProfSecretRef] = useState("");
	const [testOk, setTestOk] = useState<string | null>(null);
	const [testProblem, setTestProblem] = useState<ProblemDetails | null>(null);
	const [busy, setBusy] = useState(false);

	const byKey = new Map(secrets.map((s) => [s.key, s]));
	const knownSet = new Set<string>(KNOWN_PROVIDER_SECRET_KEYS);
	const orderedSecrets: SecretSummary[] = [
		...KNOWN_PROVIDER_SECRET_KEYS.map(
			(key): SecretSummary =>
				byKey.get(key) ?? { key, present: false, backend: "unset" },
		),
		...secrets.filter((s) => !knownSet.has(s.key)),
	];

	const trimmedKey = secretKey.trim();
	const existingSecret = orderedSecrets.find((s) => s.key === trimmedKey);
	const isUpdatingStored = Boolean(
		existingSecret?.present && existingSecret.backend !== "env",
	);

	const saveSecret = async (e: React.FormEvent) => {
		e.preventDefault();
		const cleanKey = secretKey.trim();
		if (!cleanKey || !secretVal || busy) return;
		setBusy(true);
		setSecretNotice(null);
		try {
			await api.postSecret({ key: cleanKey, value: secretVal });
			setSecretKey("");
			setSecretVal("");
			await onRefreshSecrets();
			setSecretNotice(`Set ${cleanKey}`);
			announce("polite", `Set secret ${cleanKey}`);
		} catch (err) {
			setLastProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const removeSecret = async (key: string) => {
		if (busy) return;
		setBusy(true);
		setSecretNotice(null);
		try {
			await api.deleteSecret(key);
			await onRefreshSecrets();
			setSecretNotice(`Unset ${key}`);
			announce("polite", `Unset secret ${key}`);
		} catch (err) {
			setLastProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const selectKeyToEdit = (key: string) => {
		setSecretKey(key);
		setSecretVal("");
		valInputRef.current?.focus();
	};

	const addProfile = (e: React.FormEvent) => {
		e.preventDefault();
		if (!profName.trim() || !profUri.trim()) return;
		const payload: ConnectorConfigPayload = {
			adapter_id: profAdapter,
			display_name: profName.trim(),
			uri_or_path: profUri.trim(),
			options: {},
			secret_refs: profSecretRef
				.split(",")
				.map((s) => s.trim())
				.filter(Boolean),
			profile_timeout_seconds: 30,
		};
		onChangeDraft({
			...draft,
			connection_profiles: {
				...(draft.connection_profiles ?? {}),
				[profName.trim()]: payload,
			},
		});
		setProfName("");
		setProfUri("");
		setProfSecretRef("");
	};

	const testProfile = async (name: string, p: ConnectorConfigPayload) => {
		setBusy(true);
		setTestOk(null);
		setTestProblem(null);
		try {
			if (
				p.adapter_id !== "databricks_uc" &&
				(p.secret_refs ?? []).length > 0
			) {
				const refs = p.secret_refs ?? [];
				const refSet = new Set(refs);
				const checked = await api.listSecrets(refs);
				const missing = checked
					.filter((s) => refSet.has(s.key) && !s.present)
					.map((s) => s.key);
				if (missing.length > 0) {
					setTestProblem(
						createProblemDetails(
							"NEEDS_LOCAL_SECRET_BINDING",
							`Missing secret(s) for ${name}: ${missing.join(", ")}`,
						),
					);
					return;
				}
			}
			const req = buildSourceInspectReq({
				kind: p.adapter_id,
				uri_or_path: p.uri_or_path,
				options: p.options,
				secret_refs: p.secret_refs,
			});
			const prof = await api.inspectSource(req);
			setTestOk(
				`Connected ${name}: ${prof.table_count} table(s) discovered (fingerprint ${prof.schema_fingerprint.slice(0, 10)}).`,
			);
		} catch (err) {
			setTestProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const profiles = Object.entries(draft.connection_profiles ?? {});

	return (
		<div className="stack-md">
			<div className="banner row-between">
				<div>
					<strong>Secret Backend:</strong>{" "}
					<span className="pill mono">{draft.secret_backend}</span> ·{" "}
					<span>
						User-Global credential store under{" "}
						<code>&lt;OS_USER_STATE&gt;/opendv/</code> (shared across
						workspaces).
					</span>
				</div>
				<div className="row">
					<label className="row text-sm">
						<span>Backend:</span>
						<select
							className="select"
							aria-label="Secret Backend"
							style={{ width: "auto" }}
							value={draft.secret_backend}
							onChange={(e) =>
								onChangeDraft({
									...draft,
									secret_backend: e.target
										.value as WorkspaceSettings["secret_backend"],
								})
							}
						>
							<option value="keyring">keyring</option>
							<option value="user_state_file">user_state_file</option>
						</select>
					</label>
					<label className="row text-sm">
						<span>Precedence:</span>
						<select
							className="select"
							style={{ width: "auto" }}
							value={draft.secret_precedence}
							onChange={(e) =>
								onChangeDraft({
									...draft,
									secret_precedence: e.target
										.value as WorkspaceSettings["secret_precedence"],
								})
							}
						>
							<option value="store_first">store_first (Store &gt; Env)</option>
							<option value="env_first">env_first</option>
						</select>
					</label>
				</div>
			</div>

			{secretNotice && (
				<output className="banner banner-ok">{secretNotice}</output>
			)}
			{testOk && <output className="banner banner-ok">{testOk}</output>}
			{testProblem && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>{testProblem.title}</strong> ({testProblem.error_code}):{" "}
						{testProblem.detail}
					</div>
					<RemediationList remediation={testProblem.remediation} />
				</div>
			)}

			<div className="split-grid">
				<section className="card-subtle stack-sm">
					<h2 className="h2-serif">Write-Only Secrets Store</h2>
					<datalist id={secretKeyListId}>
						{KNOWN_PROVIDER_SECRET_KEYS.map((key) => (
							<option key={key} value={key} />
						))}
						<option value="DATABRICKS_TOKEN" />
					</datalist>
					<form className="stack-sm" onSubmit={saveSecret}>
						<div className="grid-2">
							<input
								type="text"
								list={secretKeyListId}
								className="input mono"
								aria-label="Secret key"
								placeholder="Secret key (e.g. ANTHROPIC_API_KEY)"
								value={secretKey}
								onChange={(e) => setSecretKey(e.target.value)}
							/>
							<input
								ref={valInputRef}
								type="password"
								className="input"
								aria-label="Secret value"
								placeholder="Write-only secret value"
								value={secretVal}
								onChange={(e) => setSecretVal(e.target.value)}
							/>
						</div>
						<button
							type="submit"
							className="btn btn-primary btn-sm"
							disabled={busy || !trimmedKey || !secretVal}
						>
							{isUpdatingStored ? "Update Secret" : "Set Secret"}
						</button>
					</form>

					<div className="stack-sm">
						{orderedSecrets.map((sec) => {
							const hint = KNOWN_SECRET_HINTS[sec.key];
							const isStored = sec.present && sec.backend !== "env";
							const pillTone = isStored
								? "pill-ok"
								: sec.backend === "env"
									? "pill-warn"
									: "";
							return (
								<div key={sec.key} className="card-cream row-between">
									<div>
										<div>
											<strong className="mono">{sec.key}</strong>{" "}
											<span className={`pill ${pillTone}`}>
												{sec.present ? sec.backend : "unset"}
											</span>
										</div>
										{hint && <div className="text-sm text-muted">{hint}</div>}
									</div>
									<div className="row">
										<button
											type="button"
											className="btn btn-secondary btn-sm"
											disabled={busy}
											onClick={() => selectKeyToEdit(sec.key)}
										>
											{sec.present ? "Replace" : "Set"}
										</button>
										{isStored ? (
											<button
												type="button"
												className="btn btn-danger btn-sm"
												disabled={busy}
												onClick={() => void removeSecret(sec.key)}
											>
												Unset
											</button>
										) : (
											sec.backend === "env" && (
												<span className="text-sm text-muted">
													OS env (unset in shell)
												</span>
											)
										)}
									</div>
								</div>
							);
						})}
					</div>
				</section>

				<section className="card-subtle stack-sm">
					<h2 className="h2-serif">Connection Profiles ({profiles.length})</h2>
					<form className="stack-sm" onSubmit={addProfile}>
						<div className="grid-2">
							<input
								type="text"
								className="input"
								placeholder="Profile name"
								value={profName}
								onChange={(e) => setProfName(e.target.value)}
							/>
							<select
								className="select"
								value={profAdapter}
								onChange={(e) => setProfAdapter(e.target.value)}
							>
								<option value="databricks_uc">databricks_uc</option>
								<option value="sqlite">sqlite</option>
								<option value="duckdb">duckdb</option>
								<option value="parquet">parquet</option>
								<option value="csv">csv</option>
								<option value="xlsx">xlsx</option>
							</select>
						</div>
						<input
							type="text"
							className="input mono"
							placeholder="URI, Databricks host, or workspace path"
							value={profUri}
							onChange={(e) => setProfUri(e.target.value)}
						/>
						<input
							type="text"
							className="input mono"
							placeholder="Comma-separated secret_refs (e.g. DATABRICKS_TOKEN)"
							value={profSecretRef}
							onChange={(e) => setProfSecretRef(e.target.value)}
						/>
						<button
							type="submit"
							className="btn btn-secondary btn-sm"
							disabled={!profName.trim() || !profUri.trim()}
						>
							Stage Connection Profile
						</button>
					</form>

					{profiles.map(([name, prof]) => (
						<div key={name} className="card-cream row-between">
							<div>
								<div className="font-semibold">
									{name}{" "}
									<span className="mono text-sm">({prof.adapter_id})</span>
								</div>
								<div className="mono text-sm text-muted">
									{prof.uri_or_path || String(prof.options?.host ?? "")}
								</div>
							</div>
							<div className="row">
								<button
									type="button"
									className="btn btn-sm"
									disabled={busy}
									onClick={() => void testProfile(name, prof)}
								>
									Test Connection
								</button>
								<button
									type="button"
									className="btn btn-danger btn-sm"
									onClick={() => {
										const next = { ...(draft.connection_profiles ?? {}) };
										delete next[name];
										onChangeDraft({ ...draft, connection_profiles: next });
									}}
								>
									Remove
								</button>
							</div>
						</div>
					))}
				</section>
			</div>
		</div>
	);
}
