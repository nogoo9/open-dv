import { useEffect, useId, useMemo, useRef, useState } from "react";
import { api, createProblemDetails, parseProblemDetails } from "../api/client";
import {
	type ProblemDetails,
	type ProjectInitReq,
	type StarterPackSummary,
	validateDomainNamespace,
	validateProjectId,
} from "../api/openapi";
import { RemediationList } from "../components/RemediationList";
import { useProjectStore } from "../store/projectStore";

export function ProjectsLandingPage() {
	const activeProject = useProjectStore((s) => s.activeProject);
	const setActiveProject = useProjectStore((s) => s.setActiveProject);
	const projectsSummary = useProjectStore((s) => s.projectsSummary);
	const setProjectsSummary = useProjectStore((s) => s.setProjectsSummary);
	const navigate = useProjectStore((s) => s.navigate);
	const openExportImportModal = useProjectStore((s) => s.openExportImportModal);
	const announce = useProjectStore((s) => s.announce);

	const [q, setQ] = useState("");
	const [packs, setPacks] = useState<StarterPackSummary[]>([]);
	const [createOpen, setCreateOpen] = useState(false);
	const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	const [pid, setPid] = useState("");
	const [ns, setNs] = useState("finance");
	const [domainMode, setDomainMode] =
		useState<ProjectInitReq["domain_mode"]>("fibo");
	const [packId, setPackId] = useState("");

	const createRef = useRef<HTMLDialogElement>(null);
	const deleteRef = useRef<HTMLDialogElement>(null);
	const createTitleId = useId();
	const deleteTitleId = useId();

	useEffect(() => {
		const el = createRef.current;
		if (!el) return;
		if (createOpen && !el.open) el.showModal();
		else if (!createOpen && el.open) el.close();
	}, [createOpen]);

	useEffect(() => {
		const el = deleteRef.current;
		if (!el) return;
		if (deleteTarget && !el.open) el.showModal();
		else if (!deleteTarget && el.open) el.close();
	}, [deleteTarget]);

	useEffect(() => {
		const ac = new AbortController();
		void api
			.listStarterPacks(ac.signal)
			.then((data) => {
				if (!ac.signal.aborted) setPacks(data);
			})
			.catch(() => undefined);
		return () => ac.abort();
	}, []);

	const filtered = useMemo(() => {
		const term = q.trim().toLowerCase();
		if (!term) return projectsSummary;
		return projectsSummary.filter(
			(p) =>
				p.project_id.toLowerCase().includes(term) ||
				p.domain_namespace.toLowerCase().includes(term),
		);
	}, [projectsSummary, q]);

	const refreshList = async () => {
		const next = await api.listProjects();
		setProjectsSummary(next);
	};

	const handleCreate = async (e: React.FormEvent) => {
		e.preventDefault();
		const cleanId = pid.trim();
		const cleanNs = ns.trim();
		const idErr = validateProjectId(cleanId);
		const nsErr = validateDomainNamespace(cleanNs);
		if (idErr || nsErr) {
			setProblem(
				createProblemDetails(
					"SYNTAX_INVALID_ARGUMENT",
					idErr ?? nsErr ?? "Invalid project parameters.",
				),
			);
			return;
		}
		setBusy(true);
		setProblem(null);
		try {
			const created = await api.initProject({
				project_id: cleanId,
				domain_namespace: cleanNs,
				domain_mode: domainMode,
				starter_pack_id: packId || undefined,
				baseline_format: "yaml",
			});
			if (created?.project_id) {
				useProjectStore.setState({
					activeProject: created,
					sources: [],
					documentMaps: [],
				});
			}
			await refreshList();
			setCreateOpen(false);
			setPid("");
			announce("polite", `Created project ${cleanId}.`);
			navigate(`/projects/${encodeURIComponent(cleanId)}/setup`);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const handleDelete = async () => {
		if (!deleteTarget || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			await api.deleteProject(deleteTarget);
			if (deleteTarget === activeProject?.project_id) {
				setActiveProject(null);
			}
			await refreshList();
			announce("polite", `Deleted project ${deleteTarget}.`);
			setDeleteTarget(null);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	return (
		<div className="stack-lg" style={{ maxWidth: 1120, margin: "0 auto" }}>
			<section
				className="card-cream row-between"
				style={{ flexWrap: "wrap", gap: 16 }}
			>
				<div className="stack-xs" style={{ maxWidth: 680 }}>
					<h1 className="h1-serif">Open-DV Data Vault Workbench</h1>
					<p className="wb-sub">
						Design, verify, and compile auditable Data Vault 2.0 architectures
						across 10,000+ tables with cryptographic wave governance and DuckDB
						sample proofs.
					</p>
				</div>
				<div className="row">
					<button
						type="button"
						className="btn btn-primary"
						onClick={() => {
							setProblem(null);
							setCreateOpen(true);
						}}
					>
						+ New Project
					</button>
					<button
						type="button"
						className="btn"
						onClick={() => openExportImportModal(null)}
					>
						Import .opendv.zip
					</button>
				</div>
			</section>

			<section className="grid-2">
				<article className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">New to Open-DV?</h2>
						<span className="pill pill-sal">Plain-English Guide</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Read how Data Vault Hubs, Links, Satellites, Zones Z0–Z4, and the
						4-Stage workflow fit together.
					</p>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => navigate("/guide?tab=intro")}
						>
							Read Introduction →
						</button>
					</div>
				</article>
				<article className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">Architecture & Proofs</h2>
						<span className="pill">Technical Whitepaper</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Deep-dive into Graph A/B/C separation, 3-Loop CEGAR, V1–V6b + V8
						gates, BKCC tiers, and <code>:memory:</code> sample proof bounds.
					</p>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => navigate("/guide?tab=whitepaper")}
						>
							Open Technical Whitepaper →
						</button>
					</div>
				</article>
			</section>

			{problem && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>{problem.title}:</strong> {problem.detail}
					</div>
					<RemediationList problem={problem} />
				</div>
			)}

			<section className="panel stack-md">
				<div className="row-between">
					<h2 className="h2-serif">
						Local Projects ({projectsSummary.length})
					</h2>
					<input
						type="search"
						className="input"
						style={{ maxWidth: 280 }}
						aria-label="Search projects"
						placeholder="Filter by ID or domain..."
						value={q}
						onChange={(e) => setQ(e.target.value)}
					/>
				</div>

				{filtered.length === 0 ? (
					<div className="card-subtle stack-sm">
						<p className="text-sm text-muted" style={{ margin: 0 }}>
							{projectsSummary.length === 0
								? "No projects in workspace yet. Create a new project or import an .opendv.zip archive."
								: "No projects match your search query."}
						</p>
					</div>
				) : (
					<div className="grid-2">
						{filtered.map((p) => {
							const enc = encodeURIComponent(p.project_id);
							return (
								<article key={p.project_id} className="card-subtle stack-sm">
									<div className="row-between">
										<strong className="mono">{p.project_id}</strong>
										<span className="pill">
											{p.latest_sealed_wave_id
												? `Sealed ${p.latest_sealed_wave_id}`
												: p.open_wave_id
													? `Open ${p.open_wave_id}`
													: "Draft"}
										</span>
									</div>
									<div className="row text-sm text-muted">
										<span>Namespace: {p.domain_namespace}</span>
										<span>·</span>
										<span className="mono">
											Ont: {p.active_ontology_rev_id ?? "None"}
										</span>
										<span>·</span>
										<span className="mono">
											Vault: {p.active_vault_ir_rev_id ?? "None"}
										</span>
									</div>
									<div className="row-between">
										<div className="row">
											<button
												type="button"
												className="btn btn-primary btn-sm"
												onClick={() => navigate(`/projects/${enc}`)}
											>
												Open Workspace
											</button>
											<button
												type="button"
												className="btn btn-sm"
												onClick={() => navigate(`/projects/${enc}/runs`)}
											>
												Runs
											</button>
										</div>
										<button
											type="button"
											className="btn btn-danger btn-sm"
											onClick={() => setDeleteTarget(p.project_id)}
										>
											Delete
										</button>
									</div>
								</article>
							);
						})}
					</div>
				)}
			</section>

			<dialog
				ref={createRef}
				aria-labelledby={createTitleId}
				onCancel={(e) => {
					e.preventDefault();
					setCreateOpen(false);
				}}
			>
				<form className="stack-md" onSubmit={(e) => void handleCreate(e)}>
					<h1 id={createTitleId} className="h2-serif">
						Create New Project
					</h1>
					<label className="field-col">
						<span className="field-label">Project ID</span>
						<input
							required
							// biome-ignore lint/a11y/noAutofocus: native dialog initial field focus
							autoFocus
							className="input mono"
							placeholder="am-ibor-2026"
							value={pid}
							onChange={(e) => setPid(e.target.value)}
						/>
					</label>
					<label className="field-col">
						<span className="field-label">Domain Namespace</span>
						<input
							required
							className="input mono"
							placeholder="finance"
							value={ns}
							onChange={(e) => setNs(e.target.value)}
						/>
					</label>
					<label className="field-col">
						<span className="field-label">Domain Mode</span>
						<select
							className="select"
							value={domainMode}
							onChange={(e) =>
								setDomainMode(e.target.value as ProjectInitReq["domain_mode"])
							}
						>
							<option value="fibo">Financial (FIBO Pack v2)</option>
							<option value="glossary">Enterprise Glossary</option>
							<option value="arbitrary">Arbitrary Cold Start</option>
						</select>
					</label>
					{packs.length > 0 && (
						<label className="field-col">
							<span className="field-label">Starter Pack (Optional)</span>
							<select
								className="select"
								value={packId}
								onChange={(e) => setPackId(e.target.value)}
							>
								<option value="">Empty workspace</option>
								{packs.map((pk) => (
									<option key={pk.pack_id} value={pk.pack_id}>
										{pk.title} ({pk.hub_count} hubs)
									</option>
								))}
							</select>
						</label>
					)}
					<div className="row-end">
						<button
							type="button"
							className="btn"
							onClick={() => setCreateOpen(false)}
						>
							Cancel
						</button>
						<button type="submit" className="btn btn-primary" disabled={busy}>
							{busy ? "Creating..." : "Create Project"}
						</button>
					</div>
				</form>
			</dialog>

			<dialog
				ref={deleteRef}
				aria-labelledby={deleteTitleId}
				onCancel={(e) => {
					e.preventDefault();
					setDeleteTarget(null);
				}}
			>
				<div className="stack-md">
					<h1 id={deleteTitleId} className="h2-serif">
						Delete project "{deleteTarget}"?
					</h1>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						This permanently deletes the local SQLite state and attachments for{" "}
						<span className="mono">{deleteTarget}</span>.
					</p>
					<div className="row-end">
						<button
							type="button"
							className="btn"
							// biome-ignore lint/a11y/noAutofocus: focus safe Cancel button on destructive dialog
							autoFocus
							onClick={() => setDeleteTarget(null)}
						>
							Cancel
						</button>
						<button
							type="button"
							className="btn btn-danger"
							disabled={busy}
							onClick={() => void handleDelete()}
						>
							{busy ? "Deleting..." : "Confirm Delete"}
						</button>
					</div>
				</div>
			</dialog>
		</div>
	);
}
