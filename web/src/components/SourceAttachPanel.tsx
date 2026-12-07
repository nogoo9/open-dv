import { useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import { type ProblemDetails, inferUploadKind } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export const UPLOAD_WINDOW_SIZE = 2;

export interface SourceAttachPanelProps {
	projectId: string;
	disabled?: boolean;
	onAttached: () => Promise<void>;
	onProblem: (p: ProblemDetails | null) => void;
}

const SOURCE_KINDS = [
	"sqlite",
	"duckdb",
	"parquet",
	"csv",
	"xlsx",
	"databricks_uc",
	"pdf",
	"markdown",
	"docx",
] as const;

export function SourceAttachPanel({
	projectId,
	disabled = false,
	onAttached,
	onProblem,
}: SourceAttachPanelProps) {
	const announce = useProjectStore((s) => s.announce);
	const registerPendingUploadFile = useProjectStore(
		(s) => s.registerPendingUploadFile,
	);
	const startStage1Sse = useProjectStore((s) => s.startStage1Sse);
	const fileInputRef = useRef<HTMLInputElement>(null);

	const [mode, setMode] = useState<"upload" | "path">("upload");
	const [kind, setKind] = useState<string>("sqlite");
	const [uri, setUri] = useState("");
	const [sidecarsText, setSidecarsText] = useState("");
	const [includeComments, setIncludeComments] = useState(true);
	const [files, setFiles] = useState<File[]>([]);
	const [busy, setBusy] = useState(false);

	const submitPath = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!uri.trim() || busy || disabled) return;
		setBusy(true);
		onProblem(null);
		try {
			const sidecars = sidecarsText
				.split(/[\n,]/)
				.map((s) => s.trim())
				.filter(Boolean);
			await api.attachSource(projectId, {
				kind,
				uri_or_filename: uri.trim(),
				include_catalog_comments: includeComments,
				sidecar_paths: sidecars,
				profile_timeout_seconds: 30,
			});
			setUri("");
			setSidecarsText("");
			await onAttached();
			announce("polite", "Source attached.");
		} catch (err) {
			onProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const uploadOneFile = async (f: File) => {
		const fd = new FormData();
		fd.append("file", f);
		fd.append("include_catalog_comments", String(includeComments));
		const detectedKind = inferUploadKind(f.name);
		if (detectedKind) fd.append("kind", detectedKind);
		const rec = await api.enqueueStage1Upload(projectId, fd);
		registerPendingUploadFile(rec.job_id, f);
	};

	const submitUpload = async (e: React.FormEvent) => {
		e.preventDefault();
		if (files.length === 0 || busy || disabled) return;
		const batch = [...files];
		setFiles([]);
		if (fileInputRef.current) fileInputRef.current.value = "";
		setBusy(true);
		onProblem(null);
		startStage1Sse(projectId);
		try {
			let cursor = 0;
			const workers = Array.from(
				{ length: Math.min(UPLOAD_WINDOW_SIZE, batch.length) },
				async () => {
					while (cursor < batch.length) {
						const idx = cursor;
						cursor += 1;
						const nextFile = batch[idx];
						if (!nextFile) continue;
						try {
							await uploadOneFile(nextFile);
						} catch (err) {
							onProblem(parseProblemDetails(err));
						}
					}
				},
			);
			await Promise.all(workers);
			const snap = await api.getStage1Jobs(projectId).catch(() => null);
			if (snap) useProjectStore.getState().setStage1Queue(snap);
			await onAttached();
			announce(
				"polite",
				batch.length === 1
					? `Queued ${batch[0]?.name ?? "file"} for ingestion.`
					: `Queued ${batch.length} files for ingestion.`,
			);
		} finally {
			setBusy(false);
		}
	};

	return (
		<section className="card-subtle stack-sm">
			<div className="row-between">
				<strong className="text-sm">
					Attach Structured or Document Source
				</strong>
				<div className="row" style={{ gap: 4 }}>
					<button
						type="button"
						className={`btn btn-sm ${mode === "upload" ? "btn-primary" : ""}`}
						onClick={() => setMode("upload")}
					>
						Upload Files
					</button>
					<button
						type="button"
						className={`btn btn-sm ${mode === "path" ? "btn-primary" : ""}`}
						onClick={() => setMode("path")}
					>
						Path / Databricks
					</button>
				</div>
			</div>

			{mode === "upload" ? (
				<form className="row" onSubmit={(e) => void submitUpload(e)}>
					<input
						ref={fileInputRef}
						type="file"
						multiple
						disabled={disabled}
						aria-label="Upload source files"
						onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
					/>
					{files.length > 0 && (
						<span className="pill mono text-xs">
							{files.length} file{files.length === 1 ? "" : "s"} selected
						</span>
					)}
					<label className="radio-row text-sm">
						<input
							type="checkbox"
							disabled={disabled}
							checked={includeComments}
							onChange={(e) => setIncludeComments(e.target.checked)}
						/>
						<span>Catalog comments</span>
					</label>
					<button
						type="submit"
						className="btn btn-primary btn-sm"
						disabled={disabled || busy || files.length === 0}
					>
						{busy ? "Queuing..." : "Upload & Profile"}
					</button>
				</form>
			) : (
				<form className="stack-xs" onSubmit={(e) => void submitPath(e)}>
					<div className="row">
						<select
							className="select"
							style={{ maxWidth: 160 }}
							disabled={disabled}
							aria-label="Source kind"
							value={kind}
							onChange={(e) => setKind(e.target.value)}
						>
							{SOURCE_KINDS.map((k) => (
								<option key={k} value={k}>
									{k}
								</option>
							))}
						</select>
						<input
							className="input mono"
							style={{ flex: "1 1 220px" }}
							disabled={disabled}
							aria-label="Workspace path or URI"
							placeholder="sample.sqlite or databricks://..."
							value={uri}
							onChange={(e) => setUri(e.target.value)}
						/>
					</div>
					<div className="row-between">
						<input
							className="input mono"
							style={{ flex: "1 1 200px" }}
							disabled={disabled}
							aria-label="Optional sidecar glossary paths"
							placeholder="Optional sidecar CSV/XLSX/MD paths (comma-separated)"
							value={sidecarsText}
							onChange={(e) => setSidecarsText(e.target.value)}
						/>
						<label className="radio-row text-sm">
							<input
								type="checkbox"
								disabled={disabled}
								checked={includeComments}
								onChange={(e) => setIncludeComments(e.target.checked)}
							/>
							<span>Comments</span>
						</label>
						<button
							type="submit"
							className="btn btn-primary btn-sm"
							disabled={disabled || busy || !uri.trim()}
						>
							{busy ? "Attaching..." : "Attach"}
						</button>
					</div>
				</form>
			)}
		</section>
	);
}
